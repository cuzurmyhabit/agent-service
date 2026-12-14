"""Docker test executor for the `pytest_sample_v1` profile.

Every run is a fresh container (`fresh_execution=true`, nothing is cached):

* image by its locked ID (`.agent-service/runner-lock.json`), non-root uid 10001,
  `--network none`, read-only root, read-only workspace mount, a small `/tmp` tmpfs,
  PID / CPU / memory limits, all capabilities dropped, no-new-privileges.
* no host home, credentials or Docker socket are mounted; only the materialized snapshot.
* test collection happens inside the container (pytest runs there, not on the host).
* the actual image ID, exit code and OOM flag are read back with `docker inspect`, and the
  EnvironmentManifest is built from those observed values, not from the request.
* timeout → `docker kill` → outcome `timeout`; OOM or fork/thread exhaustion → `resource_limit`
  (distinct from a test failure); cancellation kills and removes the container before the
  CancelledError propagates.
* one container at a time (`concurrent_test_containers: 1`).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from agent_service.core.errors import AgentServiceError, Code
from agent_service.core.hashing import canonical_hash
from agent_service.core.text import NODE_ID

PROFILE = "pytest_sample_v1"
OUTPUT_LIMIT = 256 * 1024
RESULT_LINE = re.compile(rf"^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\s+({NODE_ID})(?:\s+-\s.*)?$")
RESOURCE_HINT = re.compile(r"(Resource temporarily unavailable|can't start new thread|MemoryError|Cannot allocate memory)")
_LOCK = asyncio.Lock()


@dataclass(frozen=True)
class RunnerInfo:
    image_tag: str
    image_id: str
    python_version: str
    dependency_lock_hash: str

    @staticmethod
    def load(path: Path) -> RunnerInfo:
        if not path.exists():
            raise AgentServiceError(Code.RESOURCE_LIMIT, "테스트 실행 이미지가 준비되지 않았습니다. `make runner-image`를 실행하세요.", http_status=503)
        d = json.loads(path.read_text())
        if d.get("status") != "resolved" or d.get("test_profile_id") != PROFILE:
            raise AgentServiceError(Code.RESOURCE_LIMIT, "runner-lock이 resolved 상태가 아닙니다.", http_status=503)
        return RunnerInfo(d["image_tag"], d["image_id"], d["python_version"], d["dependency_lock_hash"])


@dataclass(frozen=True)
class Limits:
    cpus: int = 2
    memory_bytes: int = 3 * 1024**3
    pids: int = 128
    timeout_seconds: int = 120
    tmpfs_mb: int = 64


@dataclass
class TestRequest:
    __test__ = False  # not a pytest class
    run_id: str
    purpose: str                    # repro | validate_base | validate_patch | experiment
    workspace: Path
    snapshot_id: str
    source_tree_hash: str
    test_ids: list[str]             # empty → whole profile (testpaths)
    timezone: str                   # UTC | Asia/Seoul
    fixed_clock_contract: str = "none"
    fixed_clock_value: str | None = None
    clock_offset_seconds: int | None = None   # runtime clock probe only (execution/clock_shim.py)


@dataclass
class ExecResult:
    exit_code: int | None
    outcome: str                    # passed | failed | timeout | resource_limit | infrastructure_error
    output: str
    truncated: bool
    results: dict[str, str]
    manifest: dict
    manifest_hash: str
    observed: dict = field(default_factory=dict)   # started_at, duration_ms, container — audit only, not compared
    executor: str = "docker"


OUTCOME_LABEL = {"passed": "통과", "failed": "실패", "timeout": "시간 초과", "resource_limit": "자원 한도", "infrastructure_error": "실행 오류"}


def outcome_text(res: ExecResult) -> str:
    """One word for people; pytest's exit 4 with our fixed command means that a requested test does not exist."""
    return "테스트를 찾지 못함" if res.exit_code == 4 else OUTCOME_LABEL.get(res.outcome, res.outcome)


def command_argv(test_ids: list[str]) -> list[str]:
    return ["python", "-m", "pytest", "-p", "no:cacheprovider", "-q", "-rA", "--color=no", "--no-header", *test_ids]


COLLECTION_ERROR = re.compile(r"(^ERROR collecting |Interrupted: \d+ errors? during collection)", re.M)


