"""storage: experiments, observations, comparisons, canvas layout and the graph projection."""

from __future__ import annotations

import uuid

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.storage import patches as PS
from agent_service.storage import runs


def _cur(conn: AsyncConnection):
    return conn.cursor(row_factory=dict_row)


async def insert_experiment(conn, run_id, hypothesis_ids: list, baseline: dict, arms: list[dict], spec_hash: str, clock_reasons: list[str],
                            target_snapshot_id, parents: list, revalidates=None) -> dict:
    eid = uuid.uuid4()
    rev = await runs.add_revision(conn, eid, "experiment", {"spec_hash": spec_hash, "baseline": baseline, "arms": arms,
                                                            "hypothesis_ids": [str(h) for h in hypothesis_ids]}, parents, True)
    return await (await _cur(conn).execute(
        "INSERT INTO app.experiments(id, run_id, hypothesis_ids, intervention, baseline, arms, repetitions_per_arm, spec_hash, clock_reasons, status, "
        "target_snapshot_id, revalidates, artifact_revision_id) VALUES (%s,%s,%s,'timezone',%s,%s,3,%s,%s,'queued',%s,%s,%s) RETURNING *",
        (eid, run_id, hypothesis_ids, Jsonb(baseline), Jsonb(arms), spec_hash, Jsonb(clock_reasons), target_snapshot_id, revalidates, rev["id"]),
    )).fetchone()


async def get_experiment(conn, experiment_id) -> dict:
    e = await (await _cur(conn).execute("SELECT * FROM app.experiments WHERE id=%s", (experiment_id,))).fetchone()
    if e is None:
        raise AgentServiceError(Code.NOT_FOUND, "실험이 없습니다.", http_status=404)
    return e


async def set_experiment(conn, experiment_id, **fields) -> None:
    cols = ", ".join(f"{k}=%s" for k in fields)
    vals = [Jsonb(v) if k in ("predictions", "clock_probe") else v for k, v in fields.items()]
    await conn.execute(f"UPDATE app.experiments SET {cols}, updated_at=now() WHERE id=%s", (*vals, experiment_id))


async def run_experiments(conn, run_id) -> list[dict]:
    return await (await _cur(conn).execute("SELECT * FROM app.experiments WHERE run_id=%s ORDER BY created_at", (run_id,))).fetchall()


def experiment_out(e: dict) -> dict:
    return {"id": str(e["id"]), "run_id": str(e["run_id"]), "hypothesis_ids": [str(h) for h in e["hypothesis_ids"]], "baseline": e["baseline"],
            "arms": e["arms"], "repetitions_per_arm": e["repetitions_per_arm"], "spec_hash": e["spec_hash"], "status": e["status"],
            "artifact_revision_id": str(e["artifact_revision_id"])}


async def insert_observation(conn, experiment: dict, arm: str, rep: int, execution: dict, res) -> dict:
    oid = uuid.uuid4()
    rev = await runs.add_revision(conn, oid, "observation", {"experiment_id": str(experiment["id"]), "arm": arm, "repetition": rep,
                                                             "manifest_hash": res.manifest_hash, "outcome": res.outcome, "exit_code": res.exit_code},
                                  [experiment["artifact_revision_id"]], True)
    return await (await _cur(conn).execute(
        "INSERT INTO app.observations(id, experiment_id, arm, repetition, execution_id, actual_manifest, exit_code, outcome, artifact_id, "
        "fresh_execution, reused_from, artifact_revision_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,true,NULL,%s) RETURNING *",
        (oid, experiment["id"], arm, rep, execution["id"], Jsonb(res.manifest), res.exit_code, res.outcome, execution["output_artifact_id"], rev["id"]),
    )).fetchone()


async def experiment_observations(conn, experiment_id) -> list[dict]:
    return await (await _cur(conn).execute(
        "SELECT o.*, x.executor FROM app.observations o JOIN app.test_executions x ON x.id = o.execution_id "
        "WHERE o.experiment_id=%s ORDER BY o.arm, o.repetition", (experiment_id,))).fetchall()


async def run_observations(conn, run_id) -> list[dict]:
    return await (await _cur(conn).execute(
        "SELECT o.*, x.executor FROM app.observations o JOIN app.experiments e ON e.id=o.experiment_id JOIN app.test_executions x ON x.id=o.execution_id "
        "WHERE e.run_id=%s ORDER BY o.created_at", (run_id,))).fetchall()


