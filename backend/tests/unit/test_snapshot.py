import os
import subprocess

import pytest

from agent_service.core.errors import AgentServiceError
from agent_service.retrieval.snapshot import Limits, check_path, extract, read_blob, resolve_commit, validate_repository_path

LIM = Limits(max_files=1000, max_file_bytes=1024, max_total_bytes=20 * 1024 * 1024)
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
       "GIT_CONFIG_GLOBAL": "/dev/null"}


def git(repo, *a, inp=None):
    return subprocess.run(["git", *a], cwd=repo, env=ENV, check=True, capture_output=True, input=inp).stdout.decode().strip()


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "pkg").mkdir()
    (r / "pkg" / "mod.py").write_text("def f():\n    return 1\n")
    (r / "tests").mkdir()
    (r / "tests" / "test_mod.py").write_text("from pkg.mod import f\n\ndef test_f():\n    assert f() == 1\n")
    (r / "README.md").write_text("# 샘플\n")
    (r / ".env").write_text("SECRET=1\n")
    (r / "blob.bin").write_bytes(b"\x00\x01\x02")
    (r / "big.py").write_text("x = 1\n" * 400)
    os.symlink("/etc/passwd", r / "pkg" / "passwd.py")
    (r / "pkg" / "__pycache__").mkdir()
    (r / "pkg" / "__pycache__" / "mod.cpython-313.pyc").write_bytes(b"\x00")
    git(r, "add", "-A", "-f")
    git(r, "commit", "-q", "-m", "init")
    return r


def test_extract_reads_git_objects_and_records_exclusions(repo, tmp_path):
    commit = resolve_commit(repo, "main")
    (repo / "pkg" / "mod.py").write_text("def f():\n    return 'dirty working tree'\n")  # must not leak into snapshot
    ex = extract(repo, commit, LIM, tmp_path / "blobs")
    paths = {f.path: f for f in ex.files}
    assert set(paths) == {"pkg/mod.py", "tests/test_mod.py", "README.md"}
    assert paths["tests/test_mod.py"].kind == "test" and paths["README.md"].kind == "document"
    assert read_blob(tmp_path / "blobs", paths["pkg/mod.py"].content_hash) == b"def f():\n    return 1\n"
    reasons = {e["path"]: e["reason"] for e in ex.excluded}
    assert reasons == {".env": "secret_file", "blob.bin": "unsupported_type", "big.py": "file_too_large",
                       "pkg/passwd.py": "symlink", "pkg/__pycache__/mod.cpython-313.pyc": "generated"}


def test_source_tree_hash_is_stable_and_content_sensitive(repo, tmp_path):
    c1 = resolve_commit(repo, "HEAD")
    h1 = extract(repo, c1, LIM, tmp_path / "b").source_tree_hash
    assert h1 == extract(repo, c1, LIM, tmp_path / "b").source_tree_hash
    (repo / "pkg" / "mod.py").write_text("def f():\n    return 2\n")
    git(repo, "commit", "-qam", "change")
    assert extract(repo, resolve_commit(repo, "HEAD"), LIM, tmp_path / "b").source_tree_hash != h1


def test_case_collision_rejected(repo, tmp_path):
    oid = git(repo, "hash-object", "-w", "--stdin", inp=b"x = 1\n")
    git(repo, "update-index", "--add", "--cacheinfo", f"100644,{oid},pkg/Mod.py")
    git(repo, "commit", "-qm", "collide")
    with pytest.raises(AgentServiceError):
        extract(repo, resolve_commit(repo, "HEAD"), LIM, tmp_path / "b")


@pytest.mark.parametrize("p", ["../etc/passwd", "/etc/passwd", "a/../../b", "a//b", "a/./b", "a\\b", "a\x07b", ""])
def test_unsafe_paths(p):  # SEC-01
    assert check_path(p) is not None


@pytest.mark.parametrize("rev", ["--upload-pack=x", "a..b", "-n", "x y", "$(id)"])
def test_unsafe_revisions_rejected(repo, rev):
    with pytest.raises(AgentServiceError):
        resolve_commit(repo, rev)


def test_repository_path_rules(repo, tmp_path):
    assert validate_repository_path(str(repo), []) == repo.resolve()
    with pytest.raises(AgentServiceError):
        validate_repository_path("relative/path", [])
    with pytest.raises(AgentServiceError):
        validate_repository_path(str(repo / "pkg"), [])  # not the top level
    with pytest.raises(AgentServiceError):
        validate_repository_path(str(repo), [repo])  # inside state dir


def test_hooks_never_run(repo, tmp_path):
    hook = repo / ".git" / "hooks" / "post-checkout"
    marker = tmp_path / "hook-ran"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    extract(repo, resolve_commit(repo, "HEAD"), LIM, tmp_path / "b")
    assert not marker.exists()
