import pytest

from agent_service.core.errors import AgentServiceError
from agent_service.llm.lock import ModelLock, require_resolved, verify_tag_digest
from agent_service.llm.ollama_model import OllamaJsonModel

DIG = "a" * 64


def lock(status="resolved", digest=DIG):
    return ModelLock({"status": status, "ollama": {"source_tag": "qwen3:8b-q4_K_M", "local_alias": "agent-service-qwen3:approved", "manifest_digest": digest}})


@pytest.mark.parametrize("lk", [None, lock("unresolved", None), lock("candidate"), lock("gate_failed"), lock(digest="500a1f067a9f")])
def test_unresolved_or_short_digest_blocks_inference(lk):
    with pytest.raises(AgentServiceError) as e:
        require_resolved(lk)
    assert e.value.code == "MODEL_NOT_LOCKED"


def test_digest_mismatch():  # ENV-02
    with pytest.raises(AgentServiceError) as e:
        verify_tag_digest(lock(), [{"name": "agent-service-qwen3:approved", "digest": "b" * 64}])
    assert e.value.code == "MODEL_DIGEST_MISMATCH"


def test_alias_missing():
    with pytest.raises(AgentServiceError) as e:
        verify_tag_digest(lock(), [{"name": "qwen3:8b-q4_K_M", "digest": DIG}])
    assert e.value.code == "MODEL_MISSING"


def test_digest_match_with_prefix():
    assert verify_tag_digest(lock(), [{"name": "agent-service-qwen3:approved", "digest": "sha256:" + DIG}]) == DIG


def test_real_adapter_refuses_without_lock(settings, tmp_path):
    s = settings.model_copy(update={"model": settings.model.model_copy(update={"lock_file": str(tmp_path / "none.json")})})
    with pytest.raises(AgentServiceError) as e:
        OllamaJsonModel(s)
    assert e.value.code == "MODEL_NOT_LOCKED"


def test_unreachable_server_reports_unavailable(settings):
    s = settings.model_copy(update={"model": settings.model.model_copy(update={"base_url": "http://127.0.0.1:9"})})
    m = OllamaJsonModel(s, lock())
    with pytest.raises(AgentServiceError) as e:
        m.verify()
    assert e.value.code == "MODEL_UNAVAILABLE"
