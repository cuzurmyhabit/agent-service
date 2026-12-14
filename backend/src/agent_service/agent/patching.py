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

import ast
import re
from collections.abc import Callable
from dataclasses import dataclass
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
    _tests,
)
from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.core.hashing import canonical_hash, sha256_hex
from agent_service.core.text import split_lines
from agent_service.domain import patches as P
from agent_service.execution import source_repo
from agent_service.execution.docker_runner import TestRequest, outcome_text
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


async def _repo(conn, run: dict) -> tuple[dict, dict]:
    snap = await store.get_snapshot(conn, run["snapshot_id"])
    repo = await store.get_repository(conn, snap["repository_id"])
    return snap, repo


@dataclass
class EditFile:
    """One file offered for the edit."""
    src: dict
    text: str
    focus: list[tuple[int, int]]   # evidence line ranges, cited ones first
    tested: bool                   # defines a function that a failing test calls directly


def _imports(text: str, path: str) -> bool:
    """Does this Python text import the module at `path`?"""
    module = path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return False
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names |= {node.module} | {f"{node.module}.{a.name}" for a in node.names}
    return any(module == n or module.endswith("." + n) for n in names)


async def editable_sources(deps: Deps, run: dict, ev: list[dict], diagnosis: dict, log: str) -> list[EditFile]:
    """Non-test Python files that the evidence points at (max 2): the first cited one, then one whose function a failing
    test calls directly, else the next one. When the first file uses the second and the second fails its own test, the
    second comes first: the inner function is wrong whatever the outer one does."""
    async with deps.pool.connection() as conn:
        by_path = {s["path"]: s for s in await store.snapshot_sources(conn, run["snapshot_id"])}
    cited = set(diagnosis.get("evidence_aliases") or [])
    symbols = ctxb.called_symbols(log, 12)
    out: dict[str, EditFile] = {}
    for e in sorted(ev, key=lambda e: (e["alias"] not in cited, len(e["alias"]), e["alias"])):
        s = by_path.get(e["path"])
        if s is None or not s["path"].endswith(".py") or P.is_test_path(s["path"]):
            continue
        if s["path"] not in out:
            text = read_blob(deps.blob_root, s["content_hash"]).decode("utf-8")
            tested = any(re.search(rf"^\s*(?:async\s+)?(?:def|class)\s+{re.escape(x)}\b", text, re.M) for x in symbols)
            out[s["path"]] = EditFile(s, text, [], tested)
        out[s["path"]].focus.append((e["start_line"], e["end_line"]))
    files = list(out.values())
    files = files[:1] + sorted(files[1:], key=lambda f: not f.tested)[:1]
    return files[::-1] if inner_first(files) else files


def inner_first(files: list[EditFile]) -> bool:
    return len(files) == 2 and files[1].tested and _imports(files[0].text, files[1].src["path"])


