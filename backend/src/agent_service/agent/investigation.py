"""Investigation graph (LangGraph + AsyncPostgresSaver, thread = run.thread_id).

prepare → retrieve → hypothesize → decide ─┬─ search_context / read_source / run_repro → execute → observe → decide
                                           ├─ request_input → await_input (interrupt) → decide
                                           └─ finish / limits → diagnose ─┬─ (likely cause, executor ready) → propose_edit
                                                                          └─ otherwise → finalize
propose_edit → validate_edit ─┬─ passed → review_report → await_approval (interrupt) ─┬─ approve → apply_edit → finalize
                              ├─ failed, candidates left → propose_edit               └─ reject → finalize
                              └─ otherwise → finalize

Graph state holds only small, JSON-safe control data. Domain data (evidence, hypotheses,
events, report) lives in the app DB. Every side-effecting step goes through `_once`: a
ledger lookup, then the work (model or tool, no transaction held), then one app transaction
that writes the domain rows, the events and the ledger row together. A node replayed after
a crash therefore returns the stored result instead of calling the model or tool again.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from agent_service.agent import prompt_context as ctxb
from agent_service.agent import tools as registry
from agent_service.core.config import Settings
from agent_service.core.errors import AgentServiceError, Code
from agent_service.domain.actions import ACTION_LABEL, AliasEntry, CallScope, action_guide
from agent_service.domain.hypotheses import (
    Diagnosis,
    diagnosis_schema,
    hypotheses_schema,
    parse_diagnosis,
    parse_hypotheses,
    render_report,
)
from agent_service.llm.gateway import JsonModel, StructuredOutcome, structured
from agent_service.llm.gateway import decide as model_decide
from agent_service.storage import runs, store


class RunCancelled(Exception):
    pass


class State(TypedDict, total=False):
    run_id: str
    step: int
    model_calls: int
    invalid_streak: int
    stale: int          # consecutive tool executions that produced no new evidence
    notes: list[str]
    user_inputs: list[str]
    pending: dict | None
    stop_reason: str | None
    repro_done: list[str]
    missing_tests: list[str]   # failing tests of the log whose file is not in this snapshot
    reproduced: bool    # an isolated run showed the reported failure
    rechecked: bool     # reproduction tried after a first "insufficient evidence"
    diagnosis: dict | None
    patch_round: int
    patch_id: str | None
    patch_valid: bool
    patch_feedback: list[str]
    patch_from_list: bool         # the next proposal picks `old_text` from the file's real lines
    patch_dead_lines: list[str]   # lines not offered again: changing them was already refused as a repeat
    approval: dict | None
    apply_outcome: str | None


@dataclass
class Deps:
    settings: Settings
    pool: Any                                   # app AsyncConnectionPool
    model: JsonModel
    embedder: Callable[[], Any]                 # lazy E5 loader
    count_tokens: Callable[[list[dict[str, str]]], int]
    blob_root: Path
    executor: Any = None                        # isolated test executor (Docker, or a labelled fake); None → no repro/patch phase


# ---------- helpers ----------

async def _once(deps: Deps, run_id: str, key: str, kind: str, name: str, request: Any,
                compute: Callable[[], Awaitable[Any]], commit: Callable[[psycopg.AsyncConnection, Any], Awaitable[dict]]) -> dict:
    async with deps.pool.connection() as conn:
        stored = await runs.ledger_get(conn, run_id, key)
        if stored is not None:
            return stored
        run = await runs.get_run(conn, run_id)
    if run["status"] == "cancelling":
        raise RunCancelled()
    produced = await compute()
    try:
        async with deps.pool.connection() as conn:
            async with conn.transaction():
                result = await commit(conn, produced)
                await runs.ledger_put(conn, run_id, key, kind, name, request, result)
        return result
    except psycopg.errors.UniqueViolation:  # another attempt already recorded this step
        async with deps.pool.connection() as conn:
            return await runs.ledger_get(conn, run_id, key)


async def _load(deps: Deps, run_id: str) -> tuple[dict, list[dict], list[dict], str]:
    async with deps.pool.connection() as conn:
        run = await runs.get_run(conn, run_id)
        ev = await runs.run_evidence(conn, run_id)
        hy = await runs.run_hypotheses(conn, run_id)
        log = (await runs.get_artifact(conn, run["log_artifact_id"]))["text"]
    return run, ev, hy, log


def _tests(run: dict, log: str, state: State) -> list[str]:
    """Failing tests that can be run here: the ones given with the run, else those of the log that the snapshot has."""
    missing = set(state.get("missing_tests") or [])
    return [t for t in (list(run["test_ids"]) or ctxb.failing_tests(log)) if t not in missing]


def _context_input(run: dict, ev: list[dict], hy: list[dict], log: str, state: State, sources=(), remaining=None) -> ctxb.ContextInput:
    cited = {str(x) for h in hy for x in h["evidence_ids"]}
    return ctxb.ContextInput(
        log_text=log, test_ids=list(run["test_ids"]),
        evidence=[ctxb.EvidenceItem(e["alias"], e["path"], e["start_line"], e["end_line"], e["excerpt"], str(e["id"]) in cited) for e in ev],
        hypotheses=[(h["alias"], h["label"], h["summary"]) for h in hy],
        notes=list(state.get("notes", [])), user_inputs=list(state.get("user_inputs", [])),
        sources=list(sources), remaining_actions=remaining,
    )


async def _model_call(deps: Deps, run_id: str, key: str, purpose: str, built: ctxb.BuiltContext,
                      call: Callable[[list[dict[str, str]]], Awaitable[StructuredOutcome]]) -> tuple[StructuredOutcome, int]:
    t0 = time.monotonic()
    out = await call(built.messages)
    return out, int((time.monotonic() - t0) * 1000)


async def _phase(conn, run_id: str, phase: str, message: str) -> None:
    await runs.update_run(conn, run_id, phase=phase)
    await runs.emit(conn, run_id, "run.phase_changed", message, reason_code=phase)


async def _source_aliases(deps: Deps, run: dict, ev: list[dict], log: str) -> dict[str, dict]:
    """S aliases for this call: files of current evidence, then snapshot files named in the log."""
    async with deps.pool.connection() as conn:
        by_path = {s["path"]: s for s in await store.snapshot_sources(conn, run["snapshot_id"])}
    ordered: list[dict] = []
    for e in ev:
        s = by_path.get(e["path"])
        if s and s not in ordered:
            ordered.append(s)
    for p, _ in ctxb.mentioned_paths(log):
        s = by_path.get(p)
        if s and s not in ordered:
            ordered.append(s)
    return {f"S{i + 1}": s for i, s in enumerate(ordered[:8])}


# ---------- graph ----------

MISSING_TESTS = "로그의 실패 테스트가 이 스냅샷에 없음: {} — 다른 커밋의 로그이거나 커밋되지 않은 파일일 수 있음"

def build_graph(deps: Deps, checkpointer=None):
    s = deps.settings
    target = s.model.input_target_tokens
    max_actions = s.execution.max_actions
    max_calls = s.execution.max_model_calls
    reserve = 4 if deps.executor is not None else 2

    async def prepare(state: State) -> State:
        run_id = state["run_id"]

        async def commit(conn, _):
            run = await runs.get_run(conn, run_id)
            await runs.update_run(conn, run_id, phase="prepare", model_id=deps.model.model_id, model_is_fake=deps.model.is_fake)
            alias, _, digest = deps.model.model_id.partition("@")
            label = "가짜 모델(FakeModel)" if deps.model.is_fake else f"로컬 모델 {alias}" + (f" ({digest[:12]})" if digest else "")
            await runs.emit(conn, run_id, "run.started", f"조사 시작 · {label} · 스냅샷 {str(run['snapshot_id'])[:8]}")
            return {}

        await _once(deps, run_id, "prepare", "tool", "prepare", {}, _noop, commit)
        return {"step": state.get("step", 0), "model_calls": state.get("model_calls", 0), "invalid_streak": 0, "stale": 0,
                "notes": state.get("notes", []), "user_inputs": state.get("user_inputs", []), "pending": None, "stop_reason": None,
                "repro_done": [], "missing_tests": [], "reproduced": False, "rechecked": False, "diagnosis": None, "patch_round": 0, "patch_id": None, "patch_valid": False, "patch_feedback": [], "patch_dead_lines": [], "patch_from_list": False,
                "approval": None, "apply_outcome": None}

    async def retrieve(state: State) -> State:
        run_id = state["run_id"]
        run, _, _, log = await _load(deps, run_id)
        tests = ctxb.failing_tests(log) or list(run["test_ids"])
        keep, _ = ctxb.compact_log(log, 12)
        query = (" ".join(tests[:3]) + " " + " ".join(ln.strip() for ln in keep if "assert" in ln.lower() or "error" in ln.lower()))[:300].strip()
        query = query or log.strip()[:300]

        async with deps.pool.connection() as conn:
            srcs = {x["path"]: x for x in await store.snapshot_sources(conn, run["snapshot_id"])}
        missing = [t for t in tests if t.split("::", 1)[0] not in srcs]

        async def compute():
            emb = await asyncio.to_thread(deps.embedder)   # a first load takes seconds: keep cancel and lease polling alive
            async with deps.pool.connection() as conn:
                # Definitions of the functions the failing assertion calls (exact symbol match), then the log query.
                found = []
                for sym in ctxb.called_symbols(log):
                    found += (await registry.find(conn, str(run["snapshot_id"]), sym, emb, s, limit=3, exact_only=True))[:1]
                found += await registry.find(conn, str(run["snapshot_id"]), query, emb, s, limit=s.retrieval.context_documents + 2)
                # Lines the log points at (e.g. the failing assert) inside the snapshot.
                for path, line in ctxb.failing_lines(log)[:2]:
                    src = srcs.get(path)
                    if src and 1 <= line <= src["line_count"]:
                        a, b = max(1, line - 4), min(src["line_count"], line + 4)
                        found.insert(0, await registry.read_range(conn, run["snapshot_id"], str(src["id"]), a, b, deps.blob_root))
            return found

        async def commit(conn, found):
            await _phase(conn, run_id, "retrieve", "초기 검색: " + query[:120])
            if missing:
                await _phase(conn, run_id, "retrieve", MISSING_TESTS.format(", ".join(missing)[:300]))
            r = await registry.commit_ranges(conn, run_id, found, "retrieve", s.retrieval.context_documents + 4)
            return {"query": query, **r}

        r = await _once(deps, run_id, "retrieve", "tool", "search_context", {"query": query}, compute, commit)
        notes = [f"초기 검색 '{r['query'][:60]}' → " + (", ".join(r["new"]) or "새 근거 없음")]
        if missing:
            notes.append(MISSING_TESTS.format(", ".join(missing)[:300]))
        return {"missing_tests": missing, "notes": state["notes"] + notes}

    async def hypothesize(state: State) -> State:
        run_id = state["run_id"]
        run, ev, hy, log = await _load(deps, run_id)
        if not ev:
            return {"notes": state["notes"] + ["근거가 없어 가설을 만들지 않았습니다."]}
        ci = _context_input(run, ev, hy, log, state)
        aliases = [e["alias"] for e in ev]
        built = ctxb.build(ci, "", "실패 원인 가설을 1~3개 만드세요. label은 원인을 설명하는 한국어 짧은 구(예: '러너 로컬 시간대에 의존하는 날짜 계산')이고 별칭(E1 등)을 이름으로 쓰지 않습니다. summary에는 근거의 어떤 코드가 왜 실패를 만드는지, evidence_aliases에는 그 근거 별칭, expected_observation에는 가설이 맞다면 관찰될 결과를 적습니다.",
                           deps.count_tokens, target)
        shown = {a for a in aliases if f"\n{a} " in "\n" + built.messages[1]["content"]}
        key = "hypothesize"

        async def compute():
            schema = hypotheses_schema(sorted(shown or set(aliases)))
            out, ms = await _model_call(deps, run_id, key, "hypothesize", built,
                                        lambda m: structured(deps.model, m, schema, lambda raw: parse_hypotheses(raw, shown or set(aliases)), "가설"))
            return out, ms

        async def commit(conn, produced):
            out, ms = produced
            await runs.record_model_call(conn, run_id, key, "hypothesize", out, built.counted_tokens, out.metadata, ms, built.messages)
            await _phase(conn, run_id, "hypothesize", "가설 생성")
            if out.value is None:
                return {"created": [], "error": out.errors[-1] if out.errors else "invalid", "attempts": out.attempts}
            by_alias = {e["alias"]: e for e in ev}
            log_rev = await _log_revision(conn, run)
            provided = [by_alias[a]["artifact_revision_id"] for a in sorted(shown)]
            created = []
            for i, d in enumerate(out.value):
                h = await runs.insert_hypothesis(conn, run_id, f"H{i + 1}", d.__dict__, [by_alias[a]["id"] for a in d.evidence_aliases],
                                                 [log_rev, *provided])
                created.append(f"H{i + 1} {d.label}")
                await runs.emit(conn, run_id, "hypothesis.updated", f"가설 H{i + 1}: {d.label}", entity_id=h["id"], entity_kind="hypothesis",
                                changed_ids=[by_alias[a]["id"] for a in d.evidence_aliases])
            return {"created": created, "attempts": out.attempts}

        r = await _once(deps, run_id, key, "model", "hypothesize", {"messages": built.messages}, compute, commit)
        note = ("가설: " + "; ".join(r["created"])) if r["created"] else f"가설 출력이 계약을 어겨 저장하지 않음 ({r.get('error', '')[:80]})"
        return {"model_calls": state["model_calls"] + r.get("attempts", 1), "notes": state["notes"] + [note]}

    async def decide(state: State) -> State:
        run_id, step = state["run_id"], state["step"]
        if step >= max_actions:
            return {"pending": None, "stop_reason": f"행동 한도 {max_actions}회 도달"}
        if state["model_calls"] >= max_calls - reserve:  # keep room for the diagnosis and an edit proposal
            return {"pending": None, "stop_reason": f"모델 호출 한도 {max_calls}회에 근접"}
        if state["invalid_streak"] >= 2:
            return {"pending": None, "stop_reason": "모델 행동 출력이 연속으로 계약을 어김"}
        run, ev, hy, log = await _load(deps, run_id)
        srcs = await _source_aliases(deps, run, ev, log)
        allowed = set(registry.M2_ACTIONS) | ({"run_repro"} if deps.executor is not None else set())
        tests = _tests(run, log, state)
        if set(state.get("repro_done", [])) >= set(tests):
            allowed.discard("run_repro")  # nothing to run, or the same tests already ran in this run
        # Ask a person only for what this installation cannot find out. Once the failure reproduces in isolation, code, tests
        # and environment are all here; before trying, a question about the code would just stop the run.
        tried = bool(state.get("repro_done"))
        can_repro = "run_repro" in allowed or tried
        if len(state["user_inputs"]) >= 2 or state.get("reproduced") or (can_repro and not tried):
            allowed.discard("request_input")
        if tried is False and can_repro and state.get("stale", 0) >= 1:
            allowed = {"run_repro"}   # reading again brought nothing: run the failing test before anything else
        stale_note = "\n직전 행동의 결과는 이미 가진 근거와 같았습니다. 같은 검색이나 같은 구간을 되풀이하지 말고 다른 행동을 고르세요." if state.get("stale", 0) == 1 else ""
        if state.get("stale", 0) >= 2:  # loop guard: searching again has stopped producing evidence
            allowed.discard("search_context")
            stale_note = "\n최근 두 행동이 새 근거를 만들지 못해 이번에는 search_context를 쓸 수 없습니다."
        if state.get("stale", 0) >= 3:  # reading again did not help either: conclude or ask
            allowed.discard("read_source")
            stale_note = "\n최근 세 행동이 새 근거를 만들지 못했습니다. 지금 근거로 finish " + ("하거나 request_input으로 필요한 정보를 물으세요." if "request_input" in allowed else "하세요.")
        aliases = {a: AliasEntry(alias=a, kind="source", entity_id=str(x["id"]), line_count=x["line_count"]) for a, x in srcs.items()}
        aliases |= {e["alias"]: AliasEntry(alias=e["alias"], kind="evidence", entity_id=str(e["id"])) for e in ev}
        aliases |= {h["alias"]: AliasEntry(alias=h["alias"], kind="hypothesis", entity_id=str(h["id"])) for h in hy}
        scope = CallScope(allowed_actions=frozenset(allowed), aliases=aliases, known_test_ids=frozenset(tests))
        ci = _context_input(run, ev, hy, log, state, [(a, x["path"], x["line_count"]) for a, x in srcs.items()], max_actions - step)
        guide = action_guide(scope) + "\n원본 파일 별칭: " + ", ".join(f"{a}={x['path']}({x['line_count']}줄)" for a, x in srcs.items()) + stale_note
        built = ctxb.build(ci, guide, "다음 행동 하나를 고르세요. 코드·설정·테스트 결과는 묻지 말고 허용된 행동으로 직접 확인합니다. 근거가 충분하면 finish"
                           + (", 로그·원본·재현으로 알 수 없는 외부 환경 정보가 꼭 필요하면 request_input을 고릅니다." if "request_input" in allowed else "를 고릅니다."),
                           deps.count_tokens, target)
        key = f"decide:{step}"

        async def compute():
            return await _model_call(deps, run_id, key, "decide", built, lambda m: model_decide(deps.model, m, scope))

        async def commit(conn, produced):
            out, ms = produced
            await runs.record_model_call(conn, run_id, key, "decide", out, built.counted_tokens, getattr(deps.model, "last_metadata", {}), ms, built.messages)
            if out.decision is None:
                await _phase(conn, run_id, "decide", f"행동 {step + 1}: 출력이 계약을 어겨 실행하지 않음")
                return {"decision": None, "error": out.errors[-1] if out.errors else "invalid", "attempts": out.attempts}
            d = out.decision.model_dump()
            resolved = None
            if d["action"] == "read_source":
                src = srcs[d["target_alias"]]
                resolved = {"source_version_id": str(src["id"]), "path": src["path"]}
            await _phase(conn, run_id, "decide", f"행동 {step + 1}: {ACTION_LABEL.get(d['action'], d['action'])} — {d['rationale_summary'][:120]}")
            return {"decision": d, "resolved": resolved, "attempts": out.attempts}

        r = await _once(deps, run_id, key, "model", "decide", {"messages": built.messages}, compute, commit)
        calls = state["model_calls"] + r.get("attempts", 1)
        if r["decision"] is None:
            return {"pending": None, "model_calls": calls, "invalid_streak": state["invalid_streak"] + 1, "step": step + 1,
                    "notes": state["notes"] + [f"행동 {step + 1} 출력 거절: {r.get('error', '')[:80]}"]}
        return {"pending": {**r["decision"], "resolved": r["resolved"]}, "model_calls": calls, "invalid_streak": 0}

    def route_decision(state: State) -> str:
        if state.get("stop_reason"):
            return "diagnose"
        p = state.get("pending")
        if p is None:
            return "decide"
        return {"finish": "diagnose", "request_input": "await_input"}.get(p["action"], "execute")

    def _repro(run: dict, log: str, ids: list[str]):
        """Compute and commit functions of one isolated reproduction (the `run_repro` action and the recheck use it)."""
        tz, from_log = ctxb.env_timezone(log, list(s.comparison.timezones))

        async def compute():
            from agent_service.execution.docker_runner import TestRequest
            from agent_service.execution.workspace import discard, materialize

            async with deps.pool.connection() as conn:
                ws, tree = await materialize(conn, str(run["snapshot_id"]), deps.blob_root, s.data_dir / "work")
            try:
                return await deps.executor.run(TestRequest(str(run["id"]), "repro", ws.resolve(), str(run["snapshot_id"]), tree, ids, tz))
            finally:
                discard(ws)

        async def commit(conn, res):
            from agent_service.execution.docker_runner import outcome_text
            from agent_service.storage import patches as PS

            x = await PS.insert_execution(conn, str(run["id"]), "repro", res)
            failed = [t for t in ids if res.results.get(t) in ("FAILED", "ERROR")]
            fake = " [가짜 실행기]" if res.executor == "fake" else ""
            msg = f"재현 (TZ={tz}{'' if from_log else ', 로그에 시간대 없음'}): {len(failed)}/{len(ids)} 실패 · {outcome_text(res)}{fake}"
            await runs.update_run(conn, str(run["id"]), phase="execute")
            await runs.emit(conn, str(run["id"]), "experiment.completed", msg, reason_code="repro", entity_refs=[x["id"]])
            # an ERROR may only be a package this runner does not have, so it is not called a reproduction
            return {"new": [], "reused": [], "repro": msg, "reproduced": any(res.results.get(t) == "FAILED" for t in ids)}

        return compute, commit

    async def execute(state: State) -> State:
        run_id, step, p = state["run_id"], state["step"], state["pending"]
        run, _, _, log = await _load(deps, run_id)
        key = f"tool:{step}"

        if p["action"] == "search_context":
            async def compute():
                emb = await asyncio.to_thread(deps.embedder)   # a first load takes seconds: keep cancel and lease polling alive
                async with deps.pool.connection() as conn:
                    return await registry.find(conn, str(run["snapshot_id"]), p["query"], emb, s, limit=4)

            async def commit(conn, found):
                await _phase(conn, run_id, "execute", f"검색: {p['query'][:120]}")
                return await registry.commit_ranges(conn, run_id, found, "search", registry.SEARCH_NEW_EVIDENCE)
            what = f"검색 '{p['query'][:60]}'"
        elif p["action"] == "run_repro":
            compute, commit = _repro(run, log, list(p["test_ids"]))
            what = "격리 재현"
        else:  # read_source
            res = p["resolved"]

            async def compute():
                async with deps.pool.connection() as conn:
                    return [await registry.read_range(conn, run["snapshot_id"], res["source_version_id"], p["line_start"], p["line_end"], deps.blob_root)]

            async def commit(conn, found):
                await _phase(conn, run_id, "execute", f"원본 조회: {res['path']}:{p['line_start']}-{p['line_end']}")
                return await registry.commit_ranges(conn, run_id, found, "read", 1)
            what = f"{res['path']}:{p['line_start']}-{p['line_end']} 조회"

        r = await _once(deps, run_id, key, "tool", p["action"], {k: p[k] for k in ("action", "target_alias", "query", "line_start", "line_end", "test_ids")},
                        compute, commit)
        if "repro" in r:
            return {"step": step + 1, "pending": None, "stale": min(state.get("stale", 0), 1), "repro_done": list(state.get("repro_done", [])) + list(p["test_ids"]),
                    "reproduced": bool(state.get("reproduced") or r.get("reproduced")),
                    "notes": state["notes"] + [r["repro"]]}
        got = ", ".join(r["new"]) or ("새 근거 없음 (이미 있는 근거: " + ", ".join(r["reused"]) + ")" if r["reused"] else "결과 없음")
        stale = 0 if r["new"] else state.get("stale", 0) + 1
        return {"step": step + 1, "pending": None, "stale": stale, "notes": state["notes"] + [f"{what} → {got}"]}

    async def observe(state: State) -> State:
        return {"notes": state["notes"][-8:]}  # bounded working memory; the DB keeps everything

    async def await_input(state: State) -> State:
        run_id, step, p = state["run_id"], state["step"], state["pending"]
        answer = interrupt({"question": p["question"]})  # pauses here; worker marks waiting_input and releases the slot

        async def commit(conn, _):
            await runs.update_run(conn, run_id, pending_question=None)
            await _phase(conn, run_id, "await_input", "사용자 보완 입력을 받았습니다")
            return {"answer": str(answer)[:8192]}

        r = await _once(deps, run_id, f"input:{step}", "tool", "request_input", {"question": p["question"]}, _noop, commit)
        return {"step": step + 1, "pending": None, "user_inputs": state["user_inputs"] + [r["answer"]],
                "notes": state["notes"] + [f"질문 '{p['question'][:60]}'에 사용자 입력 받음"]}

    async def diagnose(state: State) -> State:
        run_id = state["run_id"]
        run, ev, hy, log = await _load(deps, run_id)
        ev_alias = [e["alias"] for e in ev]
        h_alias = [h["alias"] for h in hy]
        key = "finalize" if not state.get("rechecked") else "finalize:2"  # ledger key of the diagnosis call
        can_call = state["model_calls"] < max_calls
        built = None
        if can_call:
            ci = _context_input(run, ev, hy, log, state)
            built = ctxb.build(ci, "", ("조사 결과를 정리하세요. likely_cause는 확정 판정이 아니라 '실험 전 원인 후보'입니다. 실패한 기대값과 그 값을 만드는 코드 줄이 근거에 함께 있으면 "
                               "likely_cause를 고르고 주요 가설과 그 코드·테스트 근거 별칭을 적습니다. 실패한 테스트나 관련 코드를 근거에서 찾지 못했을 때만 "
                               "insufficient_evidence와 부족한 정보를 적습니다. 재현·비교 실험이 없다는 이유만으로 근거 부족이라 하지 않습니다."
                               + (" 보고된 실패는 격리 환경에서 이 저장소 코드만으로 재현되었습니다. 따라서 실패를 만드는 코드는 저장소 안에 있습니다." if state.get("reproduced") else "")
                               + (" 앞선 판단은 근거 부족이었습니다. 부족하다고 한 코드가 위 근거에 이미 실려 있는지 먼저 다시 읽고 판단하세요." if state.get("rechecked") else "")),
                               deps.count_tokens, target)

        async def compute():
            if built is None:
                return None
            schema = diagnosis_schema(ev_alias, h_alias)
            return await _model_call(deps, run_id, key, "finalize", built,
                                     lambda m: structured(deps.model, m, schema, lambda raw: parse_diagnosis(raw, set(ev_alias), set(h_alias)), "진단"))

        async def commit(conn, produced):
            if produced is not None:
                out, ms = produced
                await runs.record_model_call(conn, run_id, key, "finalize", out, built.counted_tokens, out.metadata, ms, built.messages)
                diag = out.value
                if diag is None:
                    diag = Diagnosis("insufficient_evidence", None, "모델 진단 출력이 계약을 어겨 결론을 내리지 않았습니다.", (), ("유효한 진단 출력",))
            else:
                diag = Diagnosis("insufficient_evidence", None, "모델 호출 한도에 도달해 결론을 내리지 않았습니다.", (), ("추가 조사",))
            await _phase(conn, run_id, "diagnose", "진단: " + ("원인 후보" if diag.verdict == "likely_cause" else "근거 부족"))
            return {"diagnosis": {"verdict": diag.verdict, "primary_hypothesis": diag.primary_hypothesis, "summary": diag.summary,
                                  "evidence_aliases": list(diag.evidence_aliases), "missing_information": list(diag.missing_information),
                                  "downgraded": diag.downgraded},
                    "attempts": produced[0].attempts if produced else 0}

        r = await _once(deps, run_id, key, "model", "finalize", {"messages": built.messages if built else None}, compute, commit)
        return {"diagnosis": r["diagnosis"], "model_calls": state["model_calls"] + r.get("attempts", 0)}

    async def recheck(state: State) -> State:
        """Before an investigation ends without a cause: does the failure reproduce here at all? The small model often
        finishes without trying. The result is a fact for a second verdict, or for the report when it does not reproduce."""
        if state.get("repro_done"):   # already known to reproduce: only the second verdict is missing
            return {"rechecked": True}
        run_id = state["run_id"]
        run, _, _, log = await _load(deps, run_id)
        ids = _tests(run, log, state)[:20]
        compute, commit = _repro(run, log, ids)
        r = await _once(deps, run_id, "recheck", "tool", "run_repro", {"test_ids": ids}, compute, commit)
        return {"rechecked": True, "repro_done": ids, "reproduced": r["reproduced"], "notes": state["notes"] + [r["repro"]]}

    async def route_recheck(state: State) -> str:
        return "diagnose" if state.get("reproduced") and state["model_calls"] < max_calls else "finalize"

    async def route_diagnosis(state: State) -> str:
        diag = state.get("diagnosis") or {}
        if (deps.executor is not None and diag.get("verdict") == "insufficient_evidence" and not state.get("rechecked")
                and (state.get("reproduced") or not state.get("repro_done"))):
            run, _, _, log = await _load(deps, state["run_id"])
            if _tests(run, log, state):
                return "recheck"
        # a reproduced failure with a hypothesis: an edit can be tried, and the isolated tests decide whether it was the cause
        testable = diag.get("verdict") == "likely_cause" or (state.get("reproduced") and diag.get("primary_hypothesis"))
        if deps.executor is None or not testable or state["model_calls"] >= max_calls:
            return "finalize"
        run, ev, _, log = await _load(deps, state["run_id"])
        from agent_service.agent.patching import editable_sources

        return "propose_edit" if await editable_sources(deps, run, ev, diag, log) else "finalize"

    def route_edit(state: State) -> str:
        if state.get("patch_id"):
            return "validate_edit"
        return _retry_or_finalize(state)

    def _retry_or_finalize(state: State) -> str:
        if state.get("patch_round", 0) < s.execution.max_patch_candidates and state["model_calls"] < max_calls:
            return "propose_edit"
        return "finalize"

    def route_validation(state: State) -> str:
        return "review_report" if state.get("patch_valid") else _retry_or_finalize(state)

    def route_approval(state: State) -> str:
        return "apply_edit" if (state.get("approval") or {}).get("decision") == "approve" else "finalize"

    async def finalize(state: State) -> State:
        run_id = state["run_id"]
        run, ev, hy, _ = await _load(deps, run_id)
        stop = state.get("stop_reason") or "모델이 조사 종료를 선택"
        dj = state.get("diagnosis") or {"verdict": "insufficient_evidence", "primary_hypothesis": None, "summary": "진단 없음",
                                          "evidence_aliases": [], "missing_information": [], "downgraded": False}
        diag = Diagnosis(dj["verdict"], dj["primary_hypothesis"], dj["summary"], tuple(dj["evidence_aliases"]),
                         tuple(dj["missing_information"]), dj.get("downgraded", False))

        async def commit(conn, _):
            from agent_service.storage import patches as PS

            patch_lines = await _patch_section(conn, run_id, state)
            refused = [f for f in state.get("patch_feedback", []) if " 거절: " in f]
            if refused:   # otherwise the report would not say why there is no (or a later) candidate
                why = list(dict.fromkeys(f.split(" 거절: ", 1)[1] for f in refused))   # the same refusal several times is one line
                patch_lines += [f"제안 {len(refused)}개는 서버 검사에서 거절되어 실행하지 않음:", *(f"  - {w[:220]}" for w in why[-3:])]
            if state.get("repro_done") and not patch_lines:
                patch_lines = ["격리 재현: " + ("보고된 실패가 이 저장소에서 재현됨" if state.get("reproduced") else
                                                "보고된 실패가 이 환경에서는 재현되지 않음 — CI의 패키지 버전·환경 변수·외부 서비스를 확인하세요")]
            if state.get("missing_tests"):
                patch_lines += [MISSING_TESTS.format(", ".join(state["missing_tests"])[:300])]
            report = render_report(diag, model_id=deps.model.model_id, is_fake=deps.model.is_fake,
                                   evidence={e["alias"]: f"{e['path']}:{e['start_line']}-{e['end_line']}" for e in ev},
                                   hypotheses={h["alias"]: h["label"] for h in hy}, stop_reason=stop, patch_lines=patch_lines)
            art = await runs.insert_artifact(conn, run_id, "report", report)
            status = "completed" if diag.verdict == "likely_cause" else "inconclusive"
            await runs.update_run(conn, run_id, status=status, phase="finalize", report_text=report)
            applied = state.get("apply_outcome") == "applied"
            msg = ("원인 후보 진단, 검증된 수정안을 승인 후 원본에 반영" if applied else
                   "원인 후보 진단 (미검증)" if status == "completed" else "근거 부족으로 결론 보류")
            await runs.emit(conn, run_id, "run.finished", msg, reason_code=status, entity_refs=[art["id"]])
            _ = PS
            return {"status": status}

        await _once(deps, run_id, "report", "tool", "finalize", {}, _noop, commit)
        return {}

    from agent_service.agent.patching import make_nodes

    propose_edit, validate_edit, review_report, await_approval, apply_edit, rebase_edit = make_nodes(deps)

    async def route_start(state: State) -> str:
        async with deps.pool.connection() as conn:
            run = await runs.get_run(conn, state["run_id"])
        return "rebase_edit" if run.get("rebase_of_patch_id") else "prepare"

    def route_rebase(state: State) -> str:
        return "validate_edit" if state.get("patch_id") else "finalize"

    g = StateGraph(State)
    for name, fn in [("prepare", prepare), ("retrieve", retrieve), ("hypothesize", hypothesize), ("decide", decide), ("execute", execute),
                     ("observe", observe), ("await_input", await_input), ("diagnose", diagnose), ("recheck", recheck), ("propose_edit", propose_edit),
                     ("validate_edit", validate_edit), ("review_report", review_report), ("await_approval", await_approval),
                     ("apply_edit", apply_edit), ("rebase_edit", rebase_edit), ("finalize", finalize)]:
        g.add_node(name, fn)
    g.add_conditional_edges(START, route_start, ["prepare", "rebase_edit"])
    g.add_conditional_edges("rebase_edit", route_rebase, ["validate_edit", "finalize"])
    g.add_edge("prepare", "retrieve")
    g.add_edge("retrieve", "hypothesize")
    g.add_edge("hypothesize", "decide")
    g.add_conditional_edges("decide", route_decision, ["execute", "await_input", "diagnose", "decide"])
    g.add_conditional_edges("diagnose", route_diagnosis, ["propose_edit", "recheck", "finalize"])
    g.add_conditional_edges("recheck", route_recheck, ["diagnose", "finalize"])
    g.add_conditional_edges("propose_edit", route_edit, ["validate_edit", "propose_edit", "finalize"])
    g.add_conditional_edges("validate_edit", route_validation, ["review_report", "propose_edit", "finalize"])
    g.add_edge("review_report", "await_approval")
    g.add_conditional_edges("await_approval", route_approval, ["apply_edit", "finalize"])
    g.add_edge("apply_edit", "finalize")
    g.add_edge("execute", "observe")
    g.add_edge("observe", "decide")
    g.add_edge("await_input", "decide")
    g.add_edge("finalize", END)
    return g.compile(checkpointer=checkpointer)


async def _noop() -> None:
    return None


async def _log_revision(conn, run: dict):
    cur = conn.cursor()
    row = await (await cur.execute(
        "SELECT id FROM app.artifact_revisions WHERE entity_id=%s ORDER BY revision DESC LIMIT 1", (run["log_artifact_id"],)
    )).fetchone()
    if row is None:
        raise AgentServiceError(Code.INTERNAL, "실패 로그 자료 버전이 없습니다.")
    return row[0]


async def _patch_section(conn, run_id: str, state: State) -> list[str]:
    """Report lines about the edit phase, from the DB (the source of truth)."""
    from agent_service.storage import patches as PS

    ps = await PS.run_patches(conn, run_id)
    if not ps:
        return []
    lines = []
    for p in ps:
        lines.append(f"수정안 #{p['candidate']} {p['path']}: " + {
            "proposed": "제안됨", "validation_failed": "격리 검증 실패", "validated_waiting_review": "검증 통과 · 승인 대기",
            "approved": "승인됨 · 반영 전", "rejected": "승인 거절 · 원본 변경 없음", "stale": "승인 만료·기준 변경 · 원본 변경 없음",
            "applied": "승인 후 원본 작업 트리에 반영 (커밋·stage 없음)", "reconciliation_required": "반영 상태 확인 필요 (자동 재적용 안 함)"}[p["status"]])
        for reason in (p["failure_reasons"] or [])[:3]:
            lines.append(f"  - {reason}")
    if state.get("apply_outcome") == "refused":
        lines.append("원본 반영 직전 검사에서 거절되었습니다 (HEAD·작업 트리·파일 해시·승인 확인).")
    return lines
