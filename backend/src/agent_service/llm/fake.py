"""FakeModel for development and tests.

Always reports itself as fake (`is_fake=True`, model_id "fake-model") so its output
is never presented as local 8B inference (CLAUDE.md 구현 원칙).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any


@dataclass
class FakeModel:
    """Returns scripted raw outputs in order; each item may be a dict or a raw string."""

    script: list[Any] = field(default_factory=list)
    is_fake: bool = True
    model_id: str = "fake-model"
    calls: list[list[dict[str, str]]] = field(default_factory=list)

    @classmethod
    def from_outputs(cls, outputs: Iterable[Any]) -> "FakeModel":
        return cls(script=list(outputs))

    async def generate_json(self, messages: list[dict[str, str]], schema: dict[str, Any]) -> str:
        self.calls.append(messages)
        if not self.script:
            raise RuntimeError("FakeModel script exhausted")
        out = self.script.pop(0)
        return out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
