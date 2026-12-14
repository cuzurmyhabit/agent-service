"""Run persistence: runs, events, run artifacts, evidence, hypotheses, step ledger.

* Event seq comes from the run's counter row (`app.runs.event_seq`) locked by UPDATE in the
  same transaction as the domain change it reports+1).
* ArtifactRevision parents must already exist and be older than the child (no self/future/cycle).
* The step ledger row is written in the same transaction as the rows a step produced, so a
  replayed graph node can return the stored result instead of executing again.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.core.hashing import canonical_hash, sha256_hex
from agent_service.storage.store import iso

TERMINAL = ("completed", "inconclusive", "cancelled", "failed")
EVENT_TYPES = {"run.started", "run.phase_changed", "evidence.added", "hypothesis.updated", "experiment.completed", "comparison.blocked",
               "validity.updated", "approval.required", "patch.applied", "run.finished", "snapshot_required"}


def _cur(conn: AsyncConnection):
    return conn.cursor(row_factory=dict_row)


# ---------- runs ----------

async def insert_artifact(conn: AsyncConnection, run_id, kind: str, text: str, truncated: bool = False) -> dict:
    return await (await _cur(conn).execute(
        "INSERT INTO app.run_artifacts(id, run_id, kind, text, truncated, content_hash) VALUES (%s,%s,%s,%s,%s,%s) RETURNING *",
        (uuid.uuid4(), run_id, kind, text, truncated, sha256_hex(text.encode())),
    )).fetchone()


async def get_artifact(conn: AsyncConnection, artifact_id: str) -> dict:
    a = await (await _cur(conn).execute("SELECT * FROM app.run_artifacts WHERE id=%s", (artifact_id,))).fetchone()
    if a is None:
        raise AgentServiceError(Code.NOT_FOUND, "자료가 없습니다.", http_status=404)
    return a


def artifact_out(a: dict) -> dict:
    return {"id": str(a["id"]), "kind": a["kind"], "text": a["text"], "truncated": a["truncated"]}


async def insert_run(conn: AsyncConnection, snapshot_id: str, log_text: str, test_profile_id: str, test_ids: list[str]) -> dict:
    """Caller holds the transaction. The failure log is an immutable run artifact with its own revision."""
    run_id = uuid.uuid4()
    log = await insert_artifact(conn, None, "log", log_text)
    await conn.execute("UPDATE app.run_artifacts SET run_id=%s WHERE id=%s", (run_id, log["id"]))
    # The log is an input source for every model call: revision kind 'source', entity = artifact id.
    await add_revision(conn, log["id"], "source", {"kind": "log", "content_hash": log["content_hash"]}, [], True)
    run = await (await _cur(conn).execute(
        "INSERT INTO app.runs(id, snapshot_id, log_artifact_id, test_profile_id, test_ids, thread_id) VALUES (%s,%s,%s,%s,%s,%s) RETURNING *",
        (run_id, snapshot_id, log["id"], test_profile_id, test_ids, f"run:{run_id}"),
    )).fetchone()
    return run


async def get_run(conn: AsyncConnection, run_id, for_update: bool = False) -> dict:
    r = await (await _cur(conn).execute("SELECT * FROM app.runs WHERE id=%s" + (" FOR UPDATE" if for_update else ""), (run_id,))).fetchone()
    if r is None:
        raise AgentServiceError(Code.NOT_FOUND, "조사 실행이 없습니다.", http_status=404)
    return r


async def is_settled(conn: AsyncConnection, run_id) -> bool:
    """The run ended and no experiment or revalidation job is waiting or running for it."""
    r = await (await _cur(conn).execute(
        "SELECT r.status = ANY(%s) AND NOT EXISTS (SELECT 1 FROM app.jobs j WHERE j.run_id=r.id AND j.status IN ('queued','running')) AS done "
        "FROM app.runs r WHERE r.id=%s", (list(TERMINAL), run_id))).fetchone()
    return r is None or r["done"]


async def list_runs(conn: AsyncConnection, limit: int = 50) -> list[dict]:
    return await (await _cur(conn).execute("SELECT * FROM app.runs ORDER BY created_at DESC LIMIT %s", (limit,))).fetchall()


async def update_run(conn: AsyncConnection, run_id, **fields: Any) -> dict:
    """Operational update; bumps state_revision. Caller holds the transaction."""
    cols = "".join(f"{k}=%s, " for k in fields)
    vals = [Jsonb(v) if k == "error" and v is not None else v for k, v in fields.items()]
    return await (await _cur(conn).execute(
        f"UPDATE app.runs SET {cols}state_revision=state_revision+1, updated_at=now() WHERE id=%s RETURNING *", (*vals, run_id)
    )).fetchone()


def run_out(r: dict) -> dict:
    return {
        "id": str(r["id"]), "snapshot_id": str(r["snapshot_id"]), "status": r["status"], "phase": r["phase"],
        "state_revision": r["state_revision"], "created_at": iso(r["created_at"]), "updated_at": iso(r["updated_at"]),
        "report_text": r["report_text"], "error": r["error"],
    }


# ---------- events ----------

async def emit(conn: AsyncConnection, run_id, type_: str, message: str, *, entity_id=None, entity_kind: str | None = None,
               reason_code: str | None = None, changed_ids: list | None = None, entity_refs: list | None = None) -> dict:
    """Assign the next seq under the run counter row lock and insert the event (same transaction as caller)."""
    if type_ not in EVENT_TYPES:
        raise ValueError(type_)
    row = await (await _cur(conn).execute(
        "UPDATE app.runs SET event_seq=event_seq+1 WHERE id=%s RETURNING event_seq, state_revision", (run_id,)
    )).fetchone()
    seq, rev = row["event_seq"], row["state_revision"]
    payload = {"message": message, "entity_id": str(entity_id) if entity_id else None, "entity_kind": entity_kind,
               "reason_code": reason_code, "changed_ids": [str(x) for x in (changed_ids or [])]}
    refs = [x for x in (entity_refs or ([entity_id] if entity_id else []))]
    return await (await _cur(conn).execute(
        "INSERT INTO app.run_events(run_id, seq, event_id, type, state_revision, entity_refs, payload) VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (run_id, seq, f"{run_id}:{seq}", type_, rev, refs, Jsonb(payload)),
    )).fetchone()


async def events_after(conn: AsyncConnection, run_id, after: int, limit: int = 200) -> list[dict]:
    return await (await _cur(conn).execute(
        "SELECT * FROM app.run_events WHERE run_id=%s AND seq>%s ORDER BY seq LIMIT %s", (run_id, after, limit)
    )).fetchall()


def event_out(e: dict) -> dict:
    return {"event_id": e["event_id"], "run_id": str(e["run_id"]), "seq": e["seq"], "state_revision": e["state_revision"],
            "type": e["type"], "timestamp": iso(e["created_at"]), "entity_refs": [str(x) for x in e["entity_refs"]], "payload": e["payload"]}


# ---------- artifact revisions ----------

async def add_revision(conn: AsyncConnection, entity_id, kind: str, content: dict, parents: list, complete: bool) -> dict:
    """Insert an immutable ArtifactRevision. Parents must exist and be strictly older (VALID-06)."""
    parents = list(dict.fromkeys(parents))
    if entity_id in parents:
        raise AgentServiceError(Code.VALIDATION_FAILED, "자기 자신을 의존할 수 없습니다.", http_status=422)
    if parents:
        rows = await (await _cur(conn).execute(
            "SELECT id, entity_id FROM app.artifact_revisions WHERE id = ANY(%s)", (parents,)
        )).fetchall()
        if len(rows) != len(parents):
            raise AgentServiceError(Code.VALIDATION_FAILED, "없는 자료 버전에 의존할 수 없습니다.", http_status=422,
                                  details=[ErrorDetail("dependency_artifact_ids", "existing revisions", str(len(parents) - len(rows)) + " missing")])
        if any(r["entity_id"] == entity_id for r in rows):
            raise AgentServiceError(Code.VALIDATION_FAILED, "같은 자료의 버전에 의존할 수 없습니다.", http_status=422)
    prev = await (await _cur(conn).execute(
        "SELECT coalesce(max(revision),0) AS n FROM app.artifact_revisions WHERE entity_id=%s", (entity_id,)
    )).fetchone()
    # created_seq comes from a sequence at insert time, so every existing parent is older by construction.
    return await (await _cur(conn).execute(
        "INSERT INTO app.artifact_revisions(id, entity_id, artifact_kind, revision, content_hash, dependency_artifact_ids, dependencies_complete, content) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (uuid.uuid4(), entity_id, kind, prev["n"] + 1, canonical_hash(content), parents, complete, Jsonb(content)),
    )).fetchone()


def revision_out(r: dict) -> dict:
    return {"id": str(r["id"]), "entity_id": str(r["entity_id"]), "artifact_kind": r["artifact_kind"], "revision": r["revision"],
            "created_seq": r["created_seq"], "content_hash": r["content_hash"],
            "dependency_artifact_ids": [str(x) for x in r["dependency_artifact_ids"]], "dependencies_complete": r["dependencies_complete"]}


# ---------- evidence & hypotheses ----------

ALWAYS_SHOWN_LINES = 18   # prompt_context.LEVELS: excerpts up to this length are shown whole in an ordinary prompt


async def insert_evidence(conn: AsyncConnection, run_id, source: dict, start: int, end: int, excerpt: str, origin: str) -> tuple[dict, bool]:
    """Returns (evidence, created). The same range in one run is one evidence. So is a part of a short one: reading it
    again is not progress. A long excerpt may be cut in the prompt, so a part of that one stays new."""
    existing = await (await _cur(conn).execute(
        "SELECT * FROM app.evidence WHERE run_id=%s AND source_version_id=%s AND start_line<=%s AND end_line>=%s "
        "AND (end_line - start_line < %s OR (start_line=%s AND end_line=%s)) ORDER BY end_line - start_line, length(alias), alias LIMIT 1",
        (run_id, source["id"], start, end, ALWAYS_SHOWN_LINES, start, end),
    )).fetchone()
    if existing:
        return existing, False
    n = (await (await _cur(conn).execute("SELECT count(*) AS n FROM app.evidence WHERE run_id=%s", (run_id,))).fetchone())["n"]
    eid = uuid.uuid4()
    content = {"source_version_id": str(source["id"]), "content_hash": source["content_hash"], "start_line": start, "end_line": end,
               "excerpt_hash": sha256_hex(excerpt.encode())}
    rev = await add_revision(conn, eid, "evidence", content, [source["artifact_revision_id"]], True)
    ev = await (await _cur(conn).execute(
        "INSERT INTO app.evidence(id, run_id, alias, source_version_id, start_line, end_line, excerpt, origin, artifact_revision_id) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (eid, run_id, f"E{n + 1}", source["id"], start, end, excerpt, origin, rev["id"]),
    )).fetchone()
    return ev, True


async def run_evidence(conn: AsyncConnection, run_id) -> list[dict]:
    return await (await _cur(conn).execute(
        "SELECT e.*, s.path, s.kind AS source_kind, s.line_count FROM app.evidence e JOIN app.source_versions s ON s.id=e.source_version_id "
        "WHERE e.run_id=%s ORDER BY length(e.alias), e.alias", (run_id,)
    )).fetchall()


def evidence_out(e: dict) -> dict:
    return {"id": str(e["id"]), "run_id": str(e["run_id"]), "source_version_id": str(e["source_version_id"]), "start_line": e["start_line"],
            "end_line": e["end_line"], "excerpt": e["excerpt"], "observed_at": iso(e["observed_at"]), "artifact_revision_id": str(e["artifact_revision_id"])}


async def insert_hypothesis(conn: AsyncConnection, run_id, alias: str, h: dict, evidence_ids: list, parents: list) -> dict:
    hid = uuid.uuid4()
    content = {"label": h["label"], "summary": h["summary"], "expected_observation": h["expected_observation"],
               "evidence_ids": [str(x) for x in evidence_ids], "status": "proposed"}
    rev = await add_revision(conn, hid, "hypothesis", content, parents, True)
    return await (await _cur(conn).execute(
        "INSERT INTO app.hypotheses(id, run_id, alias, label, summary, status, evidence_ids, expected_observation, artifact_revision_id) "
        "VALUES (%s,%s,%s,%s,%s,'proposed',%s,%s,%s) RETURNING *",
        (hid, run_id, alias, h["label"], h["summary"], evidence_ids, h["expected_observation"], rev["id"]),
    )).fetchone()


async def run_hypotheses(conn: AsyncConnection, run_id) -> list[dict]:
    return await (await _cur(conn).execute("SELECT * FROM app.hypotheses WHERE run_id=%s ORDER BY length(alias), alias", (run_id,))).fetchall()


def hypothesis_out(h: dict) -> dict:
    return {"id": str(h["id"]), "run_id": str(h["run_id"]), "label": h["label"], "summary": h["summary"], "status": h["status"],
            "evidence_ids": [str(x) for x in h["evidence_ids"]], "expected_observation": h["expected_observation"],
            "artifact_revision_id": str(h["artifact_revision_id"])}


async def run_revisions(conn: AsyncConnection, run_id) -> list[dict]:
    return await (await _cur(conn).execute(
        "SELECT ar.* FROM app.artifact_revisions ar WHERE ar.entity_id IN ("
        "  SELECT id FROM app.evidence WHERE run_id=%s UNION SELECT id FROM app.hypotheses WHERE run_id=%s"
        "  UNION SELECT log_artifact_id FROM app.runs WHERE id=%s UNION SELECT id FROM app.patches WHERE run_id=%s"
        "  UNION SELECT id FROM app.approvals WHERE run_id=%s UNION SELECT id FROM app.experiments WHERE run_id=%s"
        "  UNION SELECT o.id FROM app.observations o JOIN app.experiments x ON x.id=o.experiment_id WHERE x.run_id=%s"
        ") ORDER BY ar.created_seq", (run_id,) * 7
    )).fetchall()


# ---------- step ledger & model call records ----------

async def ledger_get(conn: AsyncConnection, run_id, call_key: str) -> dict | None:
    r = await (await _cur(conn).execute(
        "SELECT result FROM app.tool_invocations WHERE run_id=%s AND call_key=%s", (run_id, call_key)
    )).fetchone()
    return r["result"] if r else None


async def ledger_put(conn: AsyncConnection, run_id, call_key: str, kind: str, name: str, request: Any, result: dict) -> None:
    await conn.execute(
        "INSERT INTO app.tool_invocations(run_id, call_key, kind, name, request_hash, result) VALUES (%s,%s,%s,%s,%s,%s)",
        (run_id, call_key, kind, name, canonical_hash(request), Jsonb(result)),
    )


EV_LINE = re.compile(r"^(E\d+) \S+:\d+-\d+$", re.M)
FILE_LINE = re.compile(r"^\[S\d+\] (\S+) \(전체", re.M)
LOG_MARK = ("## 실패 로그", "[실패 로그 요약]")


async def provided_refs(conn: AsyncConnection, run_id, messages: list[dict] | None) -> list:
    """What this call was actually given (feature C): the log artifact and the SourceVersions behind
    the evidence/file blocks rendered into the prompt — parsed from the messages, not from citations."""
    if not messages:
        return []
    text = "\n".join(m.get("content", "") for m in messages if m.get("role") == "user")
    run = await get_run(conn, run_id)
    refs: list = []
    if any(k in text for k in LOG_MARK):
        refs.append(run["log_artifact_id"])
    aliases = set(EV_LINE.findall(text))
    if aliases:
        rows = await (await _cur(conn).execute("SELECT alias, source_version_id FROM app.evidence WHERE run_id=%s", (run_id,))).fetchall()
        refs += [r["source_version_id"] for r in rows if r["alias"] in aliases]
    paths = set(FILE_LINE.findall(text))
    if paths:
        rows = await (await _cur(conn).execute("SELECT id, path FROM app.source_versions WHERE snapshot_id=%s", (run["snapshot_id"],))).fetchall()
        refs += [r["id"] for r in rows if r["path"] in paths]
    return list(dict.fromkeys(refs))


async def record_model_call(conn: AsyncConnection, run_id, call_key: str, purpose: str, outcome, counted: int | None, meta: dict | None,
                            duration_ms: int, messages: list[dict] | None = None) -> None:
    meta = meta or {}
    refs = await provided_refs(conn, run_id, messages)
    await conn.execute(
        "INSERT INTO app.model_calls(id, run_id, call_key, purpose, model_id, is_fake, attempts, valid, errors, counted_input_tokens, "
        "prompt_eval_count, eval_count, duration_ms, provided_refs) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (uuid.uuid4(), run_id, call_key, purpose, outcome.model_id, outcome.is_fake, outcome.attempts, outcome.value is not None,
         Jsonb(outcome.errors), counted, meta.get("prompt_eval_count"), meta.get("eval_count"), duration_ms, refs),
    )


async def run_detail(conn: AsyncConnection, run_id) -> dict:
    from agent_service.storage import experiments as XS
    from agent_service.storage import patches as PS
    from agent_service.storage import validity as VS

    run = await get_run(conn, run_id)
    return {
        "run": run_out(run),
        "evidence": [evidence_out(e) for e in await run_evidence(conn, run_id)],
        "hypotheses": [hypothesis_out(h) for h in await run_hypotheses(conn, run_id)],
        "experiments": [XS.experiment_out(x) for x in await XS.run_experiments(conn, run_id)],
        "observations": [XS.observation_out(o) for o in await XS.run_observations(conn, run_id)],
        "comparisons": [XS.comparison_out(c) for c in await XS.run_comparisons(conn, run_id)],
        "patches": [PS.patch_out(p) for p in await PS.run_patches(conn, run_id) if p["validation_capsule_hash"]],
        "approvals": [PS.approval_out(a) for a in await PS.run_approvals(conn, run_id)],
        "validity_assessments": [VS.assessment_out(v) for v in await VS.recorded(conn, run_id)],
        "artifact_revisions": [revision_out(r) for r in await run_revisions(conn, run_id)],
    }
