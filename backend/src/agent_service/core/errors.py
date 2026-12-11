"""Error codes and the ErrorEnvelope contract."""

from __future__ import annotations

from dataclasses import dataclass, field


class Code:
    MODEL_MISSING = "MODEL_MISSING"
    MODEL_NOT_LOCKED = "MODEL_NOT_LOCKED"
    MODEL_DIGEST_MISMATCH = "MODEL_DIGEST_MISMATCH"
    MODEL_PROTOCOL_INVALID = "MODEL_PROTOCOL_INVALID"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    MODEL_TIMEOUT = "MODEL_TIMEOUT"
    CONTEXT_BUDGET_EXCEEDED = "CONTEXT_BUDGET_EXCEEDED"
    RESOURCE_LIMIT = "RESOURCE_LIMIT"
    TEST_TIMEOUT = "TEST_TIMEOUT"
    COMPARISON_INCOMPARABLE = "COMPARISON_INCOMPARABLE"
    COMPARISON_UNKNOWN = "COMPARISON_UNKNOWN"
    APPROVAL_STALE = "APPROVAL_STALE"
    SOURCE_DIRTY = "SOURCE_DIRTY"
    PATCH_ANCHOR_AMBIGUOUS = "PATCH_ANCHOR_AMBIGUOUS"
    REVISION_MISMATCH = "REVISION_MISMATCH"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    DATABASE_NOT_READY = "DATABASE_NOT_READY"
    HOST_NOT_ALLOWED = "HOST_NOT_ALLOWED"
    ORIGIN_NOT_ALLOWED = "ORIGIN_NOT_ALLOWED"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    NOT_FOUND = "NOT_FOUND"
    INTERNAL = "INTERNAL"


@dataclass
class ErrorDetail:
    field: str
    expected: str | None = None
    actual: str | None = None

    def as_dict(self) -> dict:
        return {"field": self.field, "expected": self.expected, "actual": self.actual}


@dataclass
class AgentServiceError(Exception):
    code: str
    message: str
    retryable: bool = False
    details: list[ErrorDetail] = field(default_factory=list)
    http_status: int = 400

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.code}: {self.message}"
