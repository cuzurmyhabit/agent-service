import os

import pytest

from agent_service.core.config import load_dotenv


def pytest_collection_modifyitems(config, items):
    for item in items:
        if "/tests/db/" in str(item.fspath):
            item.add_marker(pytest.mark.db)


@pytest.fixture(scope="session", autouse=True)
def _require_test_db():
    load_dotenv()
    if os.environ.get("AGENT_SERVICE_TEST_DB") != "1" or not os.environ.get("DATABASE_URL", "").endswith("/agent_service_test"):
        pytest.skip("make test-db로 실행하세요 (별도 agent_service_test DB 필요)")


class _Secrets(dict):
    """Keeps DSNs (with passwords) out of pytest failure output."""

    def __repr__(self) -> str:
        return "<dsns hidden>"


@pytest.fixture
def dsns():
    return _Secrets({k: os.environ[k] for k in ("DATABASE_URL", "CHECKPOINT_DATABASE_URL", "MIGRATION_DATABASE_URL")})
