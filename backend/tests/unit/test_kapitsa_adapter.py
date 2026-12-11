"""Kapitsa adapter without a server: config switch, file-hash lock, request shape, truncation."""

import asyncio
import json

import httpx
import pytest

from agent_service.core.config import ConfigError, config_path, load_settings
from agent_service.core.errors import AgentServiceError
from agent_service.llm import kapitsa_model as K
from agent_service.llm.factory import make_model
from agent_service.llm.lock import ModelLock


def kap_settings(tmp_path, lock: dict | None):
    from agent_service.core.config import BACKEND_ROOT

    lock_file = tmp_path / "lock.json"
    if lock is not None:
        lock_file.write_text(json.dumps(lock))
    return load_settings(BACKEND_ROOT / "config" / "app.kapitsa.yaml", {"model.lock_file": str(lock_file)})


def make_lock(model_dir, status="resolved"):
    files = K.folder_files(model_dir)
    return {"status": status, "kapitsa": {"source_tag": "x@1", "local_alias": "qwen3.5-9b", "model_dir": str(model_dir),
                                          "files": files, "weights_fingerprint": K.fingerprint(files)}}


def test_config_switch_only_accepts_yaml_inside_config(monkeypatch):
    monkeypatch.setenv("AGENT_SERVICE_CONFIG", "config/app.kapitsa.yaml")
    assert config_path().name == "app.kapitsa.yaml"
    for bad in ("/etc/passwd", "config/../pyproject.toml", "backend/app.yaml"):
        monkeypatch.setenv("AGENT_SERVICE_CONFIG", bad)
        with pytest.raises(ConfigError):
            config_path()


def test_kapitsa_config_is_app_yaml_except_the_model_section():
    from agent_service.core.config import BACKEND_ROOT

    a = load_settings(BACKEND_ROOT / "config" / "app.yaml").model_dump()
    b = load_settings(BACKEND_ROOT / "config" / "app.kapitsa.yaml").model_dump()
    assert {k for k in a if a[k] != b[k]} == {"model"}
    assert b["model"]["runtime"] == "kapitsa_macos" and b["model"]["base_url"].startswith("http://127.0.0.1:")
    for k in ("context_tokens", "input_target_tokens", "output_max_tokens", "temperature", "reasoning"):
        assert a["model"][k] == b["model"][k]


def test_unlocked_or_ollama_lock_refuses_inference(tmp_path):
    with pytest.raises(AgentServiceError) as e:
        make_model(kap_settings(tmp_path, None))
    assert e.value.code == "MODEL_NOT_LOCKED"
    ollama = {"status": "resolved", "ollama": {"local_alias": "a", "source_tag": "b", "manifest_digest": "0" * 64}}
    with pytest.raises(AgentServiceError) as e:
        make_model(kap_settings(tmp_path, ollama))
    assert e.value.code == "MODEL_NOT_LOCKED"


def test_changed_model_file_blocks_the_call(tmp_path):
    d = tmp_path / "m"
    (d / "dflash2").mkdir(parents=True)
    (d / "model.safetensors").write_bytes(b"w" * 100)
    (d / "dflash2" / "model.safetensors").write_bytes(b"d" * 10)
    lock = ModelLock(make_lock(d))
    assert lock.runtime == "kapitsa" and lock.resolved and K.verify_files(lock) == lock.digest
    (d / "dflash2" / "model.safetensors").write_bytes(b"e" * 11)       # drafter swapped
    with pytest.raises(AgentServiceError) as e:
        K.verify_files(lock)
    assert e.value.code == "MODEL_DIGEST_MISMATCH" and any("dflash2/model.safetensors" in x.field for x in e.value.details)
    (d / "dflash2" / "model.safetensors").write_bytes(b"d" * 10)       # restored: passes again
    assert K.verify_files(lock) == lock.digest
    (d / "extra.bin").write_bytes(b"x")                                  # an added file is a change too
    with pytest.raises(AgentServiceError) as e:
        K.verify_files(lock)
    assert any("extra.bin" in x.field for x in e.value.details)


class _Fake:
    def __init__(self, reply):
        self.reply, self.sent = reply, []

    def client(self, base_url, timeout):
        fake = self

        class C:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, path, json):
                fake.sent.append((path, json))
                return httpx.Response(200, json=fake.reply)

        return C()


def adapter(tmp_path, monkeypatch, reply):
    d = tmp_path / "m"
    d.mkdir()
    (d / "w").write_bytes(b"w")
    s = kap_settings(tmp_path, make_lock(d))
    fake = _Fake(reply)
    monkeypatch.setattr(K, "safe_async_client", fake.client)
    monkeypatch.setattr(K, "probe_models", lambda *a, **k: ["qwen3.5-9b"])
    return make_model(s), fake


def test_request_is_schema_constrained_greedy_and_thinking_off(tmp_path, monkeypatch):
    m, fake = adapter(tmp_path, monkeypatch, {"choices": [{"message": {"content": '{"a":1}'}, "finish_reason": "stop"}],
                                               "usage": {"prompt_tokens": 50, "completion_tokens": 5}})
    schema = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]}
    assert asyncio.run(m.generate_json([{"role": "user", "content": "x"}], schema)) == '{"a":1}'
    path, body = fake.sent[0]
    assert path == "/v1/chat/completions" and body["model"] == "qwen3.5-9b" and body["temperature"] == 0
    assert body["response_format"] == {"type": "json_schema", "json_schema": {"name": "agent_service", "schema": schema, "strict": True}}
    assert body["chat_template_kwargs"] == {"enable_thinking": False} and body["max_tokens"] == 1024
    assert m.last_metadata["prompt_eval_count"] == 50 and m.last_metadata["eval_count"] == 5
    assert m.model_id.startswith("kapitsa:qwen3.5-9b@")


def test_truncated_reply_is_never_valid(tmp_path, monkeypatch):
    m, _ = adapter(tmp_path, monkeypatch, {"choices": [{"message": {"content": '{"a":'}, "finish_reason": "length"}], "usage": {}})
    assert asyncio.run(m.generate_json([{"role": "user", "content": "x"}], {"type": "object"})).endswith("\u0000TRUNCATED")


def test_server_without_the_locked_model_is_refused(tmp_path, monkeypatch):
    m, _ = adapter(tmp_path, monkeypatch, {})
    monkeypatch.setattr(K, "probe_models", lambda *a, **k: ["qwen3.5-4b"])
    with pytest.raises(AgentServiceError) as e:
        asyncio.run(m.generate_json([{"role": "user", "content": "x"}], {"type": "object"}))
    assert e.value.code == "MODEL_MISSING"
    monkeypatch.setattr(K, "probe_models", lambda *a, **k: None)
    with pytest.raises(AgentServiceError) as e:
        asyncio.run(m.generate_json([{"role": "user", "content": "x"}], {"type": "object"}))
    assert e.value.code == "MODEL_UNAVAILABLE"
