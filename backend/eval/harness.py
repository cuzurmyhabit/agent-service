"""Evaluation corpus helpers (synthetic, see eval/cases.json). No DB, no model.

* materialize(case, dest): copy the corpus repo, `git init` + commit the clean base, inject the
  case's one-line bug and commit it — inside `dest` only (a scratch/tmp folder, never samples/).
* failure_log(path): run the repo's own pytest on the host interpreter to produce the real
  failure log of the injected bug (synthetic code written for this evaluation).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

EVAL = Path(__file__).resolve().parent
CORPUS = EVAL / "corpus"
GIT = ["git", "-c", "user.email=eval@example.invalid", "-c", "user.name=eval", "-c", "commit.gpgsign=false"]


def cases() -> list[dict]:
    return json.loads((EVAL / "cases.json").read_text(encoding="utf-8"))["cases"]


def queries() -> list[dict]:
    return json.loads((EVAL / "corpus_queries.json").read_text(encoding="utf-8"))["queries"]


def inject(case: dict, root: Path) -> None:
    if not case.get("path"):
        return
    f = root / case["path"]
    text = f.read_text(encoding="utf-8")
    if text.count(case["old"]) != 1:
        raise ValueError(f"{case['id']}: bug anchor must match exactly once (found {text.count(case['old'])})")
    f.write_text(text.replace(case["old"], case["new"], 1), encoding="utf-8")


def copy_repo(repo: str, dest: Path) -> Path:
    shutil.copytree(CORPUS / repo, dest, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    return dest


def materialize(case: dict, dest: Path) -> Path:
    copy_repo(case["repo"], dest)
    subprocess.run([*GIT, "init", "-q", str(dest)], check=True)
    subprocess.run([*GIT, "-C", str(dest), "add", "-A"], check=True)
    subprocess.run([*GIT, "-C", str(dest), "commit", "-q", "-m", "base"], check=True)
    if case.get("path"):
        inject(case, dest)
        subprocess.run([*GIT, "-C", str(dest), "commit", "-q", "-am", f"eval case {case['id']}"], check=True)
    return dest


def run_pytest(root: Path) -> str:
    root = root.resolve()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST", "DATABASE", "MIGRATION"))}
    env |= {"PYTHONDONTWRITEBYTECODE": "1", "TZ": "UTC"}
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rf", "-p", "no:cacheprovider", "--no-header", "--rootdir", str(root)],
                       cwd=root, env=env, capture_output=True, text=True, timeout=120)
    return p.stdout


def failed_ids(log: str) -> list[str]:
    return sorted({m.group(1) for m in re.finditer(r"^FAILED (\S+?)(?: - |$)", log, re.M)})


def failure_log(case: dict, root: Path) -> str:
    return case["log"] if case.get("log") else run_pytest(root)
