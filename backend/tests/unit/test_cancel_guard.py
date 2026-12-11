"""REC-05: an unconfirmed cancelled generation blocks new inference until the server is confirmed idle."""

import asyncio
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from agent_service.core.errors import AgentServiceError
from agent_service.llm import cancel_guard as G
from agent_service.llm.gateway import call_serialized


@dataclass
class SlowModel:
    guard_path: Path
    idle: bool = False
    is_fake: bool = True
    model_id: str = "fake"
    calls: list[str] = field(default_factory=list)
    probes: int = 0

    async def generate_json(self, messages, schema):
        self.calls.append(messages[0]["content"])
        if messages[0]["content"] == "slow":
            await asyncio.sleep(10)
        return "{}"

    async def confirm_idle(self):
        self.probes += 1
        return self.idle


def test_cancel_marks_and_blocks_until_confirmed(tmp_path):
    m = SlowModel(G.path_for(tmp_path))

    async def go():
        t = asyncio.create_task(call_serialized(m, [{"role": "user", "content": "slow"}], {}))
        await asyncio.sleep(0.05)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        assert G.read(m.guard_path)["reason"].startswith("generation cancelled")
        with pytest.raises(AgentServiceError) as e:                       # server not confirmed idle → blocked
            await call_serialized(m, [{"role": "user", "content": "next"}], {})
        assert e.value.code == "MODEL_UNAVAILABLE" and "make model-recover" in e.value.message
        assert m.calls == ["slow"]                                      # no new inference was sent
        m.idle = True
        assert await call_serialized(m, [{"role": "user", "content": "next"}], {}) == "{}"
        assert G.read(m.guard_path) is None and m.calls == ["slow", "next"] and m.probes == 2

    asyncio.run(go())


def test_marker_survives_restart_and_without_probe_stays_blocked(tmp_path):
    p = G.path_for(tmp_path)
    G.mark(p, "generation timed out client-side")

    @dataclass
    class NoProbe:
        guard_path: Path
        is_fake: bool = False
        model_id: str = "x"

        async def generate_json(self, messages, schema):
            raise AssertionError("must not generate")

    with pytest.raises(AgentServiceError):
        asyncio.run(call_serialized(NoProbe(p), [{"role": "user", "content": "x"}], {}))
    assert G.read(p) is not None


def test_health_reports_block(tmp_path, monkeypatch):
    from agent_service.system import health
    from agent_service.core.config import get_settings

    s = get_settings()
    monkeypatch.setattr(health, "check_readiness", lambda settings: type("R", (), {"ready": True, "issues": []})())
    monkeypatch.setattr(health, "model_status", lambda settings: type("M", (), {"ready": True, "locked": True, "issues": []})())
    monkeypatch.setattr(health, "docker_ready", lambda: (True, ""))
    monkeypatch.setattr(health, "runner_status", lambda settings: (True, ""))
    monkeypatch.setattr(G, "path_for", lambda d: tmp_path / "model-cancel.json")
    assert health.health_payload(s)["model_ready"] is True
    G.mark(tmp_path / "model-cancel.json", "generation cancelled by the worker")
    h = health.health_payload(s)
    assert h["model_ready"] is False and h["status"] == "not_ready" and any("취소 완료 미확인" in i for i in h["issues"])
