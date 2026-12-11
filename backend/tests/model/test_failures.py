"""Reproduce model failure paths against the real dedicated server."""

import pytest

from agent_service.core.config import load_settings
from agent_service.domain.actions import CallScope
from agent_service.core.errors import AgentServiceError
from agent_service.llm.capability import ALL_ACTIONS, GATE_CASES, gate_messages
from agent_service.llm.gateway import decide
from agent_service.llm.lock import ModelLock, load_lock
from agent_service.llm.ollama_model import OllamaJsonModel

pytestmark = pytest.mark.model


@pytest.fixture
def settings():
    return load_settings()


@pytest.fixture
def lock(settings):
    lk = load_lock(settings.path(settings.model.lock_file))
    if lk is None or not lk.resolved:
        pytest.skip("모델 잠금 미확정")
    return lk


def with_ollama(lk: ModelLock, **changes) -> ModelLock:
    raw = {**lk.raw, "ollama": {**lk.raw["ollama"], **changes}}
    return ModelLock(raw)


async def test_missing_alias(settings, lock):
    m = OllamaJsonModel(settings, with_ollama(lock, local_alias="agent-service-none:missing"))
    with pytest.raises(AgentServiceError) as e:
        await m.generate_json(gate_messages(GATE_CASES[0]), {})
    assert e.value.code == "MODEL_MISSING"


async def test_digest_mismatch(settings, lock):  # ENV-02
    m = OllamaJsonModel(settings, with_ollama(lock, manifest_digest="0" * 64))
    with pytest.raises(AgentServiceError) as e:
        await m.generate_json(gate_messages(GATE_CASES[0]), {})
    assert e.value.code == "MODEL_DIGEST_MISMATCH"


async def test_truncated_json_is_not_accepted(settings, lock):  # LLM-04
    m = OllamaJsonModel(settings, lock, num_predict=8)
    out = await decide(m, gate_messages(GATE_CASES[0]), CallScope(allowed_actions=ALL_ACTIONS))
    assert out.decision is None and out.attempts == 2
    assert m.last_metadata.get("done_reason") == "length"


async def test_timeout(settings, lock):
    m = OllamaJsonModel(settings, lock, timeout=0.05)
    with pytest.raises(AgentServiceError) as e:
        await m.generate_json(gate_messages(GATE_CASES[1]), {"type": "object"})
    assert e.value.code == "MODEL_TIMEOUT"


async def test_server_down(settings, lock):
    s = settings.model_copy(update={"model": settings.model.model_copy(update={"base_url": "http://127.0.0.1:11499"})})
    m = OllamaJsonModel(s, lock)
    with pytest.raises(AgentServiceError) as e:
        await m.generate_json(gate_messages(GATE_CASES[0]), {})
    assert e.value.code == "MODEL_UNAVAILABLE"
