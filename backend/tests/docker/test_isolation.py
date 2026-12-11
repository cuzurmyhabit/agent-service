"""Real Docker runner checks (`make test-docker`): SEC-03, SEC-04, REC-04 for containers, and the
tz_cutoff sample reproduced / fixed in isolation. Repository code only ever runs in containers."""

import asyncio
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from agent_service.core.config import PROJECT_ROOT, get_settings
from agent_service.execution.docker_runner import DockerExecutor, Limits, RunnerInfo, TestRequest

WORK = PROJECT_ROOT / ".agent-service" / "work"


@pytest.fixture(scope="module")
def info():
    lock = get_settings().data_dir / "runner-lock.json"
    if not lock.exists():
        pytest.skip("make runner-image")
    return RunnerInfo.load(lock)


def ws(files: dict[str, str]) -> Path:
    d = WORK / f"t-{uuid.uuid4().hex[:8]}"
    for name, text in files.items():
        (d / name).parent.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(text)
    return d


def req(path: Path, tz="UTC", ids=()) -> TestRequest:
    return TestRequest("docker-test", "repro", path.resolve(), str(uuid.uuid4()), "0" * 64, list(ids), tz)


def run(info, files, limits=Limits(), **kw):
    d = ws(files)
    try:
        return asyncio.run(DockerExecutor(info, limits).run(req(d, **kw)))
    finally:
        shutil.rmtree(d, ignore_errors=True)


PROBE = '''
import os, socket, pathlib

def test_not_root():
    assert os.getuid() == 10001

def test_no_docker_socket_or_host_home():
    assert not os.path.exists("/var/run/docker.sock") and not os.path.exists("/run/docker.sock")
    assert not os.path.exists("/Users") and not os.path.exists("/root/.ssh")

def test_no_network():
    s = socket.socket(); s.settimeout(2)
    try:
        s.connect(("1.1.1.1", 53))
        raise AssertionError("network reachable")
    except OSError:
        pass

def test_read_only_root_and_workspace():
    for p in ("/etc/x", "/work/x", "/usr/x"):
        try:
            open(p, "w").write("x")
            raise AssertionError(p + " writable")
        except OSError:
            pass
    open("/tmp/ok", "w").write("tmp is writable")

def test_no_host_secrets_in_env():
    assert not [k for k in os.environ if any(s in k for s in ("TOKEN", "SECRET", "PASSWORD", "DATABASE_URL", "AWS"))]
'''


def test_sec03_container_has_no_host_resources(info):
    r = run(info, {"tests/test_probe.py": PROBE})
    assert r.outcome == "passed", r.output
    assert len(r.results) == 5 and set(r.results.values()) == {"PASSED"}
    assert r.manifest["runner_image_digest"] == info.image_id and r.manifest["network_policy"] == "none"


def test_sec04_timeout_is_not_a_test_failure(info):
    r = run(info, {"tests/test_slow.py": "import time\ndef test_slow():\n    time.sleep(30)\n"}, Limits(timeout_seconds=3))
    assert r.outcome == "timeout" and r.exit_code is None


def test_sec04_memory_limit(info):
    code = "def test_mem():\n    blocks = [bytearray(32 * 1024 * 1024) for _ in range(16)]\n    assert blocks\n"
    r = run(info, {"tests/test_mem.py": code}, Limits(memory_bytes=128 * 1024 * 1024))
    assert r.outcome == "resource_limit", (r.exit_code, r.output[-400:])


def test_sec04_pid_limit(info):
    code = ("import threading, time\n"
            "def test_threads():\n"
            "    ts = [threading.Thread(target=time.sleep, args=(5,)) for _ in range(200)]\n"
            "    [t.start() for t in ts]\n")
    r = run(info, {"tests/test_pids.py": code}, Limits(pids=32))
    assert r.outcome == "resource_limit", (r.exit_code, r.output[-400:])


