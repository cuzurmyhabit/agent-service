import pytest

from agent_service.core.config import load_settings


@pytest.fixture
def settings():
    return load_settings()
