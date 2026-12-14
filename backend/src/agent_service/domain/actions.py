"""ActionDecision validation.

The model only *proposes* an action. This module decides whether that proposal may
reach a registered tool. It never executes anything itself and has no model or DB
dependency, so the rules are testable without an LLM (LLM-02).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agent_service.core.contracts import validate as validate_contract
from agent_service.core.errors import AgentServiceError, Code, ErrorDetail

ActionName = Literal[
    "search_context",
    "read_source",
    "read_diff",
    "run_repro",
    "plan_comparison",
    "validate_edit",
    "finish",
    "request_input",
]

MAX_LINES_PER_READ = 80


class ActionDecision(BaseModel):
    """Mirror of domain.schema.json#/$defs/ActionDecision (extra fields forbidden)."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    action: ActionName
    target_alias: str | None = Field(max_length=20)
    query: str | None = Field(max_length=300)
    line_start: int | None = Field(ge=1)
    line_end: int | None = Field(ge=1)
    test_ids: list[str] = Field(max_length=20)
    rationale_summary: str = Field(max_length=300)
    question: str | None = Field(max_length=300)


@dataclass(frozen=True)
class AliasEntry:
    """A source the server registered for *this* model call."""

    alias: str
    kind: Literal["source", "diff", "hypothesis", "evidence"]
    entity_id: str
    line_count: int | None = None


@dataclass
class CallScope:
    """What the current model call is allowed to reference."""

    allowed_actions: frozenset[str]
    aliases: dict[str, AliasEntry] = field(default_factory=dict)
    known_test_ids: frozenset[str] = frozenset()

    def register(self, entry: AliasEntry) -> None:
        self.aliases[entry.alias] = entry


def _err(field_name: str, expected: str | None, actual: Any, message: str) -> AgentServiceError:
    return AgentServiceError(
        code=Code.MODEL_PROTOCOL_INVALID,
        message=message,
        details=[ErrorDetail(field_name, expected, None if actual is None else str(actual)[:200])],
        http_status=422,
    )


def parse_action(raw: str | dict) -> ActionDecision:
    """Parse model output strictly. Truncated JSON or extra fields are rejected (LLM-04)."""
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise _err("<root>", "complete JSON object", raw[-40:], f"JSON 파싱 실패: {exc.msg}") from exc
    else:
        data = raw
    problems = validate_contract("ActionDecision", data)
    if problems:
        raise _err(problems[0].split(":", 1)[0], "ActionDecision schema", data, "스키마 위반: " + problems[0])
    try:
        return ActionDecision.model_validate(data)
    except ValidationError as exc:  # defensive: schema and model must agree
        raise _err("<root>", "ActionDecision", data, str(exc.errors()[0]["msg"])) from exc


def check_scope(decision: ActionDecision, scope: CallScope) -> ActionDecision:
    """Apply per-action argument rules. Returns the decision if it may run."""
    a = decision.action
    if a not in scope.allowed_actions:
        raise _err("action", ",".join(sorted(scope.allowed_actions)), a, f"현재 단계에서 허용되지 않은 행동: {a}")

    def need(cond: bool, field_name: str, expected: str, actual: Any) -> None:
        if not cond:
            raise _err(field_name, expected, actual, f"{a}: {field_name} 값이 올바르지 않습니다")

    def unused(*names: str) -> None:
        for n in names:
            v = getattr(decision, n)
            need(v in (None, []), n, "null/empty", v)

    def alias(kinds: tuple[str, ...]) -> AliasEntry:
        t = decision.target_alias
        need(t is not None and t in scope.aliases, "target_alias", "등록된 별칭", t)
        entry = scope.aliases[t]  # type: ignore[index]
        need(entry.kind in kinds, "target_alias", "/".join(kinds), entry.kind)
        return entry

    if a == "search_context":
        need(bool(decision.query and decision.query.strip()), "query", "non-empty", decision.query)
        unused("target_alias", "line_start", "line_end", "test_ids", "question")
    elif a == "read_source":
        entry = alias(("source",))
        s, e = decision.line_start, decision.line_end
        need(s is not None and e is not None, "line_start", "line range", (s, e))
        need(s <= e, "line_end", ">= line_start", e)  # type: ignore[operator]
        need(e - s + 1 <= MAX_LINES_PER_READ, "line_end", f"<= {MAX_LINES_PER_READ} lines", e - s + 1)  # type: ignore[operator]
        if entry.line_count is not None:
            need(e <= entry.line_count, "line_end", f"<= {entry.line_count}", e)  # type: ignore[operator]
        unused("query", "test_ids", "question")
    elif a == "read_diff":
        alias(("diff",))
        unused("query", "line_start", "line_end", "test_ids", "question")
    elif a == "run_repro":
        need(len(decision.test_ids) >= 1, "test_ids", "1+ known test id", decision.test_ids)
        for t in decision.test_ids:
            need(t in scope.known_test_ids, "test_ids", "profile test id", t)
        unused("target_alias", "query", "line_start", "line_end", "question")
    elif a == "plan_comparison":
        alias(("hypothesis",))
        unused("query", "line_start", "line_end", "test_ids", "question")
    elif a == "validate_edit":
        alias(("source",))
        unused("query", "line_start", "line_end", "test_ids", "question")
    elif a == "finish":
        unused("target_alias", "query", "line_start", "line_end", "test_ids", "question")
    elif a == "request_input":
        need(bool(decision.question and decision.question.strip()), "question", "non-empty", decision.question)
        unused("target_alias", "query", "line_start", "line_end", "test_ids")
    return decision


