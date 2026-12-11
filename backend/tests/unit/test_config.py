import pytest

from agent_service.core.config import ConfigError, load_settings


def test_example_config_loads(settings):
    assert settings.model.base_url == "http://127.0.0.1:11435"
    assert settings.model.context_tokens == 4096
    assert settings.model.reasoning is False
    assert settings.database.port == 5433


@pytest.mark.parametrize(
    "key,value",
    [
        ("model.base_url", "http://0.0.0.0:11435"),
        ("model.base_url", "http://192.168.0.10:11435"),
        ("model.base_url", "http://example.com:11435"),
        ("app.host", "0.0.0.0"),
        ("database.host", "10.0.0.5"),
        ("app.allowed_origins", ["http://evil.example"]),
        ("app.remote_llm_enabled", True),
        ("model.context_tokens", 8192),
        ("model.max_parallel_requests", 2),
    ],
)
def test_non_local_or_out_of_contract_settings_rejected(key, value):  # ENV-04
    with pytest.raises(ConfigError):
        load_settings(overrides={key: value})


def test_budget_must_fit_context():
    with pytest.raises(ConfigError):
        load_settings(overrides={"model.input_target_tokens": 3500})


def test_remote_dsn_rejected(settings, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db.example.com:5432/x")
    with pytest.raises(ConfigError):
        settings.env_dsn("app")
