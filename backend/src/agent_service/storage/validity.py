"""storage: snapshot diff, current-base validity (computed from recorded revisions), recorded assessments."""

from __future__ import annotations

import uuid

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from agent_service.domain import validity as V
from agent_service.storage import runs, store


def _cur(conn: AsyncConnection):
    return conn.cursor(row_factory=dict_row)


async def snapshot_diff(conn, from_snapshot, to_snapshot) -> list[dict]:
    old = {s["logical_key"].split(":", 1)[1]: s for s in await store.snapshot_sources(conn, from_snapshot)}
    new = {s["logical_key"].split(":", 1)[1]: s for s in await store.snapshot_sources(conn, to_snapshot)}
    out = []
    for path in sorted(set(old) | set(new)):
        o, n = old.get(path), new.get(path)
        if o and n and o["content_hash"] == n["content_hash"]:
            continue
        out.append({"path": path, "change": "modified" if o and n else ("removed" if o else "added"),
                    "old_source_id": str(o["id"]) if o else None, "new_source_id": str(n["id"]) if n else None,
                    "old_revision_id": str(o["artifact_revision_id"]) if o else None})
    return out


async def _reachable(conn, run_id) -> list[dict]:
    revs = {r["id"]: r for r in await runs.run_revisions(conn, run_id)}
    frontier = {d for r in revs.values() for d in r["dependency_artifact_ids"]} - set(revs)
    while frontier:
        rows = await (await _cur(conn).execute("SELECT * FROM app.artifact_revisions WHERE id = ANY(%s)", (list(frontier),))).fetchall()
        for r in rows:
            revs[r["id"]] = r
        frontier = {d for r in rows for d in r["dependency_artifact_ids"]} - set(revs)
    return list(revs.values())


async def current_revisions(conn, run_id) -> dict[str, tuple[str, str]]:
    """entity_id → (current revision id, node kind) for every canvas node kind."""
    q = [("evidence", "SELECT id, artifact_revision_id FROM app.evidence WHERE run_id=%s"),
         ("hypothesis", "SELECT id, artifact_revision_id FROM app.hypotheses WHERE run_id=%s"),
         ("experiment", "SELECT id, artifact_revision_id FROM app.experiments WHERE run_id=%s"),
         ("observation", "SELECT o.id, o.artifact_revision_id FROM app.observations o JOIN app.experiments x ON x.id=o.experiment_id WHERE x.run_id=%s"),
         ("patch", "SELECT id, artifact_revision_id FROM app.patches WHERE run_id=%s AND validation_capsule_hash IS NOT NULL"),
         ("approval", "SELECT id, artifact_revision_id FROM app.approvals WHERE run_id=%s")]
    out = {}
    for kind, sql in q:
        for r in await (await _cur(conn).execute(sql, (run_id,))).fetchall():
            out[str(r["id"])] = (str(r["artifact_revision_id"]), kind)
    return out


async def assess(conn, run_id, target_snapshot_id, runner_image_id: str | None) -> dict:
    run = await runs.get_run(conn, run_id)
    base = await store.get_snapshot(conn, run["snapshot_id"])
    target = await store.get_snapshot(conn, target_snapshot_id)
    if target["repository_id"] != base["repository_id"]:
        from agent_service.core.errors import AgentServiceError, Code, ErrorDetail

        raise AgentServiceError(Code.VALIDATION_FAILED, "같은 저장소의 스냅샷만 비교할 수 있습니다.", http_status=422,
                              details=[ErrorDetail("target_snapshot_id", "snapshot of the same repository", str(target_snapshot_id))])
    diff = await snapshot_diff(conn, run["snapshot_id"], target_snapshot_id)
    changed = {d["old_revision_id"]: d["old_source_id"] for d in diff if d["old_revision_id"]}
    exps = await (await _cur(conn).execute("SELECT baseline FROM app.experiments WHERE run_id=%s", (run_id,))).fetchall()
    runner_changed = bool(runner_image_id) and any(e["baseline"].get("runner_image_digest") != runner_image_id for e in exps)
    revs = [V.Rev(str(r["id"]), str(r["entity_id"]), r["artifact_kind"], r["created_seq"], tuple(str(d) for d in r["dependency_artifact_ids"]),
                  r["dependencies_complete"]) for r in await _reachable(conn, run_id)]
    cur = await current_revisions(conn, run_id)
    commit_changed = target["commit"] != base["commit"]
    j = V.assess(revs, {e: rv for e, (rv, _) in cur.items()}, V.Change(changed, commit_changed, runner_changed))
    # experiments already run on the target base (revalidations) are judged by that run, not the old base
    on_target = await (await _cur(conn).execute(
        "SELECT x.id AS xid, o.id AS oid FROM app.experiments x LEFT JOIN app.observations o ON o.experiment_id=x.id "
        "WHERE x.run_id=%s AND x.target_snapshot_id=%s AND x.target_snapshot_id <> %s", (run_id, target_snapshot_id, run["snapshot_id"]))).fetchall()
    for r in on_target:
        for e in (r["xid"], r["oid"]):
            if e is not None and str(e) in j:
                j[str(e)] = V.Judgement("needs_review" if runner_changed else "reusable", ["RUN_ON_TARGET"] + (["RUNNER_IMAGE_CHANGED"] if runner_changed else []))
    added = [d for d in diff if d["change"] == "added"]
    if added:   # files the run never saw: anything that ran the whole tree cannot be called reusable
        for e, (_, kind) in cur.items():
            if kind in ("experiment", "observation", "patch") and j[e].validity == "reusable":
                j[e].raise_to("unknown", "NEW_FILES_IN_TARGET")
    return {"run_id": str(run_id), "base_snapshot_id": str(run["snapshot_id"]), "target_snapshot_id": str(target_snapshot_id),
            "base_commit": base["commit"], "target_commit": target["commit"], "diff": diff, "runner_changed": runner_changed,
            "nodes": {e: {"kind": cur[e][1], "validity": v.validity, "reason_codes": v.reasons, "changed_source_ids": v.changed_sources}
                      for e, v in j.items()}}


async def latest_validity(conn, run_id, target_snapshot_id, runner_image_id: str | None = None) -> dict[str, str]:
    run = await runs.get_run(conn, run_id)
    if str(run["snapshot_id"]) == str(target_snapshot_id):
        return {}
    a = await assess(conn, run_id, target_snapshot_id, runner_image_id)
    return {e: n["validity"] for e, n in a["nodes"].items()}


async def record(conn, assessment: dict) -> uuid.UUID:
    batch = uuid.uuid4()
    for e, n in assessment["nodes"].items():
        await conn.execute(
            "INSERT INTO app.validity_assessments(id, batch_id, run_id, target_snapshot_id, node_id, node_kind, validity, reason_codes, changed_source_ids) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (uuid.uuid4(), batch, assessment["run_id"], assessment["target_snapshot_id"], e, n["kind"], n["validity"], n["reason_codes"],
             n["changed_source_ids"]))
    return batch


async def recorded(conn, run_id) -> list[dict]:
    return await (await _cur(conn).execute("SELECT * FROM app.validity_assessments WHERE run_id=%s ORDER BY created_at, node_kind", (run_id,))).fetchall()


def assessment_out(v: dict) -> dict:
    return {"id": str(v["id"]), "run_id": str(v["run_id"]), "target_snapshot_id": str(v["target_snapshot_id"]), "node_id": str(v["node_id"]),
            "validity": v["validity"], "reason_codes": list(v["reason_codes"]), "changed_source_ids": [str(x) for x in v["changed_source_ids"]]}
