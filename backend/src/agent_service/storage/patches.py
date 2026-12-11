"""storage: test executions, patch proposals, approvals, apply ledger."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from agent_service.core.errors import AgentServiceError, Code
from agent_service.storage import runs
from agent_service.storage.store import iso


def _cur(conn: AsyncConnection):
    return conn.cursor(row_factory=dict_row)


# ---------- test executions ----------

async def insert_execution(conn: AsyncConnection, run_id, purpose: str, res) -> dict:
    art = await runs.insert_artifact(conn, run_id, "log", res.output, res.truncated)
    return await (await _cur(conn).execute(
        "INSERT INTO app.test_executions(id, run_id, purpose, executor, manifest, manifest_hash, exit_code, outcome, results, output_artifact_id, observed) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (uuid.uuid4(), run_id, purpose, res.executor, Jsonb(res.manifest), res.manifest_hash, res.exit_code, res.outcome,
         Jsonb(res.results), art["id"], Jsonb(res.observed)),
    )).fetchone()


async def run_executions(conn: AsyncConnection, run_id) -> list[dict]:
    return await (await _cur(conn).execute("SELECT * FROM app.test_executions WHERE run_id=%s ORDER BY created_at", (run_id,))).fetchall()


def execution_out(x: dict) -> dict:
    return {"id": str(x["id"]), "purpose": x["purpose"], "executor": x["executor"], "outcome": x["outcome"], "exit_code": x["exit_code"],
            "results": x["results"], "manifest": x["manifest"], "manifest_hash": x["manifest_hash"], "output_artifact_id": str(x["output_artifact_id"]),
            "fresh_execution": x["fresh_execution"], "observed": x["observed"], "created_at": iso(x["created_at"])}


# ---------- patches ----------

async def insert_patch(conn: AsyncConnection, run_id, candidate: int, source: dict, base_commit: str, before_hash: str, after_hash: str,
                       edit: dict, diff: str, patch_hash: str, parents: list) -> dict:
    pid = uuid.uuid4()
    rev = await runs.add_revision(conn, pid, "patch", {"path": source["path"], "base_commit": base_commit, "patch_hash": patch_hash,
                                                       "before_sha256": before_hash, "after_sha256": after_hash}, parents, True)
    return await (await _cur(conn).execute(
        "INSERT INTO app.patches(id, run_id, candidate, source_version_id, path, base_commit, before_hash, after_hash, edit, diff, patch_hash, status, artifact_revision_id) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'proposed',%s) RETURNING *",
        (pid, run_id, candidate, source["id"], source["path"], base_commit, before_hash, after_hash, Jsonb(edit), diff, patch_hash, rev["id"]),
    )).fetchone()


async def get_patch(conn: AsyncConnection, patch_id, for_update: bool = False) -> dict:
    p = await (await _cur(conn).execute("SELECT * FROM app.patches WHERE id=%s" + (" FOR UPDATE" if for_update else ""), (patch_id,))).fetchone()
    if p is None:
        raise AgentServiceError(Code.NOT_FOUND, "수정안이 없습니다.", http_status=404)
    return p


async def update_patch(conn: AsyncConnection, patch_id, **fields) -> dict:
    cols = ", ".join(f"{k}=%s" for k in fields)
    vals = [Jsonb(v) if k in ("capsule", "failure_reasons") else v for k, v in fields.items()]
    return await (await _cur(conn).execute(f"UPDATE app.patches SET {cols}, updated_at=now() WHERE id=%s RETURNING *", (*vals, patch_id))).fetchone()


async def run_patches(conn: AsyncConnection, run_id) -> list[dict]:
    return await (await _cur(conn).execute("SELECT * FROM app.patches WHERE run_id=%s ORDER BY candidate", (run_id,))).fetchall()


def patch_out(p: dict) -> dict:
    return {"id": str(p["id"]), "run_id": str(p["run_id"]), "base_commit": p["base_commit"], "patch_hash": p["patch_hash"],
            "validation_capsule_hash": p["validation_capsule_hash"] or p["patch_hash"],  # contract requires a hash; see patch_extra
            "diff": p["diff"], "status": p["status"], "validation_passed": p["validation_passed"],
            "artifact_revision_id": str(p["artifact_revision_id"])}


def patch_extra(p: dict) -> dict:
    """Read-only display fields beyond the PatchProposal contract."""
    return {"id": str(p["id"]), "candidate": p["candidate"], "path": p["path"], "before_hash": p["before_hash"], "after_hash": p["after_hash"],
            "capsule": p["capsule"], "has_capsule": p["validation_capsule_hash"] is not None, "failure_reasons": p["failure_reasons"],
            "rationale": (p["edit"] or {}).get("rationale", "")}


# ---------- approvals ----------

async def insert_approval(conn: AsyncConnection, patch: dict, decision: str, ttl_seconds: int, now: datetime) -> dict:
    aid = uuid.uuid4()
    content = {"patch_id": str(patch["id"]), "decision": decision, "patch_hash": patch["patch_hash"],
               "capsule_hash": patch["validation_capsule_hash"], "base_commit": patch["base_commit"]}
    rev = await runs.add_revision(conn, aid, "approval", content, [patch["artifact_revision_id"]], True)
    status = "approved" if decision == "approve" else "rejected"
    return await (await _cur(conn).execute(
        "INSERT INTO app.approvals(id, patch_id, run_id, decision, status, scope, patch_hash, capsule_hash, base_commit, expires_at, artifact_revision_id) "
        "VALUES (%s,%s,%s,%s,%s,'apply_working_tree',%s,%s,%s,%s,%s) RETURNING *",
        (aid, patch["id"], patch["run_id"], decision, status, patch["patch_hash"], patch["validation_capsule_hash"], patch["base_commit"],
         now + timedelta(seconds=ttl_seconds), rev["id"]),
    )).fetchone()


async def get_approval(conn: AsyncConnection, approval_id, for_update: bool = False) -> dict:
    a = await (await _cur(conn).execute("SELECT * FROM app.approvals WHERE id=%s" + (" FOR UPDATE" if for_update else ""), (approval_id,))).fetchone()
    if a is None:
        raise AgentServiceError(Code.NOT_FOUND, "승인 기록이 없습니다.", http_status=404)
    return a


async def set_approval(conn: AsyncConnection, approval_id, status: str, consumed: bool = False) -> None:
    await conn.execute("UPDATE app.approvals SET status=%s" + (", consumed_at=now()" if consumed else "") + " WHERE id=%s", (status, approval_id))


async def run_approvals(conn: AsyncConnection, run_id) -> list[dict]:
    return await (await _cur(conn).execute("SELECT * FROM app.approvals WHERE run_id=%s ORDER BY created_at", (run_id,))).fetchall()


def approval_out(a: dict) -> dict:
    return {"id": str(a["id"]), "patch_id": str(a["patch_id"]), "decision": a["decision"], "status": a["status"], "scope": a["scope"],
            "patch_hash": a["patch_hash"], "capsule_hash": a["capsule_hash"], "base_commit": a["base_commit"],
            "expires_at": iso(a["expires_at"]), "consumed_at": iso(a["consumed_at"]) if a["consumed_at"] else None,
            "artifact_revision_id": str(a["artifact_revision_id"])}


# ---------- apply ledger ----------

async def ledger_row(conn: AsyncConnection, patch_id) -> dict | None:
    return await (await _cur(conn).execute("SELECT * FROM app.apply_ledger WHERE patch_id=%s", (patch_id,))).fetchone()


async def ledger_intent(conn: AsyncConnection, patch: dict, approval_id, repo_path: str) -> dict:
    return await (await _cur(conn).execute(
        "INSERT INTO app.apply_ledger(patch_id, approval_id, run_id, repo_path, path, before_hash, after_hash, state) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,'intent') RETURNING *",
        (patch["id"], approval_id, patch["run_id"], repo_path, patch["path"], patch["before_hash"], patch["after_hash"]),
    )).fetchone()


async def ledger_set(conn: AsyncConnection, patch_id, state: str, detail: dict) -> None:
    await conn.execute("UPDATE app.apply_ledger SET state=%s, detail=%s, updated_at=now() WHERE patch_id=%s", (state, Jsonb(detail), patch_id))


def ledger_out(r: dict | None) -> dict | None:
    if r is None:
        return None
    return {"state": r["state"], "path": r["path"], "before_hash": r["before_hash"], "after_hash": r["after_hash"], "detail": r["detail"],
            "updated_at": iso(r["updated_at"])}
