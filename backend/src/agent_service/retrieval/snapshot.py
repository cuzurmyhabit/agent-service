"""Immutable snapshot extraction from Git objects.

* Reads committed objects with `git ls-tree` / `git cat-file --batch`, never the working tree.
* Git runs with hooks, fsmonitor and global/system config disabled (no host code execution).
* Rejects absolute paths, `..`, control characters and case-folding collisions; symlinks
  and submodules are excluded (a symlink may point outside the snapshot).
* Excludes secrets, binaries, generated files and oversize files, and *records* every
  exclusion with its reason instead of dropping it silently.
* File bodies go into a content-addressed store (.agent-service/blobs/aa/<sha256>), read-only.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.core.hashing import canonical_hash, sha256_hex

REVISION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@{}^~-]{0,99}$")
SECRET_NAMES = re.compile(r"(^|/)(\.env(\..*)?|id_rsa|id_ed25519|.*\.pem|.*\.key|.*\.p12|.*\.pfx|credentials(\..*)?|\.netrc|\.pypirc|secrets?\.(json|ya?ml|toml))$", re.I)
GENERATED_PARTS = {"__pycache__", "node_modules", "dist", "build", ".venv", "venv", ".tox", ".mypy_cache", ".pytest_cache", ".git"}
GENERATED_SUFFIX = (".pyc", ".pyo", ".so", ".dylib", ".min.js", ".map", ".lock", ".egg-info")
DOC_SUFFIX = (".md", ".rst", ".txt")
CONFIG_SUFFIX = (".toml", ".yaml", ".yml", ".ini", ".cfg", ".json")
GIT_SAFE = [
    "git",
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.fsmonitor=false",
    "-c", "protocol.allow=never",
    "-c", "core.quotePath=false",
]
GIT_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}


@dataclass(frozen=True)
class Limits:
    max_files: int
    max_file_bytes: int
    max_total_bytes: int


@dataclass
class ExtractedFile:
    path: str
    mode: str
    content_hash: str
    size: int
    line_count: int
    kind: str


@dataclass
class Extraction:
    commit: str
    files: list[ExtractedFile] = field(default_factory=list)
    excluded: list[dict] = field(default_factory=list)

    @property
    def source_tree_hash(self) -> str:
        return canonical_hash([[f.path, f.mode, f.content_hash] for f in sorted(self.files, key=lambda f: f.path)])

    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.files)


def _git(repo: Path, *args: str, input_bytes: bytes | None = None) -> bytes:
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, **GIT_ENV}
    if not repo.is_dir():
        raise AgentServiceError(Code.NOT_FOUND, "저장소 폴더가 없습니다. 옮겼거나 지웠는지 확인하세요.", details=[ErrorDetail("source_path", "existing directory", str(repo))], http_status=404)
    try:
        proc = subprocess.run([*GIT_SAFE, "-C", str(repo), *args], input=input_bytes, capture_output=True, env=env, timeout=60)
    except subprocess.TimeoutExpired as exc:
        raise AgentServiceError(Code.RESOURCE_LIMIT, "Git 조회가 60초 안에 끝나지 않았습니다.", retryable=True, http_status=504) from exc
    if proc.returncode != 0:
        raise AgentServiceError(Code.VALIDATION_FAILED, "Git 조회 실패: " + proc.stderr.decode(errors="replace").strip()[:200], http_status=400)
    return proc.stdout


def validate_repository_path(raw: str, forbidden_roots: list[Path]) -> Path:
    if "\0" in raw:
        raise AgentServiceError(Code.VALIDATION_FAILED, "저장소 경로에 쓸 수 없는 문자가 있습니다.")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        raise AgentServiceError(Code.VALIDATION_FAILED, "저장소 경로는 절대 경로여야 합니다.", details=[ErrorDetail("source_path", "absolute path", raw)])
    real = p.resolve()
    if not real.is_dir():
        raise AgentServiceError(Code.NOT_FOUND, "저장소 폴더가 없습니다.", details=[ErrorDetail("source_path", "existing directory", raw)], http_status=404)
    for root in forbidden_roots:
        if real == root or root in real.parents:
            raise AgentServiceError(Code.VALIDATION_FAILED, "상태 폴더 안은 저장소로 등록할 수 없습니다.", http_status=403)
    try:
        top = _git(real, "rev-parse", "--show-toplevel").decode().strip()
    except AgentServiceError as exc:
        if "not a git repository" in exc.message:
            raise AgentServiceError(Code.VALIDATION_FAILED, "Git 저장소가 아닙니다. `git init` 후 첫 커밋을 만든 폴더를 지정하세요.",
                                    details=[ErrorDetail("source_path", "git repository", str(real))]) from exc
        raise
    if Path(top).resolve() != real:
        raise AgentServiceError(Code.VALIDATION_FAILED, "Git 저장소의 최상위 폴더를 지정하세요.", details=[ErrorDetail("source_path", top, str(real))])
    return real


def resolve_commit(repo: Path, revision: str) -> str:
    if not REVISION_RE.match(revision) or ".." in revision:
        raise AgentServiceError(Code.VALIDATION_FAILED, "허용되지 않는 revision 형식입니다.", details=[ErrorDetail("revision", "branch/tag/commit", revision)])
    try:
        return _git(repo, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}").decode().strip()
    except AgentServiceError as exc:
        if exc.code != Code.VALIDATION_FAILED:
            raise
        raise AgentServiceError(Code.VALIDATION_FAILED, "그런 커밋·브랜치·태그가 없습니다. 저장소에 커밋이 있는지도 확인하세요.",
                                details=[ErrorDetail("revision", "existing commit", revision)]) from exc


def check_path(path: str) -> str | None:
    """Return a rejection reason, or None if the path is safe inside the snapshot."""
    if not path or path.startswith("/") or "\\" in path:
        return "absolute_or_invalid"
    if any(ord(c) < 32 or ord(c) == 127 for c in path):
        return "control_character"
    parts = path.split("/")  # raw split: PurePosixPath would hide '//' and '/./'
    if any(p in ("..", ".", "") for p in parts):
        return "path_traversal"
    return None


def classify(path: str) -> str | None:
    name = path.rsplit("/", 1)[-1]
    parts = path.split("/")
    if parts[0] in ("tests", "test") or name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py":
        return "test" if name.endswith(".py") else ("document" if name.endswith(DOC_SUFFIX) else "config")
    if name.endswith(".py"):
        return "code"
    if name.endswith(DOC_SUFFIX) or name in ("README", "LICENSE"):
        return "document"
    if name.endswith(CONFIG_SUFFIX) or name in (".gitignore",):
        return "config"
    return None


def exclusion_reason(path: str, size: int, limits: Limits) -> str | None:
    if SECRET_NAMES.search(path):
        return "secret_file"
    parts = path.split("/")
    if any(p in GENERATED_PARTS or p.endswith(".egg-info") for p in parts) or path.endswith(GENERATED_SUFFIX):
        return "generated"
    if size > limits.max_file_bytes:
        return "file_too_large"
    if classify(path) is None:
        return "unsupported_type"
    return None


def _read_blobs(repo: Path, oids: list[str]) -> dict[str, bytes]:
    out = _git(repo, "cat-file", "--batch", input_bytes=("\n".join(oids) + "\n").encode())
    blobs: dict[str, bytes] = {}
    i = 0
    while i < len(out):
        nl = out.index(b"\n", i)
        header = out[i:nl].decode().split()
        oid, kind, size = header[0], header[1], int(header[2])
        if kind != "blob":
            raise AgentServiceError(Code.VALIDATION_FAILED, f"blob이 아닌 객체: {oid}")
        blobs[oid] = out[nl + 1 : nl + 1 + size]
        i = nl + 1 + size + 1
    return blobs


def store_blob(blob_root: Path, data: bytes) -> str:
    digest = sha256_hex(data)
    dest = blob_root / digest[:2] / digest
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.chmod(tmp, stat.S_IRUSR | stat.S_IRGRP)
        os.replace(tmp, dest)
    return digest


def read_blob(blob_root: Path, digest: str) -> bytes:
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise AgentServiceError(Code.VALIDATION_FAILED, "잘못된 content hash")
    data = (blob_root / digest[:2] / digest).read_bytes()
    if sha256_hex(data) != digest:
        raise AgentServiceError(Code.INTERNAL, "저장된 원본이 손상되었습니다.", http_status=500)
    return data


def extract(repo: Path, commit: str, limits: Limits, blob_root: Path) -> Extraction:
    listing = _git(repo, "ls-tree", "-r", "-z", "--full-tree", commit)
    entries: list[tuple[str, str, str, str]] = []
    for rec in listing.split(b"\0"):
        if not rec:
            continue
        meta, raw_path = rec.split(b"\t", 1)
        mode, otype, oid = meta.decode().split()
        entries.append((mode, otype, oid, raw_path.decode("utf-8", errors="surrogateescape")))

    ex = Extraction(commit=commit)
    folded: dict[str, str] = {}
    for _, _, _, path in entries:
        key = unicodedata.normalize("NFC", path).casefold()
        if key in folded and folded[key] != path:
            raise AgentServiceError(
                Code.VALIDATION_FAILED, "대소문자·유니코드 정규화로 겹치는 경로가 있어 스냅샷을 만들 수 없습니다.",
                details=[ErrorDetail("path", folded[key], path)],
            )
        folded[key] = path

    candidates: list[tuple[str, str, str]] = []
    for mode, otype, oid, path in sorted(entries, key=lambda e: e[3]):
        if any("\udc80" <= c <= "\udcff" for c in path):   # file name bytes that are not UTF-8 cannot be stored or shown
            ex.excluded.append({"path": path.encode("utf-8", "surrogateescape").decode("utf-8", "replace"), "reason": "not_utf8"})
            continue
        bad = check_path(path)
        if bad:
            raise AgentServiceError(Code.VALIDATION_FAILED, "스냅샷 밖을 가리키는 경로가 있습니다.", details=[ErrorDetail("path", "relative path inside tree", f"{bad}:{path[:120]}")])
        if mode == "120000":
            ex.excluded.append({"path": path, "reason": "symlink"})
            continue
        if otype != "blob" or mode == "160000":
            ex.excluded.append({"path": path, "reason": "submodule_or_non_blob"})
            continue
        candidates.append((mode, oid, path))

    sizes = {}
    if candidates:
        out = _git(repo, "cat-file", "--batch-check", input_bytes=("\n".join(c[1] for c in candidates) + "\n").encode())
        for line in out.decode().splitlines():
            oid, _, size = line.split()
            sizes[oid] = int(size)

    keep: list[tuple[str, str, str]] = []
    for mode, oid, path in candidates:
        reason = exclusion_reason(path, sizes[oid], limits)
        if reason:
            ex.excluded.append({"path": path, "reason": reason})
        else:
            keep.append((mode, oid, path))

    blobs = _read_blobs(repo, [k[1] for k in keep]) if keep else {}
    total = 0
    for mode, oid, path in keep:
        data = blobs[oid]
        if b"\0" in data[:8192]:
            ex.excluded.append({"path": path, "reason": "binary"})
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            ex.excluded.append({"path": path, "reason": "not_utf8"})
            continue
        if len(ex.files) >= limits.max_files:
            ex.excluded.append({"path": path, "reason": "file_count_limit"})
            continue
        if total + len(data) > limits.max_total_bytes:
            ex.excluded.append({"path": path, "reason": "total_size_limit"})
            continue
        digest = store_blob(blob_root, data)
        total += len(data)
        ex.files.append(ExtractedFile(path, mode, digest, len(data), text.count("\n") + (0 if text.endswith("\n") or not text else 1), classify(path) or "code"))
    return ex
