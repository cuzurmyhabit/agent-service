"""Real local model checks (`make eval`). Skipped unless the dedicated server and a resolved lock exist."""

import pytest

from agent_service.core.config import load_settings
from agent_service.core.errors import AgentServiceError
from agent_service.llm.capability import run_gate
from agent_service.llm.ollama_model import OllamaJsonModel

pytestmark = pytest.mark.model


@pytest.fixture
def real_model():
    try:
        m = OllamaJsonModel(load_settings())
        m.verify()
    except AgentServiceError as exc:
        pytest.skip(f"실제 모델 미준비: {exc.code}")
    return m


async def test_structured_output_gate(real_model):  # LLM-01
    res = await run_gate(real_model)
    assert res["valid"] >= res["threshold"], res["cases"]
