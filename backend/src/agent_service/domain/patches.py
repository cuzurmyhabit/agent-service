"""Patch rules. Pure: no DB, no model, no Docker.

* The model proposes `{source_alias, edits:[{old_text, new_text}], rationale_summary}`; the
  server resolves the alias to a path and content hash, so the model never names paths/hashes.
* Limits: one `.py` source file that is not a test, up to MAX_EDITS non-overlapping edits,
  ≤ 30 changed lines in total, new_text ≤ 2048 UTF-8 bytes in total (bytes, not characters). Every `old_text` must
  match the original file exactly once; no fuzzy matching.
* Name check: an attribute read on a name imported from an already-loaded standard-library
  module must exist (catches `datetime.UTC` after `from datetime import datetime` before any
  container run). Only problems the edit introduces count.
* Tests, skip/xfail markers and process exits cannot be used to make a failure disappear.
* Validation verdict: the original failing tests must fail on the baseline (reproduced) and
  pass with the patch; no test that passed on the baseline may stop passing; no new skips.
* Approval and apply preconditions are checked here so they can be tested without a repo.
"""

from __future__ import annotations

import ast
import difflib
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime

from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.core.hashing import canonical_hash
from agent_service.core.text import split_lines

TEST_PATH = re.compile(r"(^|/)(tests?/|conftest\.py$|test_[^/]*\.py$|[^/]*_test\.py$)")
# Ways to make a failing test "pass" without fixing the cause.
EVASION = re.compile(r"(pytest|unittest|\bskip\w*\b|\bxfail\b|sys\.exit|os\._exit|\bexit\(|\bquit\(|__import__|\beval\(|\bexec\(|subprocess|socket)")


MAX_EDITS = 3


@dataclass(frozen=True)
class Limits:
    max_changed_lines: int = 30
    max_new_text_bytes: int = 2048


def is_test_path(path: str) -> bool:
    return bool(TEST_PATH.search(path))


def anchors(text: str, shown: set[int] | None = None, exclude: set[str] | None = None) -> list[str]:
    """Exact pieces of the file a proposal can replace: every (shown) line, with the lines above it when the line
    alone is not unique. Offering these as the only choices keeps a small model from miscopying `old_text`."""
    rows = split_lines(text)
    out: list[str] = []
    for i, ln in enumerate(rows):
        if not ln.strip() or (shown is not None and i + 1 not in shown) or ln.strip() in (exclude or set()):
            continue
        for first in range(i, max(-1, i - 4), -1):
            piece = "\n".join(rows[first:i + 1])
            if text.count(piece) == 1:
                out.append(piece)
                break
    return list(dict.fromkeys(out))


def fit_new_text(old_text: str, new_text: str) -> str:
    """The same code at the indentation of the text it replaces (models often drop the leading spaces)."""
    def indent(s: str) -> str:
        first = next((ln for ln in s.split("\n") if ln.strip()), "")
        return first[:len(first) - len(first.lstrip())]

    new_text = new_text.rstrip("\n") if not old_text.endswith("\n") else new_text
    old_i, new_i = indent(old_text), indent(new_text)
    if new_text.strip() and old_i.startswith(new_i) and old_i != new_i:
        extra = old_i[len(new_i):]
        return "\n".join(extra + ln if ln.strip() else ln for ln in new_text.split("\n"))
    return new_text


def edit_model_schema(choices: dict[str, list[str]]) -> dict:
    """Decoding schema for one ModelEditProposal call: this call's editable aliases. `old_text` is free text, or one of
    the listed lines of that file (an empty list: free). Free text finds the right place more often (measured); the list
    is for a retry after a miscopied or repeated edit. The reason comes last: asking for it first made the edits worse."""
    def variant(alias: str, lines: list[str]) -> dict:
        old = {"enum": lines} if lines else {"type": "string", "minLength": 1, "maxLength": 4096}
        props = {
            "source_alias": {"const": alias},
            "edits": {"type": "array", "minItems": 1, "maxItems": MAX_EDITS, "items": {
                "type": "object",
                "properties": {"old_text": old, "new_text": {"type": "string", "maxLength": 2048}},
                "required": ["old_text", "new_text"], "additionalProperties": False}},
            "rationale_summary": {"type": "string", "minLength": 1, "maxLength": 300},
        }
        return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}

    variants = [variant(a, lines) for a, lines in sorted(choices.items())]
    return variants[0] if len(variants) == 1 else {"anyOf": variants}


