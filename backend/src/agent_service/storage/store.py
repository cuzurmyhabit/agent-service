"""App/rag persistence (repositories, snapshots, sources, receipts, jobs, chunks).

All SQL names its schema explicitly (app.*, rag.*). Queue claims use a short
FOR UPDATE SKIP LOCKED transaction that commits immediately.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.core.hashing import canonical_hash


def iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


# ---------- idempotent commands ----------

async def receipt_lookup(conn: AsyncConnection, scope: str, key: str, request: Any) -> tuple[int, dict] | None:
    req_hash = canonical_hash(request)
    cur = conn.cursor(row_factory=dict_row)
    row = await (await cur.execute(
        "SELECT request_hash, status_code, response FROM app.command_receipts WHERE scope=%s AND idempotency_key=%s", (scope, key)
    )).fetchone()
    if row is None:
        return None
    if row["request_hash"] != req_hash:
        raise AgentServiceError(Code.IDEMPOTENCY_CONFLICT, "같은 Idempotency-Key를 다른 요청에 다시 쓸 수 없습니다.",
                              details=[ErrorDetail("Idempotency-Key", "same request body", "different body")], http_status=409)
    return row["status_code"], row["response"]


async def receipt_store(conn: AsyncConnection, scope: str, key: str, request: Any, status: int, response: dict) -> None:
    await conn.execute(
        "INSERT INTO app.command_receipts(scope, idempotency_key, request_hash, status_code, response) VALUES (%s,%s,%s,%s,%s)",
        (scope, key, canonical_hash(request), status, Jsonb(response)),
    )


# ---------- repositories & snapshots ----------

def repository_out(r: dict) -> dict:
    return {"id": str(r["id"]), "display_name": r["display_name"], "source_path": r["source_path"], "created_at": iso(r["created_at"])}


def snapshot_out(s: dict) -> dict:
    return {"id": str(s["id"]), "repository_id": str(s["repository_id"]), "commit": s["commit"], "source_tree_hash": s["source_tree_hash"],
            "created_at": iso(s["created_at"]), "index_status": s["index_status"]}


async def get_repository(conn: AsyncConnection, repository_id: str) -> dict:
    cur = conn.cursor(row_factory=dict_row)
    r = await (await cur.execute("SELECT * FROM app.repositories WHERE id=%s", (repository_id,))).fetchone()
    if r is None:
        raise AgentServiceError(Code.NOT_FOUND, "저장소가 없습니다.", http_status=404)
    return r


async def list_repositories(conn: AsyncConnection) -> list[dict]:
    cur = conn.cursor(row_factory=dict_row)
    return await (await cur.execute("SELECT * FROM app.repositories ORDER BY created_at")).fetchall()


async def find_repository_by_path(conn: AsyncConnection, path: str) -> dict | None:
    cur = conn.cursor(row_factory=dict_row)
    return await (await cur.execute("SELECT * FROM app.repositories WHERE source_path=%s", (path,))).fetchone()


async def insert_repository(conn: AsyncConnection, display_name: str, path: str) -> dict:
    cur = conn.cursor(row_factory=dict_row)
    return await (await cur.execute(
        "INSERT INTO app.repositories(id, display_name, source_path) VALUES (%s,%s,%s) RETURNING *", (uuid.uuid4(), display_name, path)
    )).fetchone()


async def get_snapshot(conn: AsyncConnection, snapshot_id: str) -> dict:
    cur = conn.cursor(row_factory=dict_row)
    s = await (await cur.execute("SELECT * FROM app.snapshots WHERE id=%s", (snapshot_id,))).fetchone()
    if s is None:
        raise AgentServiceError(Code.NOT_FOUND, "스냅샷이 없습니다.", http_status=404)
    return s


async def list_snapshots(conn: AsyncConnection, repository_id: str) -> list[dict]:
    cur = conn.cursor(row_factory=dict_row)
    return await (await cur.execute("SELECT * FROM app.snapshots WHERE repository_id=%s ORDER BY created_at", (repository_id,))).fetchall()


async def find_snapshot(conn: AsyncConnection, repository_id: str, commit: str) -> dict | None:
    cur = conn.cursor(row_factory=dict_row)
    return await (await cur.execute("SELECT * FROM app.snapshots WHERE repository_id=%s AND commit=%s", (repository_id, commit))).fetchone()


async def insert_snapshot(conn: AsyncConnection, repository_id: str, extraction) -> dict:
    """Snapshot + SourceVersions + their ArtifactRevisions in one transaction (caller commits)."""
    cur = conn.cursor(row_factory=dict_row)
    sid = uuid.uuid4()
    snap = await (await cur.execute(
        "INSERT INTO app.snapshots(id, repository_id, commit, source_tree_hash, included_files, included_bytes, excluded) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (sid, repository_id, extraction.commit, extraction.source_tree_hash, len(extraction.files), extraction.total_bytes, Jsonb(extraction.excluded)),
    )).fetchone()
    for f in extraction.files:
        sv_id, ar_id = uuid.uuid4(), uuid.uuid4()
        await cur.execute(
            "INSERT INTO app.artifact_revisions(id, entity_id, artifact_kind, revision, content_hash, dependency_artifact_ids, dependencies_complete) "
            "VALUES (%s,%s,'source',1,%s,'{}',true)",
            (ar_id, sv_id, f.content_hash),
        )
        await cur.execute(
            "INSERT INTO app.source_versions(id, snapshot_id, logical_key, path, content_hash, kind, byte_size, line_count, git_mode, artifact_revision_id) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (sv_id, sid, f"{repository_id}:{f.path}", f.path, f.content_hash, f.kind, f.size, f.line_count, f.mode, ar_id),
        )
    return snap


async def snapshot_sources(conn: AsyncConnection, snapshot_id: str) -> list[dict]:
    cur = conn.cursor(row_factory=dict_row)
    return await (await cur.execute("SELECT * FROM app.source_versions WHERE snapshot_id=%s ORDER BY path", (snapshot_id,))).fetchall()


async def get_source(conn: AsyncConnection, source_id: str) -> dict:
    cur = conn.cursor(row_factory=dict_row)
    r = await (await cur.execute("SELECT * FROM app.source_versions WHERE id=%s", (source_id,))).fetchone()
    if r is None:
        raise AgentServiceError(Code.NOT_FOUND, "원본 자료가 없습니다.", http_status=404)
    return r


def source_out(r: dict) -> dict:
    return {"id": str(r["id"]), "snapshot_id": str(r["snapshot_id"]), "logical_key": r["logical_key"], "path": r["path"],
            "content_hash": r["content_hash"], "kind": r["kind"], "embedding_fingerprint": r["embedding_fingerprint"],
            "artifact_revision_id": str(r["artifact_revision_id"])}


async def set_index_status(conn: AsyncConnection, snapshot_id: str, status: str) -> None:
    await conn.execute("UPDATE app.snapshots SET index_status=%s WHERE id=%s", (status, snapshot_id))


# ---------- jobs ----------

def job_out(j: dict) -> dict:
    return {"id": str(j["id"]), "kind": j["kind"], "status": j["status"], "run_id": str(j["run_id"]) if j["run_id"] else None, "created_at": iso(j["created_at"])}


async def enqueue(conn: AsyncConnection, kind: str, payload: dict, run_id: str | None = None) -> dict:
    cur = conn.cursor(row_factory=dict_row)
    return await (await cur.execute(
        "INSERT INTO app.jobs(id, kind, payload, run_id) VALUES (%s,%s,%s,%s) RETURNING *", (uuid.uuid4(), kind, Jsonb(payload), run_id)
    )).fetchone()


async def claim_job(conn: AsyncConnection, owner: str, lease_seconds: int) -> dict | None:
    """Short claim transaction; expired 'running' leases are only reclaimable for kinds whose side
    effects are idempotent or ledgered (index rebuilds; investigate/resume replay via the step ledger)."""
    async with conn.transaction():
        cur = conn.cursor(row_factory=dict_row)
        job = await (await cur.execute(
            "SELECT * FROM app.jobs WHERE status='queued' "
            "   OR (status='running' AND kind IN ('index','investigate','resume','apply','compare','revalidate') AND lease_expires_at < now()) "
            "ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED"
        )).fetchone()
        if job is None:
            return None
        return await (await cur.execute(
            "UPDATE app.jobs SET status='running', lease_owner=%s, lease_expires_at=now() + make_interval(secs => %s), "
            "heartbeat_at=now(), attempts=attempts+1, updated_at=now() WHERE id=%s RETURNING *",
            (owner, lease_seconds, job["id"]),
        )).fetchone()


async def heartbeat(conn: AsyncConnection, job_id, owner: str, lease_seconds: int) -> bool:
    cur = await conn.execute(
        "UPDATE app.jobs SET heartbeat_at=now(), lease_expires_at=now() + make_interval(secs => %s) WHERE id=%s AND lease_owner=%s AND status='running'",
        (lease_seconds, job_id, owner),
    )
    return cur.rowcount == 1


async def finish_job(conn: AsyncConnection, job_id, owner: str, status: str, error: dict | None = None) -> None:
    await conn.execute(
        "UPDATE app.jobs SET status=%s, error=%s, lease_owner=NULL, lease_expires_at=NULL, updated_at=now() WHERE id=%s AND lease_owner=%s",
        (status, Jsonb(error) if error else None, job_id, owner),
    )


async def get_job(conn: AsyncConnection, job_id: str) -> dict:
    cur = conn.cursor(row_factory=dict_row)
    j = await (await cur.execute("SELECT * FROM app.jobs WHERE id=%s", (job_id,))).fetchone()
    if j is None:
        raise AgentServiceError(Code.NOT_FOUND, "작업이 없습니다.", http_status=404)
    return j


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)
