import pytest
from fastapi.testclient import TestClient

from agent_service.system import health
from agent_service.api import app as app_module
from agent_service.core.contracts import validate
from agent_service.system.health import ModelStatus
from agent_service.storage.db import DbReadiness


@pytest.fixture
def client(settings, monkeypatch):
    monkeypatch.setattr(health, "check_readiness", lambda s: DbReadiness(False, ["DB 연결 실패: test"]))
    monkeypatch.setattr(health, "model_status", lambda s: ModelStatus(False, False, False, issues=["모델 잠금 미확정"]))
    monkeypatch.setattr(health, "docker_ready", lambda: (True, "29.0"))
    return TestClient(app_module.create_app(settings), base_url="http://127.0.0.1:8765")


def test_health_matches_contract(client):
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    body = r.json()
    assert validate("Health", body) == []
    assert body["status"] == "not_ready" and body["database_ready"] is False and body["model_ready"] is False


def test_foreign_host_rejected(client):  # DNS rebinding guard
    r = client.get("/api/v1/health", headers={"host": "evil.example:8765"})
    assert r.status_code == 403 and validate("ErrorEnvelope", r.json()) == []


def test_foreign_origin_rejected(client):
    r = client.get("/api/v1/health", headers={"origin": "http://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "ORIGIN_NOT_ALLOWED"


def test_dev_origin_allowed(client):
    r = client.get("/api/v1/health", headers={"origin": "http://127.0.0.1:5173"})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"


def test_mutation_requires_json(client):
    r = client.post("/api/v1/runs", content="a=b", headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 415 and validate("ErrorEnvelope", r.json()) == []


def test_unknown_api_path_is_error_envelope(client):
    r = client.get("/api/v1/nope")
    assert r.status_code == 404 and validate("ErrorEnvelope", r.json()) == []


def test_security_headers(client):
    r = client.get("/api/v1/health")
    assert "default-src 'self'" in r.headers["content-security-policy"]


def test_unexpected_error_is_an_envelope(client, monkeypatch):
    from agent_service.api import app as m

    def boom(_):
        raise RuntimeError("x")

    monkeypatch.setattr(m, "health_payload", boom)
    quiet = TestClient(client.app, base_url="http://127.0.0.1:8765", raise_server_exceptions=False)
    r = quiet.get("/api/v1/health")
    assert r.status_code == 500 and validate("ErrorEnvelope", r.json()) == [] and r.json()["code"] == "INTERNAL"


def test_health_reports_stopped_worker_and_active_job(client, monkeypatch):
    from agent_service.storage.db import Activity

    job = "7e1f0000-0000-4000-8000-000000000001"
    monkeypatch.setattr(health, "check_readiness", lambda s: DbReadiness(True))
    monkeypatch.setattr(health, "model_status", lambda s: ModelStatus(True, True, True))
    monkeypatch.setattr(health, "runner_status", lambda s: (True, ""))
    monkeypatch.setattr(health, "read_activity", lambda s: Activity(True, job))
    ok = client.get("/api/v1/health").json()
    assert ok["active_job_id"] == job and not any("워커" in i for i in ok["issues"]) and validate("Health", ok) == []
    monkeypatch.setattr(health, "read_activity", lambda s: Activity(False, None))
    down = client.get("/api/v1/health").json()
    assert down["status"] == "not_ready" and any("워커" in i for i in down["issues"])


def test_page_is_revalidated_after_an_update(client):
    if not app_module.FRONTEND_DIST.exists():
        pytest.skip("frontend build 없음")
    for path in ("/", "/index.html", "/?run=x"):
        assert client.get(path).headers["cache-control"] == "no-cache"