@dataclass(frozen=True)
class EditProposal:
    source_alias: str
    edits: tuple[tuple[str, str], ...]
    rationale: str

    @property
    def old_text(self) -> str:
        return self.edits[0][0]

    @property
    def new_text(self) -> str:
        return self.edits[0][1]

    def as_record(self) -> dict:
        return {"edits": [{"old_text": o, "new_text": n} for o, n in self.edits], "rationale": self.rationale}


def record_edits(edit: dict) -> list[tuple[str, str]]:
    """Edits stored on a patch row (current `{edits:[...]}` or the older single-edit shape)."""
    if "edits" in edit:
        return [(e["old_text"], e["new_text"]) for e in edit["edits"]]
    return [(edit["old_text"], edit["new_text"])]


def parse_edit(raw: str, aliases: set[str]) -> EditProposal:
    """Model output → EditProposal. Every contract violation is MODEL_PROTOCOL_INVALID, so the gateway
    can ask for one repair and the patch round records a refused candidate (never an INTERNAL run failure)."""
    try:
        return _parse_edit(raw, aliases)
    except ValueError as exc:   # includes json.JSONDecodeError
        raise AgentServiceError(Code.MODEL_PROTOCOL_INVALID, f"수정안 출력이 계약을 어겼습니다: {exc}"[:300], http_status=422) from exc


def unchanged_lines(raw: str) -> list[str]:
    """The lines of a proposal that changes nothing (new equals old), else empty. A whole block says nothing about
    which of its lines was meant, so only single-line edits count."""
    try:
        pairs = [(e["old_text"], fit_new_text(e["old_text"], e["new_text"])) for e in json.loads(raw)["edits"]]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []
    return [o.strip() for o, _ in pairs if "\n" not in o.strip()] if pairs and all(o == n for o, n in pairs) else []


def _parse_edit(raw: str, aliases: set[str]) -> EditProposal:
    import json

    if "\u0000TRUNCATED" in raw:
        raise ValueError("출력이 길이 제한에서 잘렸습니다")
    obj = json.loads(raw)
    if not isinstance(obj, dict) or set(obj) != {"source_alias", "edits", "rationale_summary"}:
        raise ValueError("키는 source_alias, edits, rationale_summary 정확히 세 개여야 합니다")
    if obj["source_alias"] not in aliases:
        raise ValueError(f"등록되지 않은 source_alias: {str(obj['source_alias'])[:20]}")
    edits = obj["edits"]
    if not isinstance(edits, list) or not 1 <= len(edits) <= MAX_EDITS:
        raise ValueError(f"edits는 1~{MAX_EDITS}개여야 합니다")
    pairs: list[tuple[str, str]] = []
    for e in edits:
        if not isinstance(e, dict) or set(e) != {"old_text", "new_text"}:
            raise ValueError("edits의 각 항목은 {old_text, new_text}여야 합니다")
        old, new = e["old_text"], e["new_text"]
        if not isinstance(old, str) or not isinstance(new, str) or not old:
            raise ValueError("old_text·new_text는 문자열이고 old_text는 비어 있지 않아야 합니다")
        new = fit_new_text(old, new)
        if old == new:
            raise ValueError("old_text와 new_text가 같습니다")
        pairs.append((old, new))
    rationale = obj["rationale_summary"]
    if not isinstance(rationale, str) or len(rationale) > 300:
        raise ValueError("rationale_summary는 300자 이하 문자열")
    return EditProposal(obj["source_alias"], tuple(pairs), rationale)


@dataclass
class EditResult:
    path: str
    before: str
    after: str
    diff: str
    changed_lines: int


def _reject(message: str, field_: str, expected: str | None = None, actual: str | None = None, code: str = Code.VALIDATION_FAILED) -> AgentServiceError:
    return AgentServiceError(code, message, details=[ErrorDetail(field_, expected, actual)], http_status=422)


