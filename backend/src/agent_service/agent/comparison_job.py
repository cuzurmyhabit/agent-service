"""Comparison job (`compare` jobs): two hypotheses × timezone, 3 fresh runs per arm.

1. predictions — one model call records, per hypothesis, the expected pass/fail under each
   timezone *before* anything runs (ledgered, so a replay never re-asks after seeing results);
2. executions — 2 arms × 3 repetitions, each a new container on a fresh snapshot workspace; the
   fixed-clock contract is checked statically on that workspace, not taken from the request;
3. verdict — domain.comparison decides comparable/incomparable/unknown, stability and the
   conclusion; only a comparable, stable result revises hypotheses (new revisions, H-r2).
Every step goes through the step ledger, so a reclaimed job continues without repeating work.
"""

from __future__ import annotations

from agent_service.agent import prompt_context as ctxb
from agent_service.agent.investigation import Deps, _model_call, _noop, _once
from agent_service.core.errors import AgentServiceError
from agent_service.domain import comparison as C
from agent_service.execution.docker_runner import TestRequest
from agent_service.execution.workspace import discard, materialize
from agent_service.llm.gateway import structured
from agent_service.retrieval.snapshot import read_blob
from agent_service.storage import experiments as XS
from agent_service.storage import patches as PS
from agent_service.storage import runs, store

ARM_ORDER = ("control", "treatment")


async def snapshot_files(conn, snapshot_id, blob_root) -> dict[str, str]:
    return {s["path"]: read_blob(blob_root, s["content_hash"]).decode("utf-8", "replace")
            for s in await store.snapshot_sources(conn, snapshot_id) if s["path"].endswith(".py")}


def prediction_messages(log: str, hyps: list[dict], arms: dict[str, str]) -> list[dict]:
    kept, total = ctxb.compact_log(log, 14)
    lines = ["[실패 로그 요약]", *kept, f"(전체 {total}줄 중 일부)", "", "[가설]"]
    lines += [f"{h['alias']}: {h['label']} — {h['summary'][:300]} (맞다면: {h['expected_observation'][:200]})" for h in hyps]
    lines += ["", "[실험]", f"같은 스냅샷·실행 이미지·명령·고정 시각으로 실패 테스트를 실행하고, 환경 변수 TZ만 {arms['control']}와 {arms['treatment']}로 바꿉니다. "
              "각 시간대에서 3번씩 새로 실행합니다."]
    task = ("각 가설이 맞다고 가정할 때 각 시간대에서 테스트가 통과(pass)할지 실패(fail)할지 예측하세요. "
            "가설만으로 판단할 수 없으면 unknown입니다. 결과를 아직 모르는 상태의 예측이며, reason에 한 문장 이유를 적습니다.")
    return [{"role": "system", "content": ctxb.POLICY}, {"role": "user", "content": "\n".join(lines) + "\n[작업]\n" + task}]


