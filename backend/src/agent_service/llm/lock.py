"""model-lock.json handling.

An unresolved lock never allows inference. The digest is the full sha256 reported by
the dedicated Ollama server's /api/tags, never a short public ID.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_service.core.errors import AgentServiceError, Code, ErrorDetail

FULL_DIGEST = re.compile(r"^(sha256:)?[0-9a-f]{64}$")


def normalize_digest(d: str) -> str:
    return d.removeprefix("sha256:")


@dataclass(frozen=True)
class ModelLock:
    raw: dict[str, Any]

    @property
    def status(self) -> str:
        return self.raw.get("status", "unresolved")

    @property
    def runtime(self) -> str:
        return "kapitsa" if "kapitsa" in self.raw else "ollama"

    @property
    def section(self) -> dict[str, Any]:
        return self.raw[self.runtime]

    @property
    def alias(self) -> str:
        return self.section["local_alias"]

    @property
    def source_tag(self) -> str:
        return self.section["source_tag"]

    @property
    def digest(self) -> str | None:
        """Ollama: the alias manifest digest. Kapitsa: sha256 over the model folder's files (name + sha256)."""
        return self.section.get("manifest_digest") or self.section.get("weights_fingerprint")

    @property
    def resolved(self) -> bool:
        d = self.digest
        return self.status == "resolved" and isinstance(d, str) and bool(FULL_DIGEST.match(d))


def load_lock(path: Path) -> ModelLock | None:
    if not path.exists():
        return None
    return ModelLock(json.loads(path.read_text(encoding="utf-8")))


def require_resolved(lock: ModelLock | None) -> ModelLock:
    if lock is None or not lock.resolved:
        raise AgentServiceError(
            Code.MODEL_NOT_LOCKED,
            "모델 잠금이 확정되지 않았습니다. make setup-models로 설치·검증한 뒤 사용하세요.",
            retryable=False,
            details=[ErrorDetail("model-lock.status", "resolved", None if lock is None else lock.status)],
            http_status=503,
        )
    return lock


def verify_tag_digest(lock: ModelLock, tags: list[dict[str, Any]], allow_candidate: bool = False) -> str:
    """Compare the alias digest reported by /api/tags against the lock (ENV-02)."""
    if not (allow_candidate and lock is not None and lock.digest):
        lock = require_resolved(lock)
    entry = next((t for t in tags if t.get("name") == lock.alias or t.get("model") == lock.alias), None)
    if entry is None:
        raise AgentServiceError(
            Code.MODEL_MISSING,
            f"전용 모델 서버에 {lock.alias} 별칭이 없습니다.",
            details=[ErrorDetail("model", lock.alias, None)],
            http_status=503,
        )
    actual = normalize_digest(str(entry.get("digest", "")))
    expected = normalize_digest(lock.digest or "")
    if actual != expected:
        raise AgentServiceError(
            Code.MODEL_DIGEST_MISMATCH,
            "설치된 모델 digest가 잠금과 다릅니다. 모델 호출을 거절합니다.",
            details=[ErrorDetail("digest", expected, actual)],
            http_status=503,
        )
    return actual