def apply_edit(path: str, before: str, old_text: str, new_text: str, limits: Limits = Limits()) -> EditResult:
    """One exact-anchor edit (see apply_edits)."""
    return apply_edits(path, before, [(old_text, new_text)], limits)


def _anchor_hint(before: str, old_text: str) -> list[ErrorDetail]:
    """Feedback only (never used to apply): the first old_text line missing from the file and its closest real line."""
    lines = [ln.rstrip() for ln in before.splitlines()]
    for ln in old_text.splitlines():
        if ln.strip() and ln.rstrip() not in lines:
            close = difflib.get_close_matches(ln.strip(), [x.strip() for x in lines if x.strip()], n=1, cutoff=0.5)
            return [ErrorDetail("old_text_line", "파일에 있는 줄: " + (close[0] if close else "없음"), ln.strip()[:120])]
    return []


def apply_edits(path: str, before: str, edits: list[tuple[str, str]] | tuple[tuple[str, str], ...], limits: Limits = Limits()) -> EditResult:
    """Apply up to MAX_EDITS exact-anchor edits to one file in memory and enforce every patch rule.

    Every old_text is located in the ORIGINAL text (exactly once, no overlaps); a later edit never
    sees an earlier edit's output. Raises on any violation."""
    if not path.endswith(".py"):
        raise _reject("Python 원본 파일만 수정합니다.", "path", "*.py", path)
    if is_test_path(path):
        raise _reject("테스트 파일은 수정할 수 없습니다(테스트·기대값을 바꿔 통과시키지 않음).", "path", "non-test source", path)
    if not 1 <= len(edits) <= MAX_EDITS:
        raise _reject(f"편집은 1~{MAX_EDITS}개입니다.", "edits", f"1..{MAX_EDITS}", str(len(edits)))
    new_bytes = sum(len(n.encode("utf-8")) for _, n in edits)
    if new_bytes > limits.max_new_text_bytes:
        raise _reject("새 텍스트가 바이트 한도를 넘습니다.", "new_text", f"<= {limits.max_new_text_bytes} UTF-8 bytes", str(new_bytes))
    spans: list[tuple[int, int, str]] = []
    for i, (old_text, new_text) in enumerate(edits):
        n = before.count(old_text)
        if n == 0 and new_text.strip() and new_text.strip() in before:   # a misremembered "before", and the real line as the fix
            raise _reject("new_text가 지금 파일에 있는 코드와 똑같아 바뀌는 것이 없습니다. 실패는 바로 이 코드에서 나므로 이 코드를 old_text로 쓰고 new_text를 다르게 쓰세요.",
                          "new_text", "different from the current file", new_text.strip()[:200], code=Code.PATCH_ANCHOR_AMBIGUOUS)
        if n != 1:
            label = f"edits[{i}].old_text" if len(edits) > 1 else "old_text"
            raise AgentServiceError(Code.PATCH_ANCHOR_AMBIGUOUS, "old_text가 정확히 한 곳과 일치하지 않습니다. 퍼지 매칭으로 적용하지 않습니다.",
                                  details=[ErrorDetail(label, "exactly 1 match", str(n)), *(_anchor_hint(before, old_text) if n == 0 else [])],
                                  http_status=422)
        start = before.index(old_text)
        spans.append((start, start + len(old_text), new_text))
    spans.sort()
    for (_, end_a, _), (start_b, _, _) in zip(spans, spans[1:]):
        if start_b < end_a:
            raise _reject("편집 범위가 서로 겹칩니다.", "edits", "non-overlapping", "overlap")
    old_all = "".join(o for o, _ in edits)
    added = set(EVASION.findall("".join(n for _, n in edits))) - set(EVASION.findall(old_all))
    if added:
        raise _reject("테스트 회피·프로세스 종료·외부 실행으로 보이는 코드를 추가할 수 없습니다.", "new_text", "no skip/exit/exec", ", ".join(sorted(map(str, added)))[:80])
    after = before
    for start, end, new_text in reversed(spans):
        after = after[:start] + new_text + after[end:]
    try:
        ast.parse(after, filename=path)
    except SyntaxError as exc:
        raise _reject("수정 결과가 Python 구문 검사를 통과하지 못했습니다.", "new_text", "valid Python", f"line {exc.lineno}: {exc.msg}"[:80])
    introduced = [m for m in missing_stdlib_names(after) if m not in set(missing_stdlib_names(before))]
    if introduced:
        raise _reject("수정 결과가 표준 라이브러리에 없는 이름을 씁니다.", "new_text", "existing attribute", introduced[0][:900])
    lost = [n for n in undefined_names(after) if n not in set(undefined_names(before))]
    if lost:
        raise _reject("수정 후 정의되지 않은 이름을 씁니다(실행하면 NameError).", "new_text", "every used name defined", _undefined_hint(before, lost)[:500])
    diff = unified_diff(path, before, after)
    changed = sum(1 for ln in diff.splitlines() if (ln.startswith("+") or ln.startswith("-")) and not ln.startswith(("+++", "---")))
    if changed > limits.max_changed_lines:
        raise _reject("변경 줄 수가 한도를 넘어 수동 검토 대상입니다.", "edits", f"<= {limits.max_changed_lines} lines", str(changed))
    return EditResult(path, before, after, diff, changed)