async def run_comparison(deps: Deps, experiment_id: str) -> str:
    s = deps.settings
    async with deps.pool.connection() as conn:
        exp = await XS.get_experiment(conn, experiment_id)
        run = await runs.get_run(conn, exp["run_id"])
        log = (await runs.get_artifact(conn, run["log_artifact_id"]))["text"]
        hyps = [h for h in await runs.run_hypotheses(conn, run["id"]) if h["id"] in exp["hypothesis_ids"]]
    run_id = str(run["id"])
    if exp["status"] in ("completed", "failed", "cancelled"):
        return exp["status"]
    arms = {a["key"]: a["timezone"] for a in exp["arms"]}
    tzs = [arms[k] for k in ARM_ORDER]
    aliases = [h["alias"] for h in hyps]
    by_alias = {h["alias"]: str(h["id"]) for h in hyps}
    async with deps.pool.connection() as conn:
        async with conn.transaction():
            await XS.set_experiment(conn, experiment_id, status="running")
            await runs.emit(conn, run_id, "run.phase_changed", f"비교 실험 시작: {' vs '.join(tzs)} × 3회 ({', '.join(aliases)})",
                            entity_id=experiment_id, entity_kind="experiment", reason_code="experiment_running")

    # 1) predictions before any execution
    msgs = prediction_messages(log, hyps, arms)
    counted = deps.count_tokens(msgs)

    async def predict():
        try:
            return await _model_call(deps, run_id, "", "predict", ctxb.BuiltContext(msgs, counted, 0),
                                     lambda m: structured(deps.model, m, C.predictions_schema(aliases, tzs), lambda raw: C.parse_predictions(raw, aliases, tzs), "예측"))
        except AgentServiceError as exc:  # model unavailable: run anyway, predictions stay unknown (no synthetic verdict)
            return {"error": f"{exc.code}: {exc.message}"}

    async def commit_predict(conn, produced):
        if isinstance(produced, dict):
            preds, note = {a: {tz: "unknown" for tz in tzs} | {"reason": "모델 예측 실패"} for a in aliases}, produced["error"]
        else:
            out, ms = produced
            await runs.record_model_call(conn, run_id, f"cmp:{experiment_id}:predict", "predict", out, counted, out.metadata, ms, msgs)
            preds = out.value or {a: {tz: "unknown" for tz in tzs} | {"reason": "예측 출력이 계약을 어김"} for a in aliases}
            note = None if out.value else (out.errors[-1] if out.errors else "invalid")
        stored = {by_alias[a]: p for a, p in preds.items()}
        await XS.set_experiment(conn, experiment_id, predictions=stored)
        txt = "; ".join(f"{a}: " + ", ".join(f"{tz}={p[tz]}" for tz in tzs) for a, p in preds.items())
        await runs.emit(conn, run_id, "run.phase_changed", "실험 전 예측 기록: " + txt + (f" ({note})" if note else ""),
                        entity_id=experiment_id, entity_kind="experiment", reason_code="predictions_recorded")
        return {"predictions": stored, "attempts": 0 if isinstance(produced, dict) else produced[0].attempts}

    if exp["predictions"] and exp["revalidates"]:
        # a revalidation reuses the prior recorded before the original runs (no new model call after seeing results)
        async def commit_carried(conn, _):
            await runs.emit(conn, run_id, "run.phase_changed", "재검증: 원래 실험 전에 기록한 예측을 그대로 사용", entity_id=experiment_id,
                            entity_kind="experiment", reason_code="predictions_recorded")
            return {"predictions": exp["predictions"], "attempts": 0}

        pr = await _once(deps, run_id, f"cmp:{experiment_id}:predict", "tool", "predict_carried", {}, _noop, commit_carried)
    else:
        pr = await _once(deps, run_id, f"cmp:{experiment_id}:predict", "model", "predict", {"messages": msgs}, predict, commit_predict)
    predictions = pr["predictions"]

    # 2) fresh executions: 2 arms × 3
    observed: dict[tuple[str, int], dict] = {}
    for arm in ARM_ORDER:
        for rep in (1, 2, 3):
            key = f"cmp:{experiment_id}:{arm}:{rep}"

            async def compute(arm=arm, rep=rep):
                if deps.executor is None:
                    raise AgentServiceError("RESOURCE_LIMIT", "격리 실행기가 준비되지 않았습니다 (make runner-image).")
                async with deps.pool.connection() as conn:
                    ws, tree = await materialize(conn, str(exp["target_snapshot_id"]), deps.blob_root, s.data_dir / "work")
                try:
                    files = {str(p.relative_to(ws)): p.read_text(errors="replace") for p in ws.rglob("*.py")}
                    contract, value, _ = C.clock_contract(files)
                    return await deps.executor.run(TestRequest(run_id, "experiment", ws.resolve(), str(exp["target_snapshot_id"]), tree,
                                                               list(exp["baseline"]["test_ids"]), arms[arm], contract, value))
                finally:
                    discard(ws)

            async def commit(conn, res, arm=arm, rep=rep):
                x = await PS.insert_execution(conn, run_id, "experiment", res)
                o = await XS.insert_observation(conn, exp, arm, rep, x, res)
                fake = " [가짜 실행기]" if res.executor == "fake" else ""
                await runs.emit(conn, run_id, "run.phase_changed", f"관찰 {arms[arm]} #{rep}: {res.outcome}{fake}", entity_id=o["id"],
                                entity_kind="observation", reason_code="observation")
                return {"observation_id": str(o["id"]), "outcome": res.outcome}

            observed[(arm, rep)] = await _once(deps, run_id, key, "tool", "run_tests", {"experiment_id": experiment_id, "arm": arm, "rep": rep},
                                               compute, commit)

    # 2b) runtime clock probe on the control arm (only when the static check passed)
    if exp["baseline"].get("fixed_clock_contract") == "fixture_v1":
        from agent_service.execution.clock_shim import OFFSETS

        probe_runs: dict[int, tuple[str, dict]] = {}
        for off in OFFSETS:
            key = f"cmp:{experiment_id}:probe:{off}"

            async def compute_probe(off=off):
                async with deps.pool.connection() as conn:
                    ws, tree = await materialize(conn, str(exp["target_snapshot_id"]), deps.blob_root, s.data_dir / "work")
                try:
                    return await deps.executor.run(TestRequest(run_id, "clock_probe", ws.resolve(), str(exp["target_snapshot_id"]), tree,
                                                               list(exp["baseline"]["test_ids"]), arms["control"],
                                                               exp["baseline"]["fixed_clock_contract"], exp["baseline"]["fixed_clock_value"],
                                                               clock_offset_seconds=off))
                finally:
                    discard(ws)

            async def commit_probe(conn, res, off=off):
                x = await PS.insert_execution(conn, run_id, "clock_probe", res)
                years = "그대로" if off == 0 else f"{off / 31_557_600:+.0f}년"
                fake = " [가짜 실행기]" if res.executor == "fake" else ""
                await runs.emit(conn, run_id, "run.phase_changed", f"시계 확인 {arms['control']} (시계 {years}): {res.outcome}{fake}",
                                entity_id=experiment_id, entity_kind="experiment", reason_code="clock_probe", entity_refs=[x["id"]])
                return {"outcome": res.outcome, "results": res.results}

            r = await _once(deps, run_id, key, "tool", "run_tests", {"experiment_id": experiment_id, "clock_offset_seconds": off},
                            compute_probe, commit_probe)
            probe_runs[off] = (r["outcome"], r["results"])
        clock_probe = C.judge_clock_probe((observed.get(("control", 1)) or {}).get("outcome"), probe_runs)
    else:
        clock_probe = {"status": "skipped", "reason": "정적 확인에서 시각 고정을 확인하지 못해 실행 확인을 하지 않음", "runs": []}

    # 3) verdict
    async def commit_verdict(conn, _):
        obs = await XS.experiment_observations(conn, experiment_id)
        r = C.compare(exp["baseline"], arms, [C.Obs(o["arm"], o["repetition"], o["actual_manifest"], o["outcome"], o["fresh_execution"],
                                                    str(o["reused_from"]) if o["reused_from"] else None) for o in obs],
                      exp["repetitions_per_arm"], list(s.comparison.timezones), {h: {tz: p.get(tz) for tz in tzs} for h, p in predictions.items()},
                      clock_probe)
        await XS.set_experiment(conn, experiment_id, clock_probe=clock_probe)
        await runs.emit(conn, run_id, "run.phase_changed", f"실행 중 시계 확인: {clock_probe['reason']}"[:300], entity_id=experiment_id,
                        entity_kind="experiment", reason_code="clock_probe_" + clock_probe["status"])
        await XS.insert_comparison(conn, experiment_id, r)
        if r.comparability != "comparable":
            why = "; ".join(f"{d['field']}: {d['expected']} → {d['actual']}" for d in r.reasons[:3])
            await runs.emit(conn, run_id, "comparison.blocked", f"비교 {'불가' if r.comparability == 'incomparable' else '판단 불가'}: {why}"[:300],
                            entity_id=experiment_id, entity_kind="experiment", reason_code="COMPARISON_" + r.comparability.upper())
        elif exp["revalidates"]:
            # a new-base observation: the hypotheses were judged on the original base; their past
            # judgement is not rewritten (validity on the new base is shown separately)
            pattern = ", ".join(f"{tz}={v}" for tz, v in r.pattern.items())
            await runs.emit(conn, run_id, "experiment.completed",
                            f"새 기준 재검증 결과: {pattern or '반복 결과 불안정'} — 원래 기준의 가설 판단은 바꾸지 않음",
                            entity_id=experiment_id, entity_kind="experiment", reason_code=r.conclusion)
        else:
            obs_revs = [o["artifact_revision_id"] for o in obs]
            for h in await runs.run_hypotheses(conn, run_id):
                v = r.hypothesis_verdicts.get(str(h["id"]))
                if v in ("supported", "refuted", "inconclusive") and str(h["id"]) in predictions:
                    await XS.revise_hypothesis(conn, h, v, obs_revs)
                    await runs.emit(conn, run_id, "hypothesis.updated", f"가설 {h['alias']}: {v} (비교 실험 반영, 새 판단 버전)",
                                    entity_id=h["id"], entity_kind="hypothesis")
            pattern = ", ".join(f"{tz}={v}" for tz, v in r.pattern.items())
            msg = {"supports_hypothesis": "가설 구분됨", "refutes_hypothesis": "예측이 관찰과 다름", "inconclusive": "판별 불가",
                   "blocked": "차단"}[r.conclusion]
            await runs.emit(conn, run_id, "experiment.completed", f"비교 실험 결과: {msg} ({pattern or '반복 결과 불안정'})",
                            entity_id=experiment_id, entity_kind="experiment", reason_code=r.conclusion)
        await XS.set_experiment(conn, experiment_id, status="completed")
        await runs.update_run(conn, run_id)  # bump state_revision: the canvas re-reads the projection
        return {"comparability": r.comparability, "conclusion": r.conclusion}

    r = await _once(deps, run_id, f"cmp:{experiment_id}:verdict", "tool", "compare", {"experiment_id": experiment_id}, _noop, commit_verdict)
    return r["conclusion"]


async def fail_experiment(deps: Deps, experiment_id: str, message: str) -> None:
    async with deps.pool.connection() as conn:
        async with conn.transaction():
            exp = await XS.get_experiment(conn, experiment_id)
            if exp["status"] not in ("completed", "failed", "cancelled"):
                await XS.set_experiment(conn, experiment_id, status="failed")
                await runs.emit(conn, str(exp["run_id"]), "comparison.blocked", f"비교 실험 실패: {message}"[:300], entity_id=experiment_id,
                                entity_kind="experiment", reason_code="EXPERIMENT_FAILED")