def test_cancel_removes_container(info):
    d = ws({"tests/test_slow.py": "import time\ndef test_slow():\n    time.sleep(60)\n"})

    async def go():
        t = asyncio.create_task(DockerExecutor(info, Limits()).run(TestRequest("cancel-test-run", "repro", d.resolve(), "s", "0" * 64, [], "UTC")))
        for _ in range(100):
            if "cancel-t" in subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True).stdout:
                break
            await asyncio.sleep(0.1)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t

    try:
        asyncio.run(go())
    finally:
        shutil.rmtree(d, ignore_errors=True)
    left = subprocess.run(["docker", "ps", "-a", "--filter", "label=agent-service.run=cancel-test-run", "-q"], capture_output=True, text=True).stdout
    assert left.strip() == ""


def test_tz_sample_reproduces_and_fix_passes(info):
    src = PROJECT_ROOT / "samples" / "tz_cutoff"
    if not src.exists():
        pytest.skip("make samples")
    names = subprocess.run(["git", "-C", str(src), "ls-files"], capture_output=True, text=True, check=True).stdout.split()
    files = {n: (src / n).read_text() for n in names}
    assert run(info, files, tz="Asia/Seoul").outcome == "failed"
    assert run(info, files, tz="UTC").outcome == "passed"
    fixed = dict(files)
    fixed["report/cutoff.py"] = files["report/cutoff.py"].replace("import date, datetime", "import date, datetime, timezone").replace(
        "fromtimestamp(epoch_seconds)", "fromtimestamp(epoch_seconds, tz=timezone.utc)")
    r = run(info, fixed, tz="Asia/Seoul")
    assert r.outcome == "passed" and set(r.results.values()) == {"PASSED"}


CLOCKY = {"tests/test_clock.py": '''
from datetime import date, datetime, timezone
import time


def test_year_now():
    assert datetime.now().year >= 2020


def test_today():
    assert date.today().year >= 2020 and time.localtime().tm_year >= 2020


def test_fixed():
    assert datetime.fromtimestamp(1772319600, tz=timezone.utc).date().isoformat() == "2026-02-28"
'''}


def run_req(info, files, **kw):
    d = ws(files)
    try:
        r = TestRequest("docker-test", "clock_probe", d.resolve(), str(uuid.uuid4()), "0" * 64, [], "UTC", **kw)
        return asyncio.run(DockerExecutor(info, Limits()).run(r))
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_clock_shim_shifts_wall_clock_in_the_real_container(info):
    """Runtime clock probe: offset 0 keeps results; -20 years makes clock-reading tests fail; a test that
    does not read the clock is unaffected. The shim is mounted read-only outside /work."""
    from agent_service.domain.comparison import judge_clock_probe
    from agent_service.execution.clock_shim import OFFSETS

    plain = run(info, CLOCKY)
    assert plain.outcome == "passed", plain.output[-600:]
    probe = {off: run_req(info, CLOCKY, clock_offset_seconds=off) for off in OFFSETS}
    assert probe[0].outcome == "passed" and probe[0].manifest["clock_offset_seconds"] == 0
    back = probe[-631_152_000]
    assert back.results["tests/test_clock.py::test_year_now"] == "FAILED" and back.results["tests/test_clock.py::test_today"] == "FAILED"
    assert back.results["tests/test_clock.py::test_fixed"] == "PASSED"
    verdict = judge_clock_probe(plain.outcome, {off: (r.outcome, r.results) for off, r in probe.items()})
    assert verdict["status"] == "clock_dependent" and "tests/test_clock.py::test_fixed" not in verdict["changed_tests"]
    assert not list(WORK.glob("clock-*"))   # the shim folder is removed after the run


def test_clock_shim_leaves_the_fixed_clock_sample_unchanged(info):
    src = PROJECT_ROOT / "samples" / "tz_cutoff"
    names = subprocess.run(["git", "-C", str(src), "ls-files"], capture_output=True, text=True, check=True).stdout.split()
    files = {n: (src / n).read_text() for n in names}
    from agent_service.domain.comparison import judge_clock_probe
    from agent_service.execution.clock_shim import OFFSETS

    plain = run(info, files, tz="Asia/Seoul")
    probe = {off: run_req(info, files, clock_offset_seconds=off) for off in OFFSETS}
    # the probe runs under UTC here (run_req), so compare the probe runs with each other only
    assert judge_clock_probe(None, {off: (r.outcome, r.results) for off, r in probe.items()})["status"] == "no_clock_effect"
    assert plain.outcome == "failed"
