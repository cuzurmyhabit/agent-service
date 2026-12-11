"""Hybrid search inside one snapshot.

keyword: to_tsvector/websearch_to_tsquery('pg_catalog.simple') + GIN, ordered by ts_rank_cd
semantic: E5 query vector, `<=>` cosine distance ascending (exact scan, no HNSW in P0)
exact: symbol / path lookups for identifiers like `report_date`
fusion: RRF(k=60) over 12 + 12 candidates. Scope (snapshot + pipeline fingerprint) is applied
in every candidate query, never filtered afterwards. Korean morphology is NOT provided by
`simple`; Korean recall relies on the semantic side.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.retrieval.embedding import DIMENSIONS, E5Embedder

IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_./]{2,}")


@dataclass
class Hit:
    chunk_id: str
    source_version_id: str
    path: str
    kind: str
    symbol: str | None
    start_line: int
    end_line: int
    body: str
    score: float
    keyword_rank: int | None
    semantic_rank: int | None
    exact: bool
    distance: float | None

    def as_dict(self) -> dict:
        return self.__dict__ | {"score": round(self.score, 6), "distance": None if self.distance is None else round(self.distance, 6)}


def rrf(rankings: list[list[str]], k: int) -> dict[str, float]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        for pos, cid in enumerate(ranking, start=1):
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + pos)
    return scores


async def search(conn: AsyncConnection, snapshot_id: str, query: str, emb: E5Embedder, *, keyword_n: int = 12,
                 semantic_n: int = 12, rrf_k: int = 60, limit: int = 3) -> list[Hit]:
    if not query.strip():
        raise AgentServiceError(Code.VALIDATION_FAILED, "검색어가 비어 있습니다.", details=[ErrorDetail("q", "non-empty", "")])
    cur = conn.cursor(row_factory=dict_row)
    fp = emb.fingerprint
    have = await (await cur.execute(
        "SELECT count(*) AS n FROM rag.chunks WHERE snapshot_id=%s AND embedding_fingerprint=%s", (snapshot_id, fp)
    )).fetchone()
    if have["n"] == 0:
        other = await (await cur.execute("SELECT DISTINCT embedding_fingerprint FROM rag.chunks WHERE snapshot_id=%s", (snapshot_id,))).fetchall()
        if other:
            raise AgentServiceError(Code.MODEL_DIGEST_MISMATCH, "이 스냅샷의 색인은 다른 임베딩 지문으로 만들어졌습니다. 재색인이 필요합니다.",
                                  details=[ErrorDetail("embedding_fingerprint", fp, other[0]["embedding_fingerprint"])], http_status=409)
        raise AgentServiceError(Code.NOT_FOUND, "스냅샷이 아직 색인되지 않았습니다.", http_status=409)

    kw = await (await cur.execute(
        "SELECT id::text AS id FROM rag.chunks, websearch_to_tsquery('pg_catalog.simple', %s) q "
        "WHERE snapshot_id=%s AND embedding_fingerprint=%s AND tsv @@ q "
        "ORDER BY ts_rank_cd(tsv, q) DESC, path, start_line LIMIT %s",
        (query, snapshot_id, fp, keyword_n),
    )).fetchall()

    qvec = (await asyncio.to_thread(emb.embed_queries, [query]))[0]   # CPU work: keep the event loop responsive
    if len(qvec) != DIMENSIONS:
        raise AgentServiceError(Code.MODEL_PROTOCOL_INVALID, "질의 벡터 차원이 384가 아닙니다.")
    sem = await (await cur.execute(
        "SELECT id::text AS id, embedding <=> %s AS distance FROM rag.chunks "
        "WHERE snapshot_id=%s AND embedding_fingerprint=%s ORDER BY embedding <=> %s, path, start_line LIMIT %s",
        (qvec, snapshot_id, fp, qvec, semantic_n),
    )).fetchall()

    idents = {t.lower() for t in IDENT.findall(query)}
    exact_ids: list[str] = []
    if idents:
        ex = await (await cur.execute(
            "SELECT id::text AS id FROM rag.chunks WHERE snapshot_id=%s AND embedding_fingerprint=%s "
            "AND (symbol_norm = ANY(%s) OR split_part(symbol_norm, '.', 2) = ANY(%s) OR lower(path) = ANY(%s)) ORDER BY path, start_line LIMIT 12",
            (snapshot_id, fp, list(idents), list(idents), list(idents)),
        )).fetchall()
        exact_ids = [r["id"] for r in ex]

    kw_ids = [r["id"] for r in kw]
    sem_ids = [r["id"] for r in sem]
    dist = {r["id"]: float(r["distance"]) for r in sem}
    scores = rrf([kw_ids, sem_ids] + ([exact_ids] if exact_ids else []), rrf_k)
    top = sorted(scores, key=lambda c: (-scores[c], c))[:limit]
    if not top:
        return []
    rows = await (await cur.execute(
        "SELECT id::text AS id, source_version_id::text AS sv, path, kind, symbol, start_line, end_line, body FROM rag.chunks WHERE id = ANY(%s::uuid[])",
        (top,),
    )).fetchall()
    by_id = {r["id"]: r for r in rows}
    return [
        Hit(c, by_id[c]["sv"], by_id[c]["path"], by_id[c]["kind"], by_id[c]["symbol"], by_id[c]["start_line"], by_id[c]["end_line"], by_id[c]["body"],
            scores[c], kw_ids.index(c) + 1 if c in kw_ids else None, sem_ids.index(c) + 1 if c in sem_ids else None, c in exact_ids, dist.get(c))
        for c in top
    ]