def parse_results(output: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for ln in output.splitlines():
        m = RESULT_LINE.match(ln.strip())
        if m:
            out[m.group(2)] = m.group(1)
    return out


def classify(exit_code: int | None, oom: bool, timed_out: bool, output: str) -> str:
    if timed_out:
        return "timeout"
    if oom or exit_code == 137 or RESOURCE_HINT.search(output):
        return "resource_limit"
    if exit_code == 0:
        return "passed"
    if exit_code == 1:
        return "failed"
    if exit_code == 2 and COLLECTION_ERROR.search(output):
        # the repository's code (or a patch) fails at import/collection time: a code failure, not the runner
        return "failed"
    return "infrastructure_error"     # 2 interrupted, 3 internal, 4 usage, 5 nothing collected, …


def manifest_for(req: TestRequest, image_id: str, info: RunnerInfo) -> dict:
    return {
        "snapshot_id": req.snapshot_id, "source_tree_hash": req.source_tree_hash, "runner_image_digest": image_id,
        "test_profile_id": PROFILE, "command_argv": command_argv(req.test_ids), "test_ids": list(req.test_ids),
        "fixed_clock_contract": req.fixed_clock_contract, "fixed_clock_value": req.fixed_clock_value,
        "timezone": req.timezone, "python_version": info.python_version, "dependency_lock_hash": info.dependency_lock_hash,
        "network_policy": "none",
    } | ({"clock_offset_seconds": req.clock_offset_seconds} if req.clock_offset_seconds is not None else {})


async def _docker(*args: str, timeout: float = 30) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec("docker", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, "docker command timed out"
    return proc.returncode or 0, out.decode(errors="replace")


async def docker_ready() -> bool:
    code, _ = await _docker("info", "--format", "{{.ServerVersion}}", timeout=10)
    return code == 0


async def remove_orphans() -> list[str]:
    """Kill/remove leftover test containers (worker crash). Only containers carrying our label."""
    code, out = await _docker("ps", "-aq", "--filter", "label=agent-service.role=test-runner")
    ids = [x for x in out.split() if x] if code == 0 else []
    for cid in ids:
        await _docker("rm", "-f", cid)
    return ids


class DockerExecutor:
    name = "docker"
    is_fake = False

    def __init__(self, info: RunnerInfo, limits: Limits):
        self.info, self.limits = info, limits

    async def run(self, req: TestRequest) -> ExecResult:
        async with _LOCK:
            return await self._run(req)

    async def _run(self, req: TestRequest) -> ExecResult:
        name = f"agent-{req.run_id[:8]}-{req.purpose[:12]}-{uuid.uuid4().hex[:8]}"
        argv = command_argv(req.test_ids)
        probe: list[str] = []
        shim_dir = None
        if req.clock_offset_seconds is not None:   # mounted read-only beside the workspace, never inside it
            from agent_service.execution.clock_shim import MOUNT, SHIM

            shim_dir = Path(req.workspace).parent / f"clock-{uuid.uuid4().hex[:8]}"
            shim_dir.mkdir()
            (shim_dir / "sitecustomize.py").write_text(SHIM)
            probe = ["--mount", f"type=bind,source={shim_dir},target={MOUNT},readonly", "--env", f"PYTHONPATH={MOUNT}",
                     "--env", f"AGENT_SERVICE_CLOCK_OFFSET={req.clock_offset_seconds}"]
        try:
            return await self._run_container(req, name, argv, probe)
        finally:
            if shim_dir is not None:
                import shutil

                shutil.rmtree(shim_dir, ignore_errors=True)

    async def _run_container(self, req: TestRequest, name: str, argv: list[str], probe: list[str]) -> ExecResult:
        lim = self.limits
        create = [
            "create", "--name", name, "--label", "agent-service.role=test-runner", "--label", f"agent-service.run={req.run_id}",
            "--network", "none", "--read-only", "--tmpfs", f"/tmp:rw,nosuid,nodev,noexec,size={lim.tmpfs_mb}m",
            "--user", "10001:10001", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--pids-limit", str(lim.pids), "--cpus", str(lim.cpus), "--memory", str(lim.memory_bytes), "--memory-swap", str(lim.memory_bytes),
            "--ulimit", "nofile=1024:1024", "--env", f"TZ={req.timezone}", "--env", "HOME=/tmp", "--env", "PYTHONDONTWRITEBYTECODE=1",
            "--mount", f"type=bind,source={req.workspace},target=/work,readonly", "--workdir", "/work", *probe,
            self.info.image_id, *argv,
        ]
        code, out = await _docker(*create)
        if code != 0:
            raise AgentServiceError(Code.RESOURCE_LIMIT, "테스트 컨테이너를 만들지 못했습니다: " + out.strip()[:200], retryable=True)
        started = datetime.now(UTC)
        t0 = time.monotonic()
        timed_out = False
        proc = await asyncio.create_subprocess_exec("docker", "start", "-a", name, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            try:
                raw = await asyncio.wait_for(self._read(proc), lim.timeout_seconds)
            except TimeoutError:
                timed_out = True
                await _docker("kill", name)
                raw = b""
                await proc.wait()
            inspect_code, info = await _docker("inspect", "--format", "{{json .State}}|{{.Image}}", name)
            state, image_id = ({}, "")
            if inspect_code == 0 and "|" in info:
                s, image_id = info.strip().rsplit("|", 1)
                state = json.loads(s)
        except asyncio.CancelledError:
            await asyncio.shield(_docker("rm", "-f", name))  # stop the test before reporting cancellation
            raise
        finally:
            if proc.returncode is None:
                proc.kill()
        await _docker("rm", "-f", name)
        truncated = len(raw) > OUTPUT_LIMIT
        output = raw[:OUTPUT_LIMIT].decode(errors="replace")
        exit_code = None if timed_out else state.get("ExitCode")
        outcome = classify(exit_code, bool(state.get("OOMKilled")), timed_out, output)
        if image_id != self.info.image_id:
            outcome = "infrastructure_error"
            output += f"\n[agent-service] 실행된 이미지 {image_id[:19]}가 잠금 {self.info.image_id[:19]}와 다릅니다."
        manifest = manifest_for(req, image_id or self.info.image_id, self.info)
        return ExecResult(exit_code, outcome, output, truncated, parse_results(output), manifest, canonical_hash(manifest),
                          {"started_at": started.isoformat(), "duration_ms": int((time.monotonic() - t0) * 1000), "container": name,
                           "oom_killed": bool(state.get("OOMKilled"))})

    @staticmethod
    async def _read(proc) -> bytes:
        chunks, size = [], 0
        while True:
            b = await proc.stdout.read(65536)
            if not b:
                break
            if size <= OUTPUT_LIMIT:
                chunks.append(b)
            size += len(b)
        await proc.wait()
        return b"".join(chunks)


def default_executor(settings) -> DockerExecutor:
    e = settings.execution
    info = RunnerInfo.load(settings.data_dir / "runner-lock.json")
    return DockerExecutor(info, Limits(e.container_cpus, e.container_memory_bytes, e.container_pids, e.test_timeout_seconds))
