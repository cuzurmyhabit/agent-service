"""FakeExecutor for development and tests: never runs repository code.

Results come from a caller-supplied rule over the workspace text. Every execution is
recorded with `executor='fake'` and a fixed fake image digest, and the UI/report label it,
so a fake run is never presented as an isolated Docker test.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from agent_service.core.hashing import canonical_hash, sha256_hex
from agent_service.execution.docker_runner import (
    ExecResult,
    RunnerInfo,
    TestRequest,
    manifest_for,
)

FAKE_IMAGE = "sha256:" + sha256_hex(b"agent-service fake executor")
Rule = Callable[..., dict[str, str]]   # (files, timezone[, clock_offset_seconds]) -> {test_id: PASSED|FAILED|...}


@dataclass
class FakeExecutor:
    rule: Rule
    name: str = "fake"
    is_fake: bool = True
    calls: list[TestRequest] = field(default_factory=list)

    async def run(self, req: TestRequest) -> ExecResult:
        self.calls.append(req)
        files = {str(p.relative_to(req.workspace)): p.read_text() for p in Path(req.workspace).rglob("*.py")}
        import inspect

        takes_clock = len(inspect.signature(self.rule).parameters) >= 3
        allr = self.rule(files, req.timezone, req.clock_offset_seconds) if takes_clock else self.rule(files, req.timezone)
        results = {t: v for t, v in allr.items() if not req.test_ids or t in req.test_ids}
        outcome = "passed" if results and all(v == "PASSED" for v in results.values()) else "failed"
        output = "[가짜 실행기] 저장소 코드를 실행하지 않았습니다.\n" + "\n".join(f"{v} {t}" for t, v in sorted(results.items()))
        info = RunnerInfo("fake", FAKE_IMAGE, "fake", "0" * 64)
        manifest = manifest_for(req, FAKE_IMAGE, info)
        return ExecResult(0 if outcome == "passed" else 1, outcome, output, False, results, manifest, canonical_hash(manifest),
                          {"fake": True}, executor="fake")
