"""Isolated workspaces built from an immutable snapshot (never from the user's working tree).

Files come from the content-addressed blob store of the snapshot's SourceVersions, so the
container sees exactly the validated snapshot (secrets and excluded files are absent). A
patched workspace overrides one file; its tree hash is computed the same way as the
snapshot's `source_tree_hash` so the two are comparable.
"""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from psycopg import AsyncConnection

from agent_service.core.hashing import canonical_hash, sha256_hex
from agent_service.retrieval.snapshot import check_path, read_blob
from agent_service.storage import store


def tree_hash(files: list[tuple[str, str, str]]) -> str:
    """Same formula as Extraction.source_tree_hash: [[path, mode, sha256], ...] sorted by path."""
    return canonical_hash([[p, m, h] for p, m, h in sorted(files)])


async def materialize(conn: AsyncConnection, snapshot_id: str, blob_root: Path, work_root: Path,
                      override: dict[str, bytes] | None = None) -> tuple[Path, str]:
    override = override or {}
    dest = work_root / uuid.uuid4().hex
    dest.mkdir(parents=True, mode=0o755)
    entries: list[tuple[str, str, str]] = []
    sources = await store.snapshot_sources(conn, snapshot_id)
    known = {s["path"] for s in sources}
    unknown = set(override) - known
    if unknown:
        raise ValueError(f"스냅샷에 없는 파일은 덮어쓸 수 없습니다: {sorted(unknown)[:1]}")
    for s in sources:
        if check_path(s["path"]):
            raise ValueError(f"unsafe path in snapshot: {s['path'][:80]}")
        data = override.get(s["path"])
        if data is None:
            data = read_blob(blob_root, s["content_hash"])
        target = dest / s["path"]
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        target.write_bytes(data)
        target.chmod(0o755 if s["git_mode"] == "100755" else 0o644)
        entries.append((s["path"], s["git_mode"], sha256_hex(data)))
    return dest, tree_hash(entries)


def discard(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
