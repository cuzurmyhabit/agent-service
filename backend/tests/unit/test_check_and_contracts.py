import json

from agent_service.system import check, health
from agent_service.core.contracts import CONTRACTS_DIR, validate
from agent_service.core.hashing import canonical_hash, canonical_json
from agent_service.llm.ollama_client import ProbeResult


def test_check_without_model_is_not_ready_and_writes_nothing(monkeypatch, tmp_path, settings):  # ENV-01
    monkeypatch.setattr(health, "probe", lambda url, timeout=3.0: ProbeResult(False, error="ConnectError"))
    lock_path = settings.path(settings.model.lock_file)
    existed = lock_path.exists()
    checks = {c.name: c for c in check.collect()}
    assert checks["모델 준비"].ok is False
    assert "make model-up" in checks["모델 준비"].detail
    assert lock_path.exists() == existed  # the check never creates a lock


def test_canonical_json_is_stable():
    a = {"b": 1, "a": [1, {"y": "한", "x": 2}]}
    b = {"a": [1, {"x": 2, "y": "한"}], "b": 1}
    assert canonical_json(a) == canonical_json(b) == '{"a":[1,{"x":2,"y":"한"}],"b":1}'.encode()
    assert canonical_hash(a) == canonical_hash(b)


def test_contract_examples_validate():
    examples = json.loads((CONTRACTS_DIR / "examples.json").read_text())["instances"]
    assert len(examples) >= 7
    for ex in examples:
        assert validate(ex["schema"], ex["value"]) == [], ex["schema"]