def validate_decision(raw: str | dict, scope: CallScope) -> ActionDecision:
    return check_scope(parse_action(raw), scope)


# Which optional fields each action uses (everything else must be null / empty).
ACTION_FIELDS: dict[str, dict[str, str]] = {
    "search_context": {"query": "text"},
    "read_source": {"target_alias": "source", "line_start": "int", "line_end": "int"},
    "read_diff": {"target_alias": "diff"},
    "run_repro": {"test_ids": "tests"},
    "plan_comparison": {"target_alias": "hypothesis"},
    "validate_edit": {"target_alias": "source"},
    "finish": {},
    "request_input": {"question": "text"},
}

ACTION_LABEL = {   # for people (events); the model sees the action names
    "search_context": "검색", "read_source": "원본 조회", "read_diff": "diff 조회", "run_repro": "격리 재현", "plan_comparison": "비교 실험 계획",
    "validate_edit": "수정 검증", "finish": "조사 마무리", "request_input": "질문",
}

ACTION_HELP = {
    "search_context": "고정 스냅샷 안에서 코드·문서 검색. query만 채운다.",
    "read_source": "등록된 source 별칭의 줄 구간(최대 80줄) 읽기. target_alias, line_start, line_end만 채운다.",
    "read_diff": "등록된 diff 별칭 읽기. target_alias만 채운다.",
    "run_repro": "테스트 프로파일의 테스트 실행. test_ids만 채운다.",
    "plan_comparison": "가설 별칭에 대한 시간대 비교 실험 계획. target_alias만 채운다.",
    "validate_edit": "source 별칭 파일에 대한 수정 검증 요청. target_alias만 채운다.",
    "finish": "조사 종료. 선택 필드는 모두 null.",
    "request_input": "사용자에게 추가 정보 질문. question만 채운다.",
}


def decoding_schema(scope: CallScope) -> dict[str, Any]:
    """Per-call JSON schema used to *constrain decoding* (Ollama `format`).

    One variant per allowed action; unused fields are typed null/empty, aliases and test
    ids are limited to what this call registered. This only narrows what the model can
    emit: every output is still re-validated by parse_action + check_scope.
    """
    variants = []
    for action in sorted(scope.allowed_actions):
        uses = ACTION_FIELDS[action]
        props: dict[str, Any] = {"action": {"const": action}}
        kind = uses.get("target_alias")
        aliases = sorted(a for a, e in scope.aliases.items() if e.kind == kind) if kind else []
        if kind and not aliases:
            continue  # action impossible in this call: nothing to point at
        props["target_alias"] = {"enum": aliases} if kind else {"type": "null"}
        props["query"] = {"type": "string", "minLength": 1, "maxLength": 300} if "query" in uses else {"type": "null"}
        props["line_start"] = {"type": "integer", "minimum": 1} if "line_start" in uses else {"type": "null"}
        props["line_end"] = {"type": "integer", "minimum": 1} if "line_end" in uses else {"type": "null"}
        if "test_ids" in uses:
            if not scope.known_test_ids:
                continue
            props["test_ids"] = {"type": "array", "items": {"enum": sorted(scope.known_test_ids)}, "minItems": 1, "maxItems": 20}
        else:
            props["test_ids"] = {"type": "array", "maxItems": 0}
        props["rationale_summary"] = {"type": "string", "maxLength": 300}
        props["question"] = {"type": "string", "minLength": 1, "maxLength": 300} if "question" in uses else {"type": "null"}
        order = ["action", "target_alias", "query", "line_start", "line_end", "test_ids", "rationale_summary", "question"]
        variants.append({"type": "object", "properties": {k: props[k] for k in order}, "required": order, "additionalProperties": False})
    return {"anyOf": variants}


def action_guide(scope: CallScope) -> str:
    """Short per-call description of the allowed actions and registered aliases."""
    lines = ["허용된 행동:"] + [f"- {a}: {ACTION_HELP[a]}" for a in sorted(scope.allowed_actions)]
    if scope.aliases:
        lines.append("등록된 별칭: " + ", ".join(f"{a}({e.kind}{'' if e.line_count is None else f', {e.line_count}줄'})" for a, e in sorted(scope.aliases.items())))
    if scope.known_test_ids:
        lines.append("테스트 ID: " + ", ".join(sorted(scope.known_test_ids)))
    lines.append("rationale_summary는 한 문장(80자 이내)으로 쓴다.")
    return "\n".join(lines)