def same_behaviour(a: str, b: str) -> bool:
    """Both texts parse to the same program: only comments, parentheses or layout differ."""
    return ast.dump(ast.parse(a)) == ast.dump(ast.parse(b))


def removed_lines(diff: str) -> list[str]:
    """Original lines a diff replaces or deletes (stripped)."""
    return [ln[1:].strip() for ln in diff.splitlines() if ln.startswith("-") and not ln.startswith("---") and ln[1:].strip()]


def changed_lines_text(diff: str, limit: int = 400) -> str:
    """The removed and added lines of a diff, for telling the model what was already tried."""
    rows = [ln for ln in diff.splitlines() if ln[:1] in "+-" and not ln.startswith(("+++", "---"))]
    return " / ".join(ln[0] + " " + ln[1:].strip() for ln in rows)[:limit]


def undefined_names(text: str) -> list[str]:
    """Names read somewhere in the module but bound nowhere in it (imports, assignments, parameters,
    defs, handlers, globals) nor builtins. Deliberately lenient (scope-insensitive): it only exists to
    catch an edit that drops a still-used import. A star import disables the check."""
    import builtins

    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    bound = set(dir(builtins)) | {"__name__", "__file__", "__doc__", "__spec__", "__package__", "__loader__", "__path__",
                                  "__annotations__", "__builtins__", "__class__"}
    used: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            (bound if isinstance(node.ctx, (ast.Store, ast.Del)) else used).add(node.id)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if a.name == "*":
                    return []
                bound.add(a.asname or a.name.split(".")[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound.update(node.names)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            bound.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            bound.add(node.rest)
    return sorted(used - bound)


def _undefined_hint(before: str, names: list[str]) -> str:
    parts = []
    for n in names[:3]:
        src = next((ln.strip() for ln in before.splitlines() if ln.lstrip().startswith(("from ", "import ")) and re.search(rf"\b{re.escape(n)}\b", ln)), None)
        parts.append(f"`{n}`가 수정 후 정의되지 않습니다." + (f" 원래 import 줄 `{src}`에 있던 이름이니 import 줄을 고칠 때 지우지 말고 남기세요." if src else ""))
    return " ".join(parts)


def missing_stdlib_names(text: str) -> list[str]:
    """Attribute reads / from-imports that do not exist on an already-loaded standard-library object.

    Only modules already in sys.modules are inspected (nothing is imported here), and names the
    file rebinds (assignments, parameters, defs) are skipped. A pre-check, not a type checker."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    stdlib = getattr(sys, "stdlib_module_names", frozenset())
    rebound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            rebound.add(node.id)
        elif isinstance(node, ast.arg):
            rebound.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            rebound.add(node.name)
    problems: list[str] = []
    bound: dict[str, tuple[str, object, str, object]] = {}   # local name -> (qualified, object, module name, module)
    import_line: dict[str, str] = {}                          # module -> its single-line `from M import ...` text
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module and node.end_lineno == node.lineno:
            import_line.setdefault(node.module, text.splitlines()[node.lineno - 1].strip())
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module and node.module.split(".")[0] in stdlib:
            mod = sys.modules.get(node.module)
            if mod is None:
                continue
            for a in node.names:
                if a.name == "*":
                    continue
                if not hasattr(mod, a.name):
                    problems.append(f"`from {node.module} import {a.name}`: {node.module} 모듈에 {a.name}이(가) 없습니다")
                else:
                    bound[a.asname or a.name] = (f"{node.module}.{a.name}", getattr(mod, a.name), node.module, mod)
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] in stdlib and a.name in sys.modules and (a.asname or "." not in a.name):
                    bound[a.asname or a.name] = (a.name, sys.modules[a.name], a.name, sys.modules[a.name])
    for name in rebound:
        bound.pop(name, None)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load) and isinstance(node.value, ast.Name) and node.value.id in bound:
            qual, obj, modname, mod = bound[node.value.id]
            if hasattr(obj, node.attr):
                continue
            hint = ""
            if qual != modname and hasattr(mod, node.attr):
                hint = f" {node.attr}는 {modname} 모듈에 있습니다. 편집 두 개로 고치세요:"
                line = import_line.get(modname)
                if line and "(" not in line and "#" not in line:
                    hint += f" ① old_text `{line}` → new_text `{line}, {node.attr}`"
                    first = {"old_text": line, "new_text": f"{line}, {node.attr}"}
                else:
                    hint += f" ① import 줄에 `from {modname} import {node.attr}` 추가"
                    first = {"old_text": "<import 줄>", "new_text": f"<import 줄에 {node.attr} 추가>"}
                hint += f" ② `{node.value.id}.{node.attr}` 대신 `{node.attr}`."
                # a small model follows an output skeleton far better than prose (measured)
                skeleton = {"source_alias": "<같은 별칭>", "edits": [first, {"old_text": "<고칠 줄>", "new_text": f"<{node.attr}를 쓰는 줄>"}],
                            "rationale_summary": "..."}
                hint += " 출력 예: " + json.dumps(skeleton, ensure_ascii=False)
            problems.append(f"`{node.value.id}.{node.attr}`: {qual}에 {node.attr} 속성이 없습니다.{hint}")
    return list(dict.fromkeys(problems))


def unified_diff(path: str, before: str, after: str) -> str:
    """Git-compatible unified diff (accepted by `git apply`), including the no-newline marker."""
    a, b = before.splitlines(keepends=True), after.splitlines(keepends=True)
    out = [f"diff --git a/{path} b/{path}\n", f"--- a/{path}\n", f"+++ b/{path}\n"]
    for ln in list(difflib.unified_diff(a, b, n=3))[2:]:
        if ln.endswith("\n"):
            out.append(ln)
        else:
            out.append(ln + "\n\\ No newline at end of file\n")
    return "".join(out)


def patch_hash(path: str, base_commit: str, before_hash: str, after_hash: str, diff: str) -> str:
    return canonical_hash({"path": path, "base_commit": base_commit, "before_sha256": before_hash, "after_sha256": after_hash, "diff": diff})


# ---------- validation verdict ----------

@dataclass
class TestRun:
    __test__ = False  # not a pytest class
    outcome: str                      # passed | failed | timeout | resource_limit | infrastructure_error
    results: dict[str, str]           # test id -> PASSED / FAILED / ERROR / SKIPPED / XFAIL / XPASS


@dataclass
class Verdict:
    passed: bool
    reasons: list[str] = field(default_factory=list)
    reproduced: bool = False


def judge(failing_ids: list[str], base_target: TestRun, patched_target: TestRun, base_all: TestRun, patched_all: TestRun) -> Verdict:
    reasons: list[str] = []
    for r, name in ((base_target, "기준 실패 재현"), (patched_target, "수정 후 실패 테스트"), (base_all, "기준 전체"), (patched_all, "수정 후 전체")):
        if r.outcome in ("timeout", "resource_limit", "infrastructure_error"):
            reasons.append(f"{name} 실행이 {r.outcome}로 끝나 판단할 수 없음")
    if reasons:
        return Verdict(False, reasons)
    missing = [t for t in failing_ids if t not in base_target.results]
    if missing:
        reasons.append("기준 실행에서 결과가 없는 테스트: " + ", ".join(missing[:3]))
    reproduced = bool(failing_ids) and all(base_target.results.get(t) in ("FAILED", "ERROR") for t in failing_ids)
    if not reproduced:
        reasons.append("원래 실패가 격리 환경에서 재현되지 않음 (수정 효과를 판단할 수 없음)")
    still = [t for t in failing_ids if patched_target.results.get(t) != "PASSED"]
    if still:
        reasons.append("수정 후에도 통과하지 않은 테스트: " + ", ".join(still[:3]))
    broke = [t for t, v in base_all.results.items() if v == "PASSED" and patched_all.results.get(t) != "PASSED"]
    if broke:
        reasons.append("회귀: 기준에서 통과하던 테스트가 실패 " + ", ".join(broke[:3]))
    skips = lambda r: sum(1 for v in r.results.values() if v in ("SKIPPED", "XFAIL"))  # noqa: E731
    if skips(patched_all) > skips(base_all):
        reasons.append("수정 후 건너뛴 테스트가 늘어남")
    if patched_all.outcome != "passed":
        reasons.append("수정 후 전체 테스트가 통과하지 않음")
    return Verdict(not reasons, reasons, reproduced)


# ---------- approval / apply preconditions ----------

def check_approval(approval: dict, patch: dict, now: datetime, expected_patch_hash: str, expected_capsule_hash: str) -> None:
    """Raises APPROVAL_STALE unless this approval authorizes exactly this patch, now."""
    problems: list[ErrorDetail] = []
    if str(approval["patch_id"]) != str(patch["id"]):
        problems.append(ErrorDetail("approval_id", str(patch["id"]), str(approval["patch_id"])))
    if approval["decision"] != "approve" or approval["status"] != "approved":
        problems.append(ErrorDetail("approval.status", "approved", approval["status"]))
    if approval["consumed_at"] is not None:
        problems.append(ErrorDetail("approval.consumed_at", "null", "consumed"))
    if approval["expires_at"] <= now:
        problems.append(ErrorDetail("approval.expires_at", "> now", approval["expires_at"].isoformat()))
    for f, a, p, e in (("patch_hash", approval["patch_hash"], patch["patch_hash"], expected_patch_hash),
                       ("capsule_hash", approval["capsule_hash"], patch["validation_capsule_hash"], expected_capsule_hash)):
        if not (a == p == e):
            problems.append(ErrorDetail(f, p, f"approval={a[:12]} request={e[:12]}"))
    if approval["base_commit"] != patch["base_commit"]:
        problems.append(ErrorDetail("base_commit", patch["base_commit"], approval["base_commit"]))
    if problems:
        raise AgentServiceError(Code.APPROVAL_STALE, "승인이 이 수정안·검증 결과와 맞지 않거나 만료·소비되었습니다.", details=problems, http_status=409)


@dataclass(frozen=True)
class SourceState:
    head: str
    dirty: tuple[str, ...]     # porcelain lines
    file_hash: str | None      # None when the file is missing


def check_source(state: SourceState, base_commit: str, path: str, before_hash: str) -> None:
    """Original repository must still be exactly what the patch was validated against."""
    if state.head != base_commit:
        raise AgentServiceError(Code.APPROVAL_STALE, "원본 HEAD가 검증 기준 커밋과 다릅니다. 새 기준에서 다시 검증·승인해야 합니다.",
                              details=[ErrorDetail("head", base_commit, state.head)], http_status=409)
    if state.dirty:
        raise AgentServiceError(Code.SOURCE_DIRTY, "원본 작업 트리에 커밋되지 않은 변경이 있습니다.",
                              details=[ErrorDetail("working_tree", "clean", "; ".join(state.dirty)[:200])], http_status=409)
    if state.file_hash != before_hash:
        raise AgentServiceError(Code.SOURCE_DIRTY, "대상 파일 내용이 검증 때와 다릅니다.",
                              details=[ErrorDetail(path, before_hash, state.file_hash or "missing")], http_status=409)
