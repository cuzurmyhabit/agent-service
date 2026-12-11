"""Index a snapshot: chunk → E5 passage input → (cache | CPU embed) → rag.chunks.

Scope keys on every row: repository_id, snapshot_id, embedding_fingerprint. Vector reuse
only via rag.embedding_cache keyed by the exact input hash + pipeline fingerprint.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.core.hashing import sha256_hex
from agent_service.retrieval.chunker import chunk_file, normalize_symbol, search_text
from agent_service.retrieval.embedding import (
    DIMENSIONS,
    E5Embedder,
    fit_passage,
    pipeline_spec,
)
from agent_service.retrieval.snapshot import read_blob
from agent_service.storage import store


async def ensure_pipeline(conn: AsyncConnection, emb: E5Embedder) -> None:
    lk = emb.lock
    await conn.execute(
        "INSERT INTO rag.embedding_pipelines(fingerprint, model_id, model_revision, files_fingerprint, dimensions, pipeline) "
        "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (fingerprint) DO NOTHING",
        (emb.fingerprint, lk.model_id, lk.revision, lk.files_fingerprint, DIMENSIONS, Jsonb(pipeline_spec(lk.model_id, lk.revision, lk.files_fingerprint))),
    )


async def index_snapshot(conn: AsyncConnection, snapshot_id: str, emb: E5Embedder, blob_root: Path, max_chunks: int) -> dict:
    snap = await store.get_snapshot(conn, snapshot_id)
    sources = await store.snapshot_sources(conn, snapshot_id)
    await ensure_pipeline(conn, emb)

    pending = []  # (source, chunk, input_text, input_hash)
    for sv in sources:
        text = read_blob(blob_root, sv["content_hash"]).decode("utf-8")
        for ch in chunk_file(sv["path"], sv["kind"], text, emb.count_tokens):
            inp = fit_passage(ch.path, ch.symbol, ch.body, emb.count_tokens)
            pending.append((sv, ch, inp, sha256_hex(inp.encode())))
    if len(pending) > max_chunks:
        raise AgentServiceError(Code.RESOURCE_LIMIT, "색인 청크 수가 제한을 넘습니다.", details=[ErrorDetail("chunks", f"<= {max_chunks}", str(len(pending)))])

    cached: dict[str, object] = {}
    if pending:
        cur = await conn.execute(
            "SELECT input_hash, embedding FROM rag.embedding_cache WHERE embedding_fingerprint=%s AND input_hash = ANY(%s)",
            (emb.fingerprint, [p[3] for p in pending]),
        )
        cached = {h: v for h, v in await cur.fetchall()}
    todo = [p for p in pending if p[3] not in cached]
    fresh = {}
    if todo:
        vecs = await asyncio.to_thread(emb.embed_passages, [p[2] for p in todo])
        for p, v in zip(todo, vecs, strict=True):
            fresh[p[3]] = v
    async with conn.transaction():
        await conn.execute("DELETE FROM rag.chunks WHERE snapshot_id=%s AND embedding_fingerprint=%s", (snapshot_id, emb.fingerprint))
        for h, v in fresh.items():
            await conn.execute(
                "INSERT INTO rag.embedding_cache(input_hash, embedding_fingerprint, embedding) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                (h, emb.fingerprint, v),
            )
        for sv, ch, inp, h in pending:
            vec = fresh.get(h, cached.get(h))
            await conn.execute(
                "INSERT INTO rag.chunks(id, repository_id, snapshot_id, source_version_id, embedding_fingerprint, path, kind, symbol, symbol_norm, "
                "start_line, end_line, body, body_hash, input_hash, e5_tokens, search_text, embedding) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (uuid.uuid4(), snap["repository_id"], snapshot_id, sv["id"], emb.fingerprint, ch.path, ch.kind, ch.symbol, normalize_symbol(ch.symbol),
                 ch.start_line, ch.end_line, ch.body, sha256_hex(ch.body.encode()), h, emb.count_tokens(inp), search_text(ch.path, ch.symbol, ch.body), vec),
            )
        await conn.execute("UPDATE app.source_versions SET embedding_fingerprint=%s WHERE snapshot_id=%s", (emb.fingerprint, snapshot_id))
        await store.set_index_status(conn, snapshot_id, "ready")
    return {"chunks": len(pending), "embedded_now": len(fresh), "reused_from_cache": len(pending) - len(todo), "sources": len(sources)}