def file_view(text: str, focus: list[tuple[int, int]], limit: int) -> tuple[str, set[int]]:
    """The file if it fits, else its imports and the lines around the evidence. Returns (view, line numbers shown)."""
    rows = split_lines(text)
    if len(rows) <= limit:
        return "\n".join(rows), set(range(1, len(rows) + 1))
    head = [i for i, ln in enumerate(rows[:60], 1) if ln.startswith(("import ", "from "))][:limit // 4]
    shown = set(head)
    spans = [(max(1, a), min(len(rows), b)) for a, b in focus] or [(1, 1)]
    for a, b in spans:
        shown |= set(range(a, b + 1)) if len(shown) + (b - a + 1) <= limit else set(range(a, min(b, a + limit - len(shown) - 1) + 1))
    grow = 1
    while len(shown) < limit and grow < len(rows):   # widen every window a line at a time
        for a, b in spans:
            for n in (a - grow, b + grow):
                if 1 <= n <= len(rows) and len(shown) < limit:
                    shown.add(n)
        grow += 1
    out, last = [], 0
    for n in sorted(shown):
        if n != last + 1:
            out.append(f"# …({last + 1}-{n - 1}줄 생략)")
        out.append(rows[n - 1])
        last = n
    if last < len(rows):
        out.append(f"# …({last + 1}-{len(rows)}줄 생략)")
    return "\n".join(out), shown


def edit_messages(log: str, diagnosis: dict, hyp_label: str, files: list[tuple[str, EditFile, str]], feedback: list[str]) -> list[dict]:
    """`files`: (alias, file, the view shown to the model)."""
    body = ["[실패한 검사와 실제 값]", *ctxb.failure_facts(log, 14), "",
            f"[진단] {diagnosis.get('summary', '')[:400]}", f"[주요 가설] {hyp_label[:160]}", ""]
    for alias, f, view in files:
        body += [f"[{alias}] {f.src['path']} (전체 {f.src['line_count']}줄)", "```python", view, "```", ""]
    if inner_first([f for _, f, _ in files][::-1]):
        a, b = files[0], files[1]
        body += [f"[참고] {b[0]}은 {a[0]}을 가져다 씁니다. {a[0]}의 함수를 직접 부르는 검사도 실패했으니 {a[0]}부터 확인하세요.", ""]
    task = (f"원인 코드를 고치는 최소 수정을 제안하세요. 실패한 검사의 입력을 코드에 넣으면 어느 줄에서 기대값과 달라지는지 확인하고 그 줄을 바꿉니다. "
            f"source_alias는 위 파일 별칭 중 하나이고, edits는 같은 파일 안의 편집 1~{P.MAX_EDITS}개입니다. "
            "old_text는 바꿀 줄(파일에 있는 그대로), new_text는 그 자리에 들어갈 코드(들여쓰기 포함, 여러 줄 가능)입니다. "
            "바꿀 필요 없는 줄은 편집에 넣지 않습니다. 테스트 파일·기대값·skip은 바꿀 수 없습니다. 파일에서 쓸 수 있는 이름은 import 줄에 있는 것뿐입니다"
            "(예: `from datetime import datetime`이면 `datetime`은 클래스이고 `datetime.UTC`·`datetime.timezone`은 없습니다). "
            "새 이름이 필요하면 import 줄을 고치는 편집과 사용하는 줄을 고치는 편집으로 나누고, import 줄에 원래 있던 이름은 지우지 않습니다. "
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
        files = [(f"S{i + 1}", f) for i, f in enumerate(await editable_sources(deps, run, ev, diag, log))]
        hyp = next((h["label"] for h in hy if h["alias"] == diag.get("primary_hypothesis")), "")
        msgs, counted, choices = None, None, {}
        dead = set(state.get("patch_dead_lines", []))
        for limit in (MAX_FILE_LINES, 60, 30):
            views = [(a, f, *file_view(f.text, f.focus, limit)) for a, f in files]
            m = edit_messages(log, diag, hyp, [(a, f, v) for a, f, v, _ in views], state.get("patch_feedback", []))
            n = deps.count_tokens(m)
            if n <= s.model.input_target_tokens:
                msgs, counted = m, n
                choices = {a: P.anchors(f.text, shown, dead) for a, f, _, shown in views}
                choices = {a: c for a, c in choices.items() if c} or {a: P.anchors(f.text, shown) for a, f, _, shown in views}
                break
        key = f"edit:{rnd}"
        aliases = {a: (f.src, f.text) for a, f in files}

        async def compute():
            if msgs is None:
                return None
            unchanged: list[str] = []   # lines of a proposal whose new text equals the old one

            def parse(raw: str) -> P.EditProposal:
                unchanged[:] = P.unchanged_lines(raw)
                return P.parse_edit(raw, set(choices))

            schema = P.edit_model_schema(choices if state.get("patch_from_list") else {a: [] for a in choices})
            return *await _model_call(deps, run_id, key, "propose_edit", ctxb.BuiltContext(msgs, counted, 0),
                                      lambda _m: structured(deps.model, msgs, schema, parse, "수정안")), unchanged

        async def commit(conn, produced):
            if produced is None:
                await _phase(conn, run_id, "propose_edit", f"수정안 #{rnd}: 문맥 예산을 넘어 요청하지 않음")
                return {"patch_id": None, "error": "CONTEXT_BUDGET_EXCEEDED", "attempts": 0}
            out, ms, unchanged = produced
            await runs.record_model_call(conn, run_id, key, "propose_edit", out, counted, out.metadata, ms, msgs)
            if out.value is None:
                await _phase(conn, run_id, "propose_edit", f"수정안 #{rnd}: 출력이 계약을 어겨 저장하지 않음")
                return {"patch_id": None, "error": (out.errors[-1] if out.errors else "invalid")[:200], "attempts": out.attempts,
                        "dead_lines": unchanged, "from_list": True}
            e: P.EditProposal = out.value
            src, before = aliases[e.source_alias]
            repeated = False
            dead_lines: list[str] = []   # proposing the same or no change again: these lines are not offered next time
            try:
                res = P.apply_edits(src["path"], before, e.edits, limits)
                if P.same_behaviour(before, res.after):
                    dead_lines = P.removed_lines(res.diff)
                    raise AgentServiceError(Code.VALIDATION_FAILED, "동작이 바뀌지 않는 수정입니다(괄호·주석·줄바꿈만 다름).", http_status=422,
                                            details=[ErrorDetail("new_text", "different program", "기대값과 실제값이 달라진 이유가 되는 연산자·상수·조건·호출 자체를 바꿔야 합니다")])
                for old in await PS.run_patches(conn, run_id):   # at temperature 0 the same edit comes back: do not test it twice
                    if old["path"] == src["path"] and P.same_behaviour(_after_text(deps, old), res.after):
                        dead_lines, repeated = P.removed_lines(res.diff), True
                        raise AgentServiceError(Code.VALIDATION_FAILED, f"수정안 #{old['candidate']}과 같은 수정이며 이미 격리 검증에 실패했습니다.", http_status=422,
                                                details=[ErrorDetail("new_text", "different edit", P.changed_lines_text(res.diff))])
            except AgentServiceError as exc:
                detail = "; ".join(f"{d.field}: {d.actual}" + (f" ({d.expected})" if d.field == "old_text_line" else "") for d in exc.details)
                await _phase(conn, run_id, "propose_edit", f"수정안 #{rnd} 거절 ({exc.code}): {exc.message} {detail}"[:1000])
                # the refused proposal is kept (model output, data only) so failures can be studied later
                return {"patch_id": None, "error": f"{exc.code}: {exc.message} {detail}"[:1000], "attempts": out.attempts, "dead_lines": dead_lines,
                        "from_list": bool(dead_lines) or repeated or exc.code == Code.PATCH_ANCHOR_AMBIGUOUS,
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
            fb.append(f"수정안 #{rnd} 거절: {r.get('error', '')}" + (" 이 줄은 이번 선택지에서 뺐습니다. 원인은 다른 줄에 있습니다." if r.get("dead_lines") else ""))
        return {"patch_round": rnd, "patch_id": r["patch_id"], "patch_feedback": fb,
                "patch_dead_lines": list(state.get("patch_dead_lines", [])) + r.get("dead_lines", []),
                "patch_from_list": bool(state.get("patch_from_list") or r.get("from_list")),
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
                "patch_id": r["patch_id"], "patch_valid": False, "patch_feedback": [], "patch_dead_lines": [], "patch_from_list": False, "approval": None, "apply_outcome": None}

    # ---------- validate_edit ----------
    async def validate_edit(state: State) -> State:
        run_id, patch_id = state["run_id"], state["patch_id"]
        run, _, _, log = await _load(deps, run_id)
        async with deps.pool.connection() as conn:
            patch = await PS.get_patch(conn, patch_id)
            snap, _ = await _repo(conn, run)
        failing = _tests(run, log, state)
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
                await runs.emit(conn, run_id, "experiment.completed", f"{label}: {outcome_text(res)} (TZ={tz}){fake}", entity_id=None,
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
                      + (" | 수정 후 테스트 오류: " + " / ".join(e[:160] for e in errs) if errs else "")
                      + (" | 수정 전과 실제 값이 똑같음: 이 수정은 결과에 영향이 없었으니 다른 연산을 바꾸세요"
                         if errs and errs == (execs.get("validate_base") or {}).get("error_lines") else ""))
        diag = state.get("diagnosis") or {}
        if r["passed"] and diag.get("verdict") == "insufficient_evidence":
            diag = diag | {"verdict": "likely_cause", "missing_information": [],
                           "summary": (diag["summary"] + " (모델은 근거가 부족하다고 보았지만, 이 수정으로 재현된 실패가 사라지고 회귀가 없어 서버가 원인 후보로 올렸습니다.)")}
        return {"patch_valid": r["passed"], "patch_feedback": fb, "diagnosis": diag}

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
