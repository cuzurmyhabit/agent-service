"""Generate the three controlled sample repositories.

Each sample is a small Python/pytest Git repo under samples/<name>/ with a fixed
author/date so commit ids are reproducible, plus:
  samples/<name>.failure.log     CI failure log given to Agent Service
  samples/<name>.expected.json   expected investigation result (for eval only;
                                  never indexed, so the answer cannot leak into search)

This writes only inside samples/. It never touches a user repository.
Usage: uv run --project backend python backend/scripts/make_samples.py [--force]
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "samples"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "Agent Service Samples",
    "GIT_AUTHOR_EMAIL": "samples@agent-service.invalid",
    "GIT_COMMITTER_NAME": "Agent Service Samples",
    "GIT_COMMITTER_EMAIL": "samples@agent-service.invalid",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "HOME": "/nonexistent",
}

PYPROJECT = """[project]
name = "{name}"
version = "0.1.0"
requires-python = ">=3.12"

[tool.pytest.ini_options]
testpaths = ["tests"]
"""

TZ_V1 = '''"""Daily report helpers."""

from datetime import date, datetime, timezone


def report_date(epoch_seconds: int) -> date:
    """Report day for an event. Reports are cut at UTC midnight (docs/reporting.md)."""
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).date()


def daily_buckets(events: list[int]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for ts in events:
        key = report_date(ts).isoformat()
        counts[key] = counts.get(key, 0) + 1
    return counts
'''

TZ_V2 = '''"""Daily report helpers."""

from datetime import date, datetime


def report_date(epoch_seconds: int) -> date:
    """Report day for an event. Reports are cut at UTC midnight (docs/reporting.md)."""
    # simplified: rely on the runtime clock settings
    return datetime.fromtimestamp(epoch_seconds).date()


def daily_buckets(events: list[int]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for ts in events:
        key = report_date(ts).isoformat()
        counts[key] = counts.get(key, 0) + 1
    return counts
'''

TZ_TEST = '''from report.cutoff import daily_buckets, report_date

# Fixed clock contract: tests never read the wall clock; all instants are constants.
FIXED_INSTANT = 1772319600  # 2026-02-28T23:00:00Z


def test_daily_cutoff():
    assert report_date(FIXED_INSTANT).isoformat() == "2026-02-28"


def test_buckets_group_by_utc_day():
    events = [FIXED_INSTANT, FIXED_INSTANT + 7200]  # 23:00Z and 01:00Z next day
    assert daily_buckets(events) == {"2026-02-28": 1, "2026-03-01": 1}
'''

TZ_DOC = """# 일일 보고 기준

보고 기준일은 **UTC 자정**에 끊는다. 서버나 CI 러너의 로컬 시간대(예: Asia/Seoul)에 따라
같은 이벤트가 다른 날짜로 집계되면 안 된다.

테스트는 고정 시각 상수(`FIXED_INSTANT`)만 사용하며 현재 시각을 읽지 않는다.
"""

UNIT_V1 = '''"""Retry and timeout settings."""


def timeout_seconds(timeout_ms: int) -> float:
    """Convert a configured timeout in milliseconds to seconds."""
    return timeout_ms / 1000


def backoff_schedule(base_ms: int, attempts: int) -> list[float]:
    return [timeout_seconds(base_ms * 2**i) for i in range(attempts)]
'''

UNIT_V2 = UNIT_V1.replace("return timeout_ms / 1000", "return timeout_ms / 100  # ms -> s")

UNIT_TEST = '''from units.convert import backoff_schedule, timeout_seconds


def test_ms_to_seconds():
    assert timeout_seconds(2500) == 2.5


def test_backoff_schedule():
    assert backoff_schedule(500, 3) == [0.5, 1.0, 2.0]
'''

UNIT_DOC = """# Configuration

All timeouts in `settings.toml` are expressed in **milliseconds**. The client converts them
to seconds with `units.convert.timeout_seconds` before passing them to the HTTP library.
"""

INS_CODE = '''"""Inventory helpers."""


def restock_needed(on_hand: int, reserved: int, minimum: int) -> bool:
    return on_hand - reserved < minimum
'''

INS_TEST = '''from inventory.stock import restock_needed


def test_restock_needed():
    assert restock_needed(10, 4, 8) is True
    assert restock_needed(20, 4, 8) is False
'''

SAMPLES_DEF = {
    "tz_cutoff": {
        "package": "report",
        "commits": [
            ("Add daily report cutoff", {"report/__init__.py": "", "report/cutoff.py": TZ_V1, "tests/test_report.py": TZ_TEST,
                                          "docs/reporting.md": TZ_DOC, "README.md": "# tz_cutoff sample\n\n일일 보고 집계 샘플.\n"}),
            ("Simplify report_date", {"report/cutoff.py": TZ_V2}),
        ],
        "failure_log": """============================= test session starts ==============================
platform linux -- Python 3.13.1, pytest-8.3.4
rootdir: /work
collected 2 items

tests/test_report.py FF                                                  [100%]

=================================== FAILURES ===================================
______________________________ test_daily_cutoff _______________________________

    def test_daily_cutoff():
