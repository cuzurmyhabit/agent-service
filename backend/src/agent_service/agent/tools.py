"""Allowed tools. Python executes only these, with server-resolved arguments.

Each tool is split into `compute` (reads, CPU work; no transaction held) and `commit`
(domain rows + events inside the caller's transaction). The model never supplies paths,
hashes or commands: it names an alias registered for the call, which the server resolved
to a SourceVersion of the run's own snapshot before the tool runs.

Investigation tools: search_context, read_source. run_repro / plan_comparison / validate_edit /
read_diff are registered by later stages and are not offered to the model before then.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.core.text import split_lines
from agent_service.retrieval.search import search
from agent_service.retrieval.snapshot import read_blob
from agent_service.storage import runs, store

M2_ACTIONS = frozenset({"search_context", "read_source", "finish", "request_input"})
MAX_READ_LINES = 80
SEARCH_NEW_EVIDENCE = 2


@dataclass(frozen=True)
class FoundRange:
    source_version_id: str
    start: int
    end: int
    excerpt: str


async def find(conn: AsyncConnection, snapshot_id: str, query: str, emb, settings, limit: int, exact_only: bool = False) -> list[FoundRange]:
    r = settings.retrieval
    hits = await search(conn, snapshot_id, query, emb, keyword_n=r.keyword_candidates, semantic_n=r.semantic_candidates,
                        rrf_k=r.rrf_k, limit=limit)
    if exact_only:  # definitions whose symbol name matches exactly (no fuzzy neighbours)
        hits = [h for h in hits if h.exact and h.kind == "code"]
    out = []
    for h in hits:
        body = split_lines(h.body)[:MAX_READ_LINES]
        out.append(FoundRange(str(h.source_version_id), h.start_line, h.start_line + max(0, len(body) - 1), "\n".join(body)))
    return out


async def read_range(conn: AsyncConnection, snapshot_id: str, source_version_id: str, start: int, end: int, blob_root: Path) -> FoundRange:
    src = await store.get_source(conn, source_version_id)
    if str(src["snapshot_id"]) != str(snapshot_id):  # scope: only the run's own snapshot
        raise AgentServiceError(Code.VALIDATION_FAILED, "조사 범위 밖 자료입니다.", http_status=403)
    if not (1 <= start <= end <= src["line_count"]) or end - start + 1 > MAX_READ_LINES:
        raise AgentServiceError(Code.VALIDATION_FAILED, "줄 범위가 자료 밖이거나 80줄을 넘습니다.", http_status=422,
                              details=[ErrorDetail("lines", f"1..{src['line_count']}, <= 80", f"{start}-{end}")])
    text = await asyncio.to_thread(read_blob, blob_root, src["content_hash"])
    lines = split_lines(text.decode("utf-8"))
    return FoundRange(str(src["id"]), start, end, "\n".join(lines[start - 1:end]))


async def commit_ranges(conn: AsyncConnection, run_id, found: list[FoundRange], origin: str, max_new: int) -> dict[str, Any]:
    """Insert evidence for new ranges (duplicates in this run are reused) and emit evidence.added."""
    new, reused = [], []
    for f in found:
        if len(new) >= max_new:
            break
        src = await store.get_source(conn, f.source_version_id)
        ev, created = await runs.insert_evidence(conn, run_id, src, f.start, f.end, f.excerpt, origin)
        label = f"{ev['alias']} {src['path']}:{f.start}-{f.end}"
        if created:
            new.append(label)
            await runs.emit(conn, run_id, "evidence.added", f"근거 {label}", entity_id=ev["id"], entity_kind="evidence")
        else:
            reused.append(label)
    return {"new": new, "reused": reused}