def observation_out(o: dict) -> dict:
    outcome = o["outcome"] if o["outcome"] in ("passed", "failed", "timeout", "resource_limit", "infrastructure_error") else "infrastructure_error"
    return {"id": str(o["id"]), "experiment_id": str(o["experiment_id"]), "arm": o["arm"], "repetition": o["repetition"],
            "actual_manifest": o["actual_manifest"], "exit_code": o["exit_code"], "outcome": outcome, "artifact_id": str(o["artifact_id"]),
            "fresh_execution": o["fresh_execution"], "reused_from": str(o["reused_from"]) if o["reused_from"] else None,
            "artifact_revision_id": str(o["artifact_revision_id"])}


async def insert_comparison(conn, experiment_id, r) -> dict:
    return await (await _cur(conn).execute(
        "INSERT INTO app.comparisons(experiment_id, comparability, reason_details, stable_repetitions, conclusion, hypothesis_id, pattern, verdicts) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (experiment_id, r.comparability, Jsonb(r.reasons), r.stable, r.conclusion, r.hypothesis_id, Jsonb(r.pattern), Jsonb(r.hypothesis_verdicts)),
    )).fetchone()


async def run_comparisons(conn, run_id) -> list[dict]:
    return await (await _cur(conn).execute(
        "SELECT c.* FROM app.comparisons c JOIN app.experiments e ON e.id=c.experiment_id WHERE e.run_id=%s ORDER BY c.created_at", (run_id,))).fetchall()


def comparison_out(c: dict) -> dict:
    return {"experiment_id": str(c["experiment_id"]), "comparability": c["comparability"], "reason_details": c["reason_details"],
            "stable_repetitions": c["stable_repetitions"], "conclusion": c["conclusion"],
            "hypothesis_id": str(c["hypothesis_id"]) if c["hypothesis_id"] else None}


async def revise_hypothesis(conn, hypothesis: dict, status: str, observation_revs: list) -> dict:
    """New revision (H-rN+1) reflecting observations; the old revision stays as it was (no cycles).
    The same entity's revisions are linked by revision number, not by a dependency edge: the new
    revision depends on what the old one depended on plus the observations."""
    old = await (await _cur(conn).execute("SELECT dependency_artifact_ids FROM app.artifact_revisions WHERE id=%s",
                                          (hypothesis["artifact_revision_id"],))).fetchone()
    rev = await runs.add_revision(conn, hypothesis["id"], "hypothesis",
                                  {"label": hypothesis["label"], "summary": hypothesis["summary"], "status": status,
                                   "previous_revision": str(hypothesis["artifact_revision_id"])},
                                  [*old["dependency_artifact_ids"], *observation_revs], True)
    await conn.execute("UPDATE app.hypotheses SET status=%s, artifact_revision_id=%s WHERE id=%s", (status, rev["id"], hypothesis["id"]))
    return rev


# ---------- canvas layout ----------

async def get_layout(conn, run_id) -> dict:
    row = await (await _cur(conn).execute("SELECT * FROM app.canvas_layouts WHERE run_id=%s", (run_id,))).fetchone()
    if row is None:
        return {"layout_revision": 0, "positions": [], "viewport": {"x": 0, "y": 0, "zoom": 1}}
    return {"layout_revision": row["layout_revision"], "positions": row["positions"], "viewport": row["viewport"]}


async def save_layout(conn, run_id, expected_revision: int, positions: list[dict], viewport: dict) -> dict:
    cur = await get_layout(conn, run_id)
    if cur["layout_revision"] != expected_revision:
        raise AgentServiceError(Code.REVISION_MISMATCH, "다른 화면에서 배치가 바뀌었습니다. 다시 불러와 주세요.", http_status=409,
                              details=[ErrorDetail("layout_revision", str(cur["layout_revision"]), str(expected_revision))])
    new = expected_revision + 1
    await conn.execute(
        "INSERT INTO app.canvas_layouts(run_id, layout_revision, positions, viewport) VALUES (%s,%s,%s,%s) "
        "ON CONFLICT (run_id) DO UPDATE SET layout_revision=EXCLUDED.layout_revision, positions=EXCLUDED.positions, viewport=EXCLUDED.viewport, updated_at=now()",
        (run_id, new, Jsonb(positions), Jsonb(viewport)))
    return {"layout_revision": new, "positions": positions, "viewport": viewport}


# ---------- graph projection (domain DB → canvas; never the other way) ----------

ROLE_OF = {"retrieve": "검색", "search": "검색", "read": "원본 조회"}


