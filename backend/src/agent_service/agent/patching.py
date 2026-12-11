"""Graph nodes: propose_edit → validate_edit → review_report → await_approval → apply_edit.

* propose_edit: one model call for a structured edit on a registered source alias; the server
  resolves the alias, enforces every patch rule and builds the diff (domain.patches).
* validate_edit: four fresh container runs (baseline failing tests, patched failing tests,
  baseline whole profile, patched whole profile) on immutable snapshot workspaces; the
  verdict and the observed manifests become the validation capsule (hash-bound).
* await_approval: LangGraph interrupt; the run is `waiting_approval` and holds no worker slot.
* apply_edit: re-checks approval + HEAD + clean tree + file hash, writes the ledger intent,
  runs `git apply` (no stage/commit), and on replay reconciles by the actual file hash
  instead of applying again (PATCH-05/06).
Every step goes through the step ledger, so a replayed node never repeats a model call,
a container run or a file write.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from langgraph.types import interrupt

from agent_service.agent import prompt_context as ctxb
from agent_service.agent.investigation import (
    Deps,
    State,
    _load,
    _log_revision,
    _model_call,
    _noop,
    _once,
    _phase,
)
from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.core.hashing import canonical_hash, sha256_hex
from agent_service.domain import patches as P
from agent_service.execution import source_repo
from agent_service.execution.docker_runner import TestRequest
from agent_service.execution.workspace import discard, materialize
from agent_service.llm.gateway import structured
from agent_service.retrieval.snapshot import read_blob
from agent_service.storage import patches as PS
from agent_service.storage import runs, store

# Test seam: called right after the original file was written and before the DB records it.
AFTER_WRITE: Callable[[], None] | None = None
MAX_FILE_LINES = 120


def _tz(deps: Deps, log: str) -> tuple[str, bool]:
    return ctxb.env_timezone(log, list(deps.settings.comparison.timezones))


def _failing_ids(run: dict, log: str) -> list[str]:
    return list(run["test_ids"]) or ctxb.failing_tests(log)


async def _repo(conn, run: dict) -> tuple[dict, dict]:
    snap = await store.get_snapshot(conn, run["snapshot_id"])
    repo = await store.get_repository(conn, snap["repository_id"])
    return snap, repo


async def editable_sources(deps: Deps, run: dict, ev: list[dict], diagnosis: dict) -> list[dict]:
    """Non-test Python files that the evidence points at, cited ones first (max 2)."""
    async with deps.pool.connection() as conn:
        by_path = {s["path"]: s for s in await store.snapshot_sources(conn, run["snapshot_id"])}
    cited = set(diagnosis.get("evidence_aliases") or [])
    ordered = sorted(ev, key=lambda e: (e["alias"] not in cited, len(e["alias"]), e["alias"]))
    out: list[dict] = []
    for e in ordered:
        s = by_path.get(e["path"])
        if s and s["path"].endswith(".py") and not P.is_test_path(s["path"]) and s not in out:
            out.append(s)
    return out[:2]


def _file_view(text: str, lines: int) -> str:
    rows = text.splitlines()
    return "\n".join(rows[:lines]) + ("\n…(이하 생략)" if len(rows) > lines else "")


def edit_messages(log: str, diagnosis: dict, hyp_label: str, files: list[tuple[str, dict, str]], feedback: list[str], view_lines: int) -> list[dict]:
    kept, total = ctxb.compact_log(log, 14)
    body = ["[실패 로그 요약]", *kept, f"(전체 {total}줄 중 일부)", "",
            f"[진단] {diagnosis.get('summary', '')[:400]}", f"[주요 가설] {hyp_label[:160]}", ""]
    for alias, src, text in files:
        body += [f"[{alias}] {src['path']} (전체 {src['line_count']}줄)", "```python", _file_view(text, view_lines), "```", ""]
    task = (f"원인 코드를 고치는 최소 수정을 제안하세요. source_alias는 위 파일 별칭 중 하나이고, edits는 같은 파일 안의 편집 1~{P.MAX_EDITS}개입니다. "
            "각 old_text는 파일에 있는 그대로(들여쓰기 포함) 정확히 한 곳과 일치하는 짧은 줄 하나나 연속된 몇 줄을 복사하고, new_text는 그 부분을 바꿀 내용입니다. "
            "편집끼리 겹치면 안 됩니다. 테스트 파일·기대값·skip은 바꿀 수 없습니다. 파일에서 쓸 수 있는 이름은 import 줄에 있는 것뿐입니다"
            "(예: `from datetime import datetime`이면 `datetime`은 클래스이고 `datetime.UTC`·`datetime.timezone`은 없습니다). "
            "새 이름이 필요하면 import 줄을 고치는 편집 하나와 사용하는 줄을 고치는 편집 하나로 나눕니다. "
            "import 줄을 고칠 때는 원래 있던 이름을 하나도 지우지 말고 새 이름만 덧붙입니다. "
            "rationale_summary에 이유를 한두 문장으로 적습니다.")
    tail = ""
    if feedback:  # last in the prompt so a small model does not repeat the refused edit
        tail = ("\n\n[이전 수정안이 실패한 이유 — 같은 수정을 다시 내면 또 거절됩니다. 아래 안내대로 고치세요]\n"
                + "\n".join(f"- {f[:1000]}" for f in feedback[-2:]))
    return [{"role": "system", "content": ctxb.POLICY}, {"role": "user", "content": "\n".join(body) + "\n[작업]\n" + task + tail}]


def make_nodes(deps: Deps):
    s = deps.settings
    max_calls = s.execution.max_model_calls
    limits = P.Limits(s.execution.max_changed_lines, s.execution.max_replacement_utf8_bytes)

    # ---------- propose_edit ----------
    async def propose_edit(state: State) -> State:
        run_id = state["run_id"]
        rnd = state.get("patch_round", 0) + 1
        run, ev, hy, log = await _load(deps, run_id)
        diag = state.get("diagnosis") or {}
        files = await editable_sources(deps, run, ev, diag)
        texts = [(f"S{i + 1}", src, read_blob(deps.blob_root, src["content_hash"]).decode("utf-8")) for i, src in enumerate(files)]
        hyp = next((h["label"] for h in hy if h["alias"] == diag.get("primary_hypothesis")), "")
        msgs, counted = None, None
        for view in (MAX_FILE_LINES, 60, 30):
            m = edit_messages(log, diag, hyp, texts, state.get("patch_feedback", []), view)
            n = deps.count_tokens(m)
            if n <= s.model.input_target_tokens:
                msgs, counted = m, n
                break
        key = f"edit:{rnd}"
        aliases = {a: (src, text) for a, src, text in texts}

        async def compute():
            if msgs is None:
                return None
            schema = P.edit_model_schema(sorted(aliases))
            return await _model_call(deps, run_id, key, "propose_edit", ctxb.BuiltContext(msgs, counted, 0),
                                     lambda _m: structured(deps.model, msgs, schema, lambda raw: P.parse_edit(raw, set(aliases)), "수정안"))

        async def commit(conn, produced):
            if produced is None:
                await _phase(conn, run_id, "propose_edit", f"수정안 #{rnd}: 문맥 예산을 넘어 요청하지 않음")
                return {"patch_id": None, "error": "CONTEXT_BUDGET_EXCEEDED", "attempts": 0}
            out, ms = produced
            await runs.record_model_call(conn, run_id, key, "propose_edit", out, counted, out.metadata, ms, msgs)
            if out.value is None:
                await _phase(conn, run_id, "propose_edit", f"수정안 #{rnd}: 출력이 계약을 어겨 저장하지 않음")
                return {"patch_id": None, "error": (out.errors[-1] if out.errors else "invalid")[:200], "attempts": out.attempts}
            e: P.EditProposal = out.value
            src, before = aliases[e.source_alias]
            try:
                res = P.apply_edits(src["path"], before, e.edits, limits)
                if P.same_behaviour(before, res.after):
                    raise AgentServiceError(Code.VALIDATION_FAILED, "동작이 바뀌지 않는 수정입니다(괄호·주석·줄바꿈만 다름).", http_status=422,
                                            details=[ErrorDetail("new_text", "different program", "기대값과 실제값이 달라진 이유가 되는 연산자·상수·조건·호출 자체를 바꿔야 합니다")])
                for old in await PS.run_patches(conn, run_id):   # at temperature 0 the same edit comes back: do not test it twice
                    if old["path"] == src["path"] and P.same_behaviour(_after_text(deps, old), res.after):
                        raise AgentServiceError(Code.VALIDATION_FAILED, f"수정안 #{old['candidate']}과 같은 수정이며 이미 격리 검증에 실패했습니다.", http_status=422,
                                                details=[ErrorDetail("new_text", "different edit", P.changed_lines_text(res.diff))])
            except AgentServiceError as exc:
                detail = "; ".join(f"{d.field}: {d.actual}" + (f" ({d.expected})" if d.field == "old_text_line" else "") for d in exc.details)
                await _phase(conn, run_id, "propose_edit", f"수정안 #{rnd} 거절 ({exc.code}): {exc.message} {detail}"[:1000])
                # the refused proposal is kept (model output, data only) so failures can be studied later
                return {"patch_id": None, "error": f"{exc.code}: {exc.message} {detail}"[:1000], "attempts": out.attempts,
                        "refused_proposal": {"source_alias": e.source_alias, **e.as_record()}}
            snap, _ = await _repo(conn, run)
            after_hash = sha256_hex(res.after.encode("utf-8"))
            ph = P.patch_hash(src["path"], snap["commit"], src["content_hash"], after_hash, res.diff)
            parents = [src["artifact_revision_id"], await _log_revision(conn, run)]
            parents += [h["artifact_revision_id"] for h in hy if h["alias"] == diag.get("primary_hypothesis")]
            patch = await PS.insert_patch(conn, run_id, rnd, src, snap["commit"], src["content_hash"], after_hash,
                                          e.as_record(), res.diff, ph, parents)
            await _phase(conn, run_id, "propose_edit",
                         f"수정안 #{rnd}: {src['path']} 편집 {len(e.edits)}개 · {res.changed_lines}줄 변경 — {e.rationale[:120]}")
            return {"patch_id": str(patch["id"]), "attempts": out.attempts}

        r = await _once(deps, run_id, key, "model", "propose_edit", {"messages": msgs}, compute, commit)
        fb = list(state.get("patch_feedback", []))
        if r["patch_id"] is None:
            fb.append(f"수정안 #{rnd} 거절: {r.get('error', '')}")
        return {"patch_round": rnd, "patch_id": r["patch_id"], "patch_feedback": fb,
                "model_calls": state["model_calls"] + r.get("attempts", 1)}

    # ---------- rebase_edit (re-validation on a newer base; no model call) ----------
    async def rebase_edit(state: State) -> State:
        """Carry an already validated patch's edits to this run's (newer) snapshot.

        The anchors must still match the new file exactly once (no fuzzy matching). The new patch
        depends on the new source revision and on the original patch revision; validation, approval
        and apply then run through the normal nodes. The original patch is not changed."""
        run_id = state["run_id"]

        async def commit(conn, _):
            run = await runs.get_run(conn, run_id)
            old = await PS.get_patch(conn, run["rebase_of_patch_id"])
            old_run = await runs.get_run(conn, old["run_id"])
            await runs.update_run(conn, run_id, phase="rebase_edit", model_id=deps.model.model_id, model_is_fake=deps.model.is_fake)
            snap, _ = await _repo(conn, run)
            await runs.emit(conn, run_id, "run.started",
                            f"수정안 재검증 실행 · 원래 조사 {str(old_run['id'])[:8]}의 수정안 #{old['candidate']}을 기준 {snap['commit'][:10]}에 다시 적용 "
                            "(모델 호출 없음)", entity_id=old["id"], entity_kind="patch", reason_code="rebase")
            if deps.executor is None:
                await _phase(conn, run_id, "rebase_edit", "격리 실행기가 준비되지 않아 새 기준에서 검증할 수 없음 (make runner-image)")
                return {"patch_id": None, "diagnosis": None, "reason": "NO_EXECUTOR"}
            src = next((x for x in await store.snapshot_sources(conn, run["snapshot_id"]) if x["path"] == old["path"]), None)
            diag = {"verdict": "likely_cause", "primary_hypothesis": None, "evidence_aliases": [], "missing_information": [], "downgraded": False,
                    "summary": f"원래 조사 {str(old_run['id'])[:8]}에서 검증·검토한 수정안 #{old['candidate']}({old['path']})을 "
                               f"새 기준 {snap['commit'][:10]}에서 다시 검증합니다. 원인 판단은 원래 조사의 것이며 이 실행에서 새로 하지 않았습니다."}
            if src is None:
                await _phase(conn, run_id, "rebase_edit", f"새 기준에 {old['path']} 파일이 없어 수정안을 다시 적용할 수 없음")
                return {"patch_id": None, "diagnosis": diag | {"verdict": "insufficient_evidence"}, "reason": "파일 없음"}
            before = read_blob(deps.blob_root, src["content_hash"]).decode("utf-8")
            try:
                res = P.apply_edits(src["path"], before, P.record_edits(old["edit"]), limits)
            except AgentServiceError as exc:
                detail = "; ".join(f"{d.field}: {d.actual}" for d in exc.details)
                await _phase(conn, run_id, "rebase_edit", f"새 기준에서 수정안이 그대로 적용되지 않음 ({exc.code}): {exc.message} {detail}"[:400])
                return {"patch_id": None, "diagnosis": diag | {"verdict": "insufficient_evidence"}, "reason": exc.code}
            after_hash = sha256_hex(res.after.encode("utf-8"))
            ph = P.patch_hash(src["path"], snap["commit"], src["content_hash"], after_hash, res.diff)
            parents = [src["artifact_revision_id"], old["artifact_revision_id"], await _log_revision(conn, run)]
            patch = await PS.insert_patch(conn, run_id, 1, src, snap["commit"], src["content_hash"], after_hash, old["edit"], res.diff, ph, parents)
            await _phase(conn, run_id, "rebase_edit", f"수정안 #1: 원래 수정안을 새 기준에 그대로 적용 — {src['path']} {res.changed_lines}줄 변경")
            return {"patch_id": str(patch["id"]), "diagnosis": diag}

        r = await _once(deps, run_id, "rebase", "tool", "rebase_edit", {}, _noop, commit)
        return {"step": 0, "model_calls": 0, "invalid_streak": 0, "stale": 0, "notes": [], "user_inputs": [], "pending": None,
                "stop_reason": "원래 조사의 수정안을 새 기준에서 다시 검증 (모델 호출 없음)", "repro_done": [], "diagnosis": r["diagnosis"],
                "patch_round": s.execution.max_patch_candidates,  # a failed re-validation never asks the model for a new edit
                "patch_id": r["patch_id"], "patch_valid": False, "patch_feedback": [], "approval": None, "apply_outcome": None}

    # ---------- validate_edit ----------
    async def validate_edit(state: State) -> State:
        run_id, patch_id = state["run_id"], state["patch_id"]
        run, _, _, log = await _load(deps, run_id)
        async with deps.pool.connection() as conn:
            patch = await PS.get_patch(conn, patch_id)
            snap, _ = await _repo(conn, run)
        failing = _failing_ids(run, log)
        tz, tz_from_log = _tz(deps, log)
        work_root = deps.settings.data_dir / "work"
        execs: dict[str, dict] = {}
        plan = [("validate_base", False, failing), ("validate_patch", True, failing),
                ("validate_base_all", False, []), ("validate_patch_all", True, [])]
        for purpose, patched, ids in plan:
            if not failing:
                break
            key = f"exec:{patch_id}:{purpose}"

            async def compute(patched=patched, ids=ids, purpose=purpose):
                override = {patch["path"]: _after_text(deps, patch).encode("utf-8")} if patched else None
                async with deps.pool.connection() as conn:
                    ws, tree = await materialize(conn, str(run["snapshot_id"]), deps.blob_root, work_root, override)
                try:
                    return await deps.executor.run(TestRequest(run_id, purpose, ws.resolve(), str(run["snapshot_id"]), tree, ids, tz))
                finally:
                    discard(ws)

            async def commit(conn, res, purpose=purpose):
                x = await PS.insert_execution(conn, run_id, purpose, res)
                label = {"validate_base": "기준 실패 재현", "validate_patch": "수정 후 실패 테스트", "validate_base_all": "기준 전체",
                         "validate_patch_all": "수정 후 전체"}[purpose]
                fake = " [가짜 실행기]" if res.executor == "fake" else ""
                await runs.emit(conn, run_id, "experiment.completed", f"{label}: {res.outcome} (TZ={tz}){fake}", entity_id=None,
                                reason_code=purpose, entity_refs=[x["id"]])
                errs = list(dict.fromkeys(ln.strip()[1:].strip() for ln in res.output.splitlines() if ln.startswith("E ")))[:3]
                return {"execution_id": str(x["id"]), "outcome": res.outcome, "results": res.results, "manifest": res.manifest,
                        "manifest_hash": res.manifest_hash, "executor": res.executor, "exit_code": res.exit_code, "error_lines": errs}

            execs[purpose] = await _once(deps, run_id, key, "tool", "run_tests", {"purpose": purpose, "patch_id": patch_id, "tz": tz}, compute, commit)

        key = f"validate:{patch_id}"

        async def commit_verdict(conn, _):
            if not failing:
                verdict = P.Verdict(False, ["실패 테스트 ID가 없어 원래 실패를 재현·확인할 수 없음"])
            else:
                tr = {k: P.TestRun(v["outcome"], v["results"]) for k, v in execs.items()}
                verdict = P.judge(failing, tr["validate_base"], tr["validate_patch"], tr["validate_base_all"], tr["validate_patch_all"])
            capsule = {
                "patch_hash": patch["patch_hash"], "base_commit": patch["base_commit"], "path": patch["path"],
                "snapshot_id": str(run["snapshot_id"]), "snapshot_tree_hash": snap["source_tree_hash"],
                "failing_test_ids": failing, "timezone": tz, "timezone_from_log": tz_from_log,
                "executions": [{"purpose": k, "executor": v["executor"], "manifest_hash": v["manifest_hash"], "outcome": v["outcome"],
                                "exit_code": v["exit_code"], "results": v["results"], "runner_image_digest": v["manifest"]["runner_image_digest"],
                                "error_lines": v.get("error_lines", []),
                                "source_tree_hash": v["manifest"]["source_tree_hash"]} for k, v in execs.items()],
                "passed": verdict.passed, "reproduced": verdict.reproduced, "reasons": verdict.reasons,
            }
            ch = canonical_hash(capsule)
            status = "validated_waiting_review" if verdict.passed else "validation_failed"
            await PS.update_patch(conn, patch_id, capsule=capsule, validation_capsule_hash=ch, status=status,
                                  validation_passed=verdict.passed, failure_reasons=verdict.reasons)
            msg = "격리 검증 통과: 원래 실패 재현 → 수정 후 통과, 회귀 없음" if verdict.passed else "격리 검증 실패: " + "; ".join(verdict.reasons)[:200]
            await _phase(conn, run_id, "validate_edit", msg)
            return {"passed": verdict.passed, "reasons": verdict.reasons, "capsule_hash": ch}

        r = await _once(deps, run_id, key, "tool", "validate_edit", {"patch_id": patch_id}, _noop, commit_verdict)
        fb = list(state.get("patch_feedback", []))
        if not r["passed"]:
            errs = (execs.get("validate_patch") or {}).get("error_lines") or []
            fb.append(f"수정안 #{state.get('patch_round', 1)} 검증 실패: " + "; ".join(r["reasons"])[:200]
                      + f" | 시도한 수정(다시 내지 말 것): {P.changed_lines_text(patch['diff'])}"
                      + (" | 수정 후 테스트 오류: " + " / ".join(e[:160] for e in errs) if errs else ""))
        return {"patch_valid": r["passed"], "patch_feedback": fb}

    # ---------- review_report / await_approval ----------
    async def review_report(state: State) -> State:
        run_id, patch_id = state["run_id"], state["patch_id"]

        async def commit(conn, _):
            patch = await PS.get_patch(conn, patch_id)
            await runs.update_run(conn, run_id, phase="await_approval")
            await runs.emit(conn, run_id, "approval.required",
                            f"수정안 승인 필요: {patch['path']} (검증 통과, 원본은 아직 그대로)", entity_id=patch["id"], entity_kind="patch",
                            reason_code="waiting_approval")
            return {}

        await _once(deps, run_id, f"review:{patch_id}", "tool", "review_report", {"patch_id": patch_id}, _noop, commit)
        return {}

    async def await_approval(state: State) -> State:
        value = interrupt({"kind": "approval", "patch_id": state["patch_id"]})  # worker marks waiting_approval, releases the slot
        if not isinstance(value, dict) or value.get("decision") not in ("approve", "reject"):
            raise AgentServiceError(Code.VALIDATION_FAILED, "승인 재개 값이 올바르지 않습니다.")
        return {"approval": {"decision": value["decision"], "approval_id": str(value["approval_id"])}}

    # ---------- apply_edit ----------
    async def apply_edit(state: State) -> State:
        run_id, patch_id = state["run_id"], state["patch_id"]
        approval_id = state["approval"]["approval_id"]
        run, _, _, _ = await _load(deps, run_id)

        async def compute():
            async with deps.pool.connection() as conn:
                patch = await PS.get_patch(conn, patch_id)
                approval = await PS.get_approval(conn, approval_id)
                _, repo = await _repo(conn, run)
                led = await PS.ledger_row(conn, patch_id)
            repo_path = Path(repo["source_path"])
            if led is not None and led["state"] != "intent":
                return {"outcome": led["state"], "reconciled": True}
            if led is not None:  # intent recorded earlier: the actual file decides (PATCH-06)
                actual = source_repo.file_hash(repo_path, patch["path"])
                if actual == patch["after_hash"]:
                    return {"outcome": "applied", "reconciled": True, "actual_hash": actual}
                if actual != patch["before_hash"]:
                    return {"outcome": "reconciliation_required", "reconciled": True, "actual_hash": actual,
                            "message": "파일이 수정 전·후 어느 쪽 해시와도 다릅니다. 자동 재적용하지 않습니다."}
            try:  # first attempt, or intent recorded but the file is still untouched
                P.check_approval(approval, patch, datetime.now(UTC), patch["patch_hash"], patch["validation_capsule_hash"])
                P.check_source(source_repo.read_state(repo_path, patch["path"]), patch["base_commit"], patch["path"], patch["before_hash"])
                source_repo.apply_check(repo_path, patch["diff"])
            except AgentServiceError as exc:
                return {"outcome": "refused", "code": exc.code, "message": exc.message,
                        "details": [d.as_dict() for d in exc.details]}
            if led is None:
                async with deps.pool.connection() as conn:  # intent committed before the file is touched
                    await PS.ledger_intent(conn, patch, approval["id"], str(repo_path))
            source_repo.apply(repo_path, patch["diff"])
            if AFTER_WRITE is not None:
                AFTER_WRITE()
            actual = source_repo.file_hash(repo_path, patch["path"])
            if actual != patch["after_hash"]:
                return {"outcome": "reconciliation_required", "actual_hash": actual, "message": "반영 후 파일 해시가 예상과 다릅니다."}
            return {"outcome": "applied", "actual_hash": actual}

        async def commit(conn, r):
            patch = await PS.get_patch(conn, patch_id, for_update=True)
            if r["outcome"] == "applied":
                await PS.ledger_set(conn, patch_id, "applied", {"actual_hash": r.get("actual_hash"), "reconciled": r.get("reconciled", False)})
                await PS.set_approval(conn, approval_id, "consumed", consumed=True)
                await PS.update_patch(conn, patch_id, status="applied")
                await runs.update_run(conn, run_id, phase="apply_edit")
                extra = " (재시작 후 실제 파일 해시로 반영 확인, 재적용 없음)" if r.get("reconciled") else ""
                await runs.emit(conn, run_id, "patch.applied", f"원본 작업 트리에 반영: {patch['path']} — 커밋·stage 없음{extra}",
                                entity_id=patch["id"], entity_kind="patch", reason_code="applied")
            elif r["outcome"] == "reconciliation_required":
                await PS.ledger_set(conn, patch_id, "reconciliation_required", {"actual_hash": r.get("actual_hash"), "message": r.get("message")})
                await PS.update_patch(conn, patch_id, status="reconciliation_required")
                await runs.emit(conn, run_id, "run.phase_changed", "원본 반영 확인 필요: " + (r.get("message") or ""), entity_id=patch["id"],
                                entity_kind="patch", reason_code="reconciliation_required")
            else:  # refused before any write
                if await PS.ledger_row(conn, patch_id) is not None:
                    await PS.ledger_set(conn, patch_id, "refused", {"code": r.get("code"), "message": r.get("message")})
                await PS.set_approval(conn, approval_id, "stale")
                await PS.update_patch(conn, patch_id, status="stale")
                await runs.emit(conn, run_id, "run.phase_changed", f"원본 반영 거절 ({r.get('code')}): {r.get('message')}", entity_id=patch["id"],
                                entity_kind="patch", reason_code=r.get("code"))
            return r

        r = await _once(deps, run_id, f"apply:{approval_id}", "tool", "apply_edit", {"patch_id": patch_id, "approval_id": approval_id}, compute, commit)
        return {"apply_outcome": r["outcome"]}

    return propose_edit, validate_edit, review_report, await_approval, apply_edit, rebase_edit


def _after_text(deps: Deps, patch: dict) -> str:
    before = read_blob(deps.blob_root, patch["before_hash"]).decode("utf-8")
    after = P.apply_edits(patch["path"], before, P.record_edits(patch["edit"]),
                         P.Limits(deps.settings.execution.max_changed_lines, deps.settings.execution.max_replacement_utf8_bytes)).after
    if sha256_hex(after.encode("utf-8")) != patch["after_hash"]:
        raise AgentServiceError(Code.INTERNAL, "수정안 재구성 결과가 기록된 해시와 다릅니다.")
    return after
