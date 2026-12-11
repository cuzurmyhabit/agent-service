"""API: repositories, snapshots, indexing jobs, source content, snapshot search.

Mutations require Idempotency-Key and are recorded in app.command_receipts in the same
transaction as their effect. `GET /snapshots/{id}/search` and the list endpoints are
read-only additions.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import JSONResponse
from psycopg.errors import UniqueViolation
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.core.text import split_lines
from agent_service.retrieval import search as search_mod
from agent_service.retrieval.snapshot import (
    Limits,
    extract,
    read_blob,
    resolve_commit,
    validate_repository_path,
)
from agent_service.storage import store

router = APIRouter()
IdemKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)]
MAX_CONTENT_LINES = 400


class RepositoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_path: str = Field(min_length=1, max_length=4096)
    display_name: str = Field(min_length=1, max_length=100)


class SnapshotCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: str = Field(min_length=1, max_length=100)


def _uuid(value: str, field: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise AgentServiceError(Code.NOT_FOUND, "형식이 맞지 않는 ID입니다.", details=[ErrorDetail(field, "uuid", value[:60])], http_status=404) from exc


def _ctx(request: Request):
    ctx = request.app.state.ctx
    ctx.require_db()
    return ctx


@router.post("/repositories", status_code=201)
async def create_repository(body: RepositoryCreate, request: Request, idem: IdemKey):
    ctx = _ctx(request)
    path = await run_in_threadpool(validate_repository_path, body.source_path, [ctx.settings.data_dir])
    req = {"source_path": str(path), "display_name": body.display_name}
    async with ctx.app_pool.connection() as conn:
        async with conn.transaction():
            prior = await store.receipt_lookup(conn, "repositories", idem, req)
            if prior:
                return JSONResponse(prior[1], status_code=prior[0])
            existing = await store.find_repository_by_path(conn, str(path))
            if existing:
                raise AgentServiceError(Code.REVISION_MISMATCH, "이미 등록된 저장소입니다.", details=[ErrorDetail("source_path", "new path", str(path))], http_status=409)
            try:
                out = store.repository_out(await store.insert_repository(conn, body.display_name, str(path)))
            except UniqueViolation as exc:   # two requests at once
                raise AgentServiceError(Code.REVISION_MISMATCH, "이미 등록된 저장소입니다.", http_status=409) from exc
            await store.receipt_store(conn, "repositories", idem, req, 201, out)
    return JSONResponse(out, status_code=201)


@router.get("/repositories")
async def list_repositories(request: Request):
    ctx = _ctx(request)
    async with ctx.app_pool.connection() as conn:
        repos = await store.list_repositories(conn)
        out = []
        for r in repos:
            snaps = await store.list_snapshots(conn, r["id"])
            out.append(store.repository_out(r) | {"snapshots": [store.snapshot_out(s) for s in snaps]})
    return out


@router.post("/repositories/{repository_id}/snapshots", status_code=201)
async def create_snapshot(repository_id: str, body: SnapshotCreate, request: Request, idem: IdemKey):
    ctx = _ctx(request)
    repository_id = _uuid(repository_id, "repository_id")
    req = {"repository_id": repository_id, "revision": body.revision}
    async with ctx.app_pool.connection() as conn:
        prior = await store.receipt_lookup(conn, "snapshots", idem, req)
        if prior:
            return JSONResponse(prior[1], status_code=prior[0])
        repo = await store.get_repository(conn, repository_id)
    from pathlib import Path

    path = Path(repo["source_path"])
    commit = await run_in_threadpool(resolve_commit, path, body.revision)
    r = ctx.settings.retrieval
    limits = Limits(r.max_tracked_files, r.max_file_bytes, r.max_source_bytes)
    async with ctx.app_pool.connection() as conn:
        existing = await store.find_snapshot(conn, repository_id, commit)
        if existing is None:
            extraction = await run_in_threadpool(extract, path, commit, limits, ctx.blob_root)
        async with conn.transaction():
            prior = await store.receipt_lookup(conn, "snapshots", idem, req)
            if prior:
                return JSONResponse(prior[1], status_code=prior[0])
            snap = existing or await store.find_snapshot(conn, repository_id, commit)
            if snap is None:
                try:
                    snap = await store.insert_snapshot(conn, repository_id, extraction)
                except UniqueViolation:
                    raise AgentServiceError(Code.REVISION_MISMATCH, "동시에 같은 스냅샷을 만들었습니다. 다시 시도하세요.", retryable=True, http_status=409)
            out = store.snapshot_out(snap)
            await store.receipt_store(conn, "snapshots", idem, req, 201, out)
    return JSONResponse(out, status_code=201)


@router.get("/snapshots/{snapshot_id}")
async def snapshot_detail(snapshot_id: str, request: Request):
    """Read-only extension: snapshot with its source list and recorded exclusions."""
    ctx = _ctx(request)
    snapshot_id = _uuid(snapshot_id, "snapshot_id")
    async with ctx.app_pool.connection() as conn:
        snap = await store.get_snapshot(conn, snapshot_id)
        sources = await store.snapshot_sources(conn, snapshot_id)
    return store.snapshot_out(snap) | {
        "included_files": snap["included_files"],
        "included_bytes": snap["included_bytes"],
        "excluded": snap["excluded"],
        "sources": [store.source_out(s) | {"line_count": s["line_count"]} for s in sources],
    }


@router.post("/snapshots/{snapshot_id}/index", status_code=202)
async def index_snapshot(snapshot_id: str, request: Request, idem: IdemKey):
    ctx = _ctx(request)
    snapshot_id = _uuid(snapshot_id, "snapshot_id")
    req = {"snapshot_id": snapshot_id}
    async with ctx.app_pool.connection() as conn:
        async with conn.transaction():
            prior = await store.receipt_lookup(conn, "index", idem, req)
            if prior:
                return JSONResponse(prior[1], status_code=prior[0])
            await store.get_snapshot(conn, snapshot_id)
            job = await store.enqueue(conn, "index", {"snapshot_id": snapshot_id})
            await store.set_index_status(conn, snapshot_id, "queued")
            out = store.job_out(job)
            await store.receipt_store(conn, "index", idem, req, 202, out)
    return JSONResponse(out, status_code=202)


@router.get("/jobs/{job_id}")
async def job_detail(job_id: str, request: Request):
    """Read-only extension used by the UI to follow an index job."""
    ctx = _ctx(request)
    async with ctx.app_pool.connection() as conn:
        j = await store.get_job(conn, _uuid(job_id, "job_id"))
    return store.job_out(j) | {"error": j["error"], "attempts": j["attempts"]}


@router.get("/sources/{source_id}/content")
async def source_content(source_id: str, request: Request, start_line: int | None = Query(None, ge=1), end_line: int | None = Query(None, ge=1)):
    ctx = _ctx(request)
    async with ctx.app_pool.connection() as conn:
        sv = await store.get_source(conn, _uuid(source_id, "source_id"))
    total = max(1, sv["line_count"])
    s = start_line or 1
    e = end_line or min(total, s + MAX_CONTENT_LINES - 1)
    if s > e or s > total:
        raise AgentServiceError(Code.VALIDATION_FAILED, "줄 범위가 자료 밖입니다.", details=[ErrorDetail("start_line", f"1..{total}", str(s))], http_status=400)
    e2 = min(e, total, s + MAX_CONTENT_LINES - 1)
    lines = split_lines(read_blob(ctx.blob_root, sv["content_hash"]).decode("utf-8"))
    return {"source": store.source_out(sv), "start_line": s, "end_line": e2, "text": "\n".join(lines[s - 1 : e2]), "truncated": e2 < min(e, total) or (end_line is None and e2 < total)}  # EOF is not truncation; only the line cap is


@router.get("/snapshots/{snapshot_id}/search")
async def snapshot_search(snapshot_id: str, request: Request, q: str = Query(min_length=1, max_length=300), limit: int = Query(5, ge=1, le=12)):
    """Read-only hybrid search for the search screen."""
    ctx = _ctx(request)
    emb = await run_in_threadpool(ctx.embedder)
    r = ctx.settings.retrieval
    async with ctx.app_pool.connection() as conn:
        await store.get_snapshot(conn, _uuid(snapshot_id, "snapshot_id"))
        hits = await search_mod.search(conn, snapshot_id, q, emb, keyword_n=r.keyword_candidates, semantic_n=r.semantic_candidates, rrf_k=r.rrf_k, limit=limit)
    return {"snapshot_id": snapshot_id, "query": q, "embedding_fingerprint": emb.fingerprint, "hits": [h.as_dict() for h in hits]}
