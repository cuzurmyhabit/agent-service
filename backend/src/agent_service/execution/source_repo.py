"""Reading and writing the user's original repository. The only module that
writes to it, and only through `git apply` after every precondition was re-checked.

* Git runs with hooks, fsmonitor and global/system config disabled (no host code runs).
* No commit, stage (`--index`/`--cached`) or push. No reset or checkout on failure.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.core.hashing import file_sha256
from agent_service.domain.patches import SourceState
from agent_service.retrieval.snapshot import GIT_ENV, GIT_SAFE, _git, check_path


def _target(repo: Path, path: str) -> Path:
    if check_path(path):
        raise AgentServiceError(Code.VALIDATION_FAILED, "저장소 밖 경로입니다.", details=[ErrorDetail("path", "inside repository", path)], http_status=403)
    t = (repo / path).resolve()
    if repo.resolve() not in t.parents:
        raise AgentServiceError(Code.VALIDATION_FAILED, "저장소 밖을 가리키는 경로입니다(심벌 링크 포함).", details=[ErrorDetail("path", "inside repository", path)], http_status=403)
    return t


def file_hash(repo: Path, path: str) -> str | None:
    t = _target(repo, path)
    if not t.is_file() or (repo / path).is_symlink():
        return None
    return file_sha256(t)


def read_state(repo: Path, path: str) -> SourceState:
    head = _git(repo, "rev-parse", "HEAD").decode().strip()
    porcelain = _git(repo, "status", "--porcelain=v1", "--untracked-files=normal", "--ignore-submodules=none").decode()
    dirty = tuple(ln for ln in porcelain.splitlines() if ln.strip())
    return SourceState(head, dirty, file_hash(repo, path))


def _apply(repo: Path, diff: str, check: bool) -> subprocess.CompletedProcess:
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, **GIT_ENV}
    args = [*GIT_SAFE, "-C", str(repo), "apply", "--whitespace=nowarn"]
    if check:
        args.append("--check")
    return subprocess.run(args, input=diff.encode(), capture_output=True, env=env, timeout=30)


def apply_check(repo: Path, diff: str) -> None:
    p = _apply(repo, diff, check=True)
    if p.returncode != 0:
        raise AgentServiceError(Code.SOURCE_DIRTY, "git apply --check가 실패했습니다: " + p.stderr.decode(errors="replace").strip()[:200], http_status=409)


def apply(repo: Path, diff: str) -> None:
    p = _apply(repo, diff, check=False)
    if p.returncode != 0:
        raise AgentServiceError(Code.SOURCE_DIRTY, "git apply가 실패했습니다: " + p.stderr.decode(errors="replace").strip()[:200], http_status=409)