async def graph(conn, run_id, target_snapshot_id, validity: dict[str, str] | None = None) -> dict:
    run = await runs.get_run(conn, run_id)
    ev = await runs.run_evidence(conn, run_id)
    hy = await runs.run_hypotheses(conn, run_id)
    exps = await run_experiments(conn, run_id)
    obs = await run_observations(conn, run_id)
    comps = {str(c["experiment_id"]): c for c in await run_comparisons(conn, run_id)}
    patches = [p for p in await PS.run_patches(conn, run_id) if p["validation_capsule_hash"]]
    approvals = await PS.run_approvals(conn, run_id)
    validity = validity or {}
    nodes, edges = [], []

    def node(kind, entity, label, role, status_text, rev):
        nodes.append({"id": str(entity), "kind": kind, "entity_id": str(entity), "label": label[:160], "role": role,
                      "status_text": status_text[:100], "validity": validity.get(str(entity)), "artifact_revision_id": str(rev)})

    def edge(src, dst, kind):
        edges.append({"id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{src}>{dst}>{kind}")), "source": str(src), "target": str(dst), "kind": kind})

    for e in ev:
        node("evidence", e["id"], f"{e['alias']} {e['path']}:{e['start_line']}-{e['end_line']}", ROLE_OF.get(e["origin"], e["origin"]), "근거", e["artifact_revision_id"])
    status_ko = {"proposed": "제안됨", "supported": "지지됨", "refuted": "반증됨", "inconclusive": "판별 불가"}
    for h in hy:
        node("hypothesis", h["id"], f"{h['alias']} {h['label']}", "가설 역할", status_ko.get(h["status"], h["status"]), h["artifact_revision_id"])
        for eid in h["evidence_ids"]:
            edge(eid, h["id"], "supports")
    for x in exps:
        c = comps.get(str(x["id"]))
        st = {"queued": "대기", "running": "실행 중", "completed": "완료", "failed": "실패", "cancelled": "취소", "planned": "계획"}[x["status"]]
        if c:
            st = {"comparable": "비교 가능", "incomparable": "비교 불가", "unknown": "판단 불가(조건 미확인)"}[c["comparability"]]
        tzs = " vs ".join(a["timezone"] for a in x["arms"])
        node("experiment", x["id"], f"시간대 비교 {tzs}" + (" (재검증)" if x["revalidates"] else ""), "실험 실행", st, x["artifact_revision_id"])
        for h in x["hypothesis_ids"]:
            edge(h, x["id"], "tested_by")
    for o in obs:
        tz = (o["actual_manifest"] or {}).get("timezone", "?")
        node("observation", o["id"], f"{tz} #{o['repetition']} {o['outcome']}", "격리 실행" + (" (가짜)" if o["executor"] == "fake" else ""),
             "새 실행" if o["fresh_execution"] else "재사용", o["artifact_revision_id"])
        edge(o["experiment_id"], o["id"], "derived_from")
    for x in exps:
        c = comps.get(str(x["id"]))
        if not c or c["comparability"] != "comparable":
            continue  # blocked comparisons never draw support/refute edges
        if x["revalidates"]:
            continue  # a new-base re-validation does not judge the original-base hypotheses (see comparison_job)
        for hid, verdict in (c["verdicts"] or {}).items():
            if verdict in ("supported", "refuted"):
                for o in obs:
                    if str(o["experiment_id"]) == str(x["id"]):
                        edge(o["id"], hid, "supports" if verdict == "supported" else "refutes")
    pstat = {"validated_waiting_review": "검증 통과", "validation_failed": "검증 실패", "approved": "승인됨", "rejected": "거절됨",
             "stale": "승인 만료", "applied": "반영됨", "reconciliation_required": "확인 필요", "proposed": "제안됨"}
    for p in patches:
        node("patch", p["id"], f"P{p['candidate']} {p['path']}", "수정 역할", pstat[p["status"]], p["artifact_revision_id"])
    # derived_from: patch ← the hypothesis revision it was built on (recorded dependency, not the drawing)
    revs = {r["id"]: r for r in await runs.run_revisions(conn, run_id)}
    hyp_by_rev = {}
    for h in hy:
        for r in revs.values():
            if r["entity_id"] == h["id"]:
                hyp_by_rev[r["id"]] = h["id"]
    for p in patches:
        for dep in revs.get(p["artifact_revision_id"], {}).get("dependency_artifact_ids", []):
            if dep in hyp_by_rev:
                edge(hyp_by_rev[dep], p["id"], "derived_from")
    for a in approvals:
        astat = {"approved": "승인", "rejected": "거절", "stale": "만료", "consumed": "반영에 사용됨"}[a["status"]]
        node("approval", a["id"], f"{'승인' if a['decision'] == 'approve' else '거절'} · 범위 작업 트리", "사람", astat, a["artifact_revision_id"])
        edge(a["patch_id"], a["id"], "authorized_by")
    layout = await get_layout(conn, run_id)
    return {"run_id": str(run_id), "state_revision": run["state_revision"], "target_snapshot_id": str(target_snapshot_id),
            "nodes": nodes, "edges": edges, "layout": layout}
