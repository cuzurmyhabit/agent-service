"""Read-only probe of the project's dedicated Ollama server.

trust_env=False (no HTTP proxy), follow_redirects=False and a loopback-only base URL. Nothing here pulls or deletes models.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from agent_service.core.config import ConfigError, is_loopback_host


def safe_client(base_url: str, timeout: float = 5.0) -> httpx.Client:
    host = urlparse(base_url).hostname or ""
    if not is_loopback_host(host):
        raise ConfigError(f"모델 서버는 loopback이어야 합니다: {host}")
    return httpx.Client(base_url=base_url, timeout=timeout, trust_env=False, follow_redirects=False)


def safe_async_client(base_url: str, timeout: float) -> httpx.AsyncClient:
    host = urlparse(base_url).hostname or ""
    if not is_loopback_host(host):
        raise ConfigError(f"모델 서버는 loopback이어야 합니다: {host}")
    return httpx.AsyncClient(base_url=base_url, timeout=timeout, trust_env=False, follow_redirects=False)


@dataclass
class ProbeResult:
    reachable: bool
    version: str | None = None
    tags: list[dict[str, Any]] | None = None
    loaded: list[dict[str, Any]] | None = None
    error: str | None = None


def probe(base_url: str, timeout: float = 3.0) -> ProbeResult:
    try:
        with safe_client(base_url, timeout) as c:
            v = c.get("/api/version")
            v.raise_for_status()
            tags = c.get("/api/tags").json().get("models", [])
            ps = c.get("/api/ps").json().get("models", [])
            return ProbeResult(True, v.json().get("version"), tags, ps)
    except (httpx.HTTPError, ValueError) as exc:
        return ProbeResult(False, error=type(exc).__name__ + ": " + str(exc)[:200])