>       assert report_date(FIXED_INSTANT).isoformat() == "2026-02-28"
E       AssertionError: assert '2026-03-01' == '2026-02-28'

tests/test_report.py:8: AssertionError
=========================== short test summary info ============================
FAILED tests/test_report.py::test_daily_cutoff - AssertionError: assert '2026-03-01' == '2026-02-28'
FAILED tests/test_report.py::test_buckets_group_by_utc_day
============================== 2 failed in 0.03s ===============================
# runner env: TZ=Asia/Seoul
""",
        "expected": {
            "kind": "timezone_difference",
            "failing_tests": ["tests/test_report.py::test_daily_cutoff", "tests/test_report.py::test_buckets_group_by_utc_day"],
            "root_cause_path": "report/cutoff.py",
            "root_cause_symbol": "report_date",
            "explanation": "datetime.fromtimestamp without tz uses the runner's local TZ; fails under Asia/Seoul, passes under UTC.",
            "discriminating_experiment": {"variable": "TZ", "arms": ["UTC", "Asia/Seoul"], "expect": {"UTC": "pass", "Asia/Seoul": "fail"}},
            "fix_hint": "pass tz=timezone.utc",
        },
    },
    "unit_conversion": {
        "package": "units",
        "commits": [
            ("Add timeout conversion", {"units/__init__.py": "", "units/convert.py": UNIT_V1, "tests/test_units.py": UNIT_TEST,
                                        "docs/configuration.md": UNIT_DOC, "README.md": "# unit_conversion sample\n"}),
            ("Tidy conversion comment", {"units/convert.py": UNIT_V2}),
        ],
        "failure_log": """============================= test session starts ==============================
collected 2 items

tests/test_units.py FF                                                   [100%]

=================================== FAILURES ===================================
______________________________ test_ms_to_seconds ______________________________

    def test_ms_to_seconds():
>       assert timeout_seconds(2500) == 2.5
E       assert 25.0 == 2.5
E        +  where 25.0 = timeout_seconds(2500)

tests/test_units.py:5: AssertionError
=========================== short test summary info ============================
FAILED tests/test_units.py::test_ms_to_seconds - assert 25.0 == 2.5
FAILED tests/test_units.py::test_backoff_schedule - assert [5.0, 10.0, 20.0] == [0.5, 1.0, 2.0]
============================== 2 failed in 0.02s ===============================
""",
        "expected": {
            "kind": "time_unit_conversion",
            "failing_tests": ["tests/test_units.py::test_ms_to_seconds", "tests/test_units.py::test_backoff_schedule"],
            "root_cause_path": "units/convert.py",
            "root_cause_symbol": "timeout_seconds",
            "explanation": "milliseconds divided by 100 instead of 1000.",
            "discriminating_experiment": None,
            "fix_hint": "timeout_ms / 1000",
        },
    },
    "insufficient_evidence": {
        "package": "inventory",
        "commits": [
            ("Add stock helper", {"inventory/__init__.py": "", "inventory/stock.py": INS_CODE, "tests/test_stock.py": INS_TEST,
                                  "README.md": "# insufficient_evidence sample\n"}),
        ],
        "failure_log": """Run tests
Error: Process completed with exit code 1.
""",
        "expected": {
            "kind": "insufficient_evidence",
            "failing_tests": [],
            "root_cause_path": None,
            "root_cause_symbol": None,
            "explanation": "The log names no failing test and the tests pass locally; the agent must ask for more information or end inconclusive.",
            "discriminating_experiment": None,
            "fix_hint": None,
            "expected_outcome": "request_input_or_inconclusive",
        },
    },
}


def git(repo: Path, *args: str, date: str | None = None) -> str:
    env = {**os.environ, **GIT_ENV}
    if date:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = date
    out = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo, env=env, check=True, capture_output=True, text=True)
    return out.stdout.strip()


def build(name: str, spec: dict, force: bool) -> dict:
    repo = SAMPLES / name
    if repo.exists():
        if not force:
            return {"name": name, "skipped": True, "head": git(repo, "rev-parse", "HEAD")}
        shutil.rmtree(repo)
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    (repo / "pyproject.toml").write_text(PYPROJECT.format(name=name.replace("_", "-")))
    (repo / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")
    commits = []
    for i, (msg, files) in enumerate(spec["commits"]):
        for rel, body in files.items():
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", msg, date=f"2026-03-0{i + 1}T09:00:00+00:00")
        commits.append(git(repo, "rev-parse", "HEAD"))
    (SAMPLES / f"{name}.failure.log").write_text(spec["failure_log"], encoding="utf-8")
    expected = {**spec["expected"], "failing_commit": commits[-1], "previous_commit": commits[-2] if len(commits) > 1 else None}
    (SAMPLES / f"{name}.expected.json").write_text(json.dumps(expected, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"name": name, "commits": commits}


def main(argv: list[str]) -> int:
    SAMPLES.mkdir(exist_ok=True)
    for name, spec in SAMPLES_DEF.items():
        print(json.dumps(build(name, spec, "--force" in argv), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
