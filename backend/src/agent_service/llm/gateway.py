"""Single entry point for generation calls.

* Exactly one generation request at a time process-wide (LLM-05, OLLAMA_NUM_PARALLEL=1).
* Structured output → strict ActionDecision validation → scope checks.
* At most one repair attempt; nothing is executed during repair.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from agent_service.core.errors import AgentServiceError
from agent_service.domain.actions import (
    ActionDecision,
    CallScope,
    decoding_schema,
    validate_decision,
)

_GENERATION_SLOT = asyncio.Lock()


class JsonModel(Protocol):
    is_fake: bool
    model_id: str

    async def generate_json(self, messages: list[dict[str, str]], schema: dict[str, Any]) -> str: ...


@dataclass
class DecisionOutcome:
    decision: ActionDecision | None
    attempts: int
    errors: list[str] = field(default_factory=list)
    model_id: str = ""
    is_fake: bool = False

    @property
    def value(self) -> ActionDecision | None:
        return self.decision


async def call_serialized(model: JsonModel, messages: list[dict[str, str]], schema: dict[str, Any]) -> str:
    """One generation at a time. A call cut short client-side (cancel/timeout) leaves the server's
    completion unconfirmed: the next call first confirms the server is idle (REC-05)."""
    from agent_service.core.errors import Code
    from agent_service.llm import cancel_guard as G

    guard = getattr(model, "guard_path", None)
    async with _GENERATION_SLOT:
        if guard is not None and G.read(guard) is not None:
            confirm = getattr(model, "confirm_idle", None)
            if confirm is None or not await confirm():
                raise AgentServiceError(Code.MODEL_UNAVAILABLE, G.HINT, retryable=True, http_status=503)
            G.clear(guard)
        try:
            return await model.generate_json(messages, schema)
        except asyncio.CancelledError:
            if guard is not None:
                G.mark(guard, "generation cancelled by the worker")
            raise
        except AgentServiceError as exc:
            if guard is not None and exc.code == Code.MODEL_TIMEOUT:
                G.mark(guard, "generation timed out client-side")
            raise


def generation_slot_busy() -> bool:
    return _GENERATION_SLOT.locked()


@dataclass
class StructuredOutcome:
    value: Any
    attempts: int
    errors: list[str] = field(default_factory=list)
    model_id: str = ""
    is_fake: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


async def structured(model: JsonModel, messages: list[dict[str, str]], schema: dict[str, Any],
                     parse: Callable[[str], Any], what: str = "JSON") -> StructuredOutcome:
    """Constrained generation + server validation with at most one repair (nothing executes meanwhile)."""
    outcome = StructuredOutcome(None, 0, model_id=model.model_id, is_fake=model.is_fake)
    convo = list(messages)
    for attempt in (1, 2):
        outcome.attempts = attempt
        raw = await call_serialized(model, convo, schema)
        outcome.metadata = dict(getattr(model, "last_metadata", {}) or {})
        try:
            outcome.value = parse(raw)
            return outcome
        except AgentServiceError as exc:
            outcome.errors.append(exc.message)
            if attempt == 2:
                break
            convo = convo + [
                {"role": "assistant", "content": raw[:2000]},
                {"role": "user", "content": f"직전 출력이 계약을 위반했습니다: {exc.message}\n{what} 스키마에 맞는 JSON 객체 하나만 다시 출력하세요."},
            ]
    return outcome


async def decide(model: JsonModel, messages: list[dict[str, str]], scope: CallScope) -> DecisionOutcome:
    out = await structured(model, messages, decoding_schema(scope), lambda raw: validate_decision(raw, scope), "ActionDecision")
    return DecisionOutcome(out.value, out.attempts, out.errors, out.model_id, out.is_fake)
