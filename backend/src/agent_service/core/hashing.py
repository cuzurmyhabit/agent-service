"""Canonical JSON hashing: sorted keys, UTF-8, fixed separators."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_hash(value: Any) -> str:
    return sha256_hex(canonical_json(value))


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def files_fingerprint(root: Path, names: list[str]) -> str:
    """Hash of (relative name, file sha256) pairs, independent of mtime."""
    entries = [{"name": n, "sha256": file_sha256(root / n)} for n in sorted(names)]
    return canonical_hash(entries)
