"""API: change impact on a new base, scoped revalidation, and shared-source usage (feature C).

* GET  /runs/{id}/impact?target_snapshot_id=  (extension, read-only) — snapshot diff, per-node
  current-base validity with reasons, and what a revalidation would re-run.
* POST /runs/{id}/revalidations (contract, 202 Job) — records the assessment, marks live
  approvals stale when their base commit changed (never re-approves), and queues *only* the
  affected experiments again on the target base. Patches are shown as needing review; a patch
  for the new base comes from a new investigation (no automatic re-approval).
* GET  /runs/{id}/source-usage (extension) — which logical roles were actually given which
  source, shown as "의견 N개, 원본 1개"; read sharing and fresh executions are counted, not estimated.
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field

from agent_service.api.routes.experiments import (
    _hypotheses,
    build_baseline,
    runner_info,
    spec_hash,
)
from agent_service.api.routes.sources import IdemKey, _ctx, _uuid
from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.storage import experiments as XS
from agent_service.storage import patches as PS
from agent_service.storage import runs, store
from agent_service.storage import validity as VS

router = APIRouter()

ROLE = {"hypothesize": "조사자(가설)", "decide": "조사자(행동 선택)", "finalize": "조사자(진단)", "predict": "실험 계획자",
        "propose_edit": "수정자", "review": "검토자"}


class RevalidationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_snapshot_id: str
    expected_run_revision: int = Field(ge=0)


def _runner_id(request: Request) -> str | None:
    try:
        return runner_info(request).image_id
    except AgentServiceError:
        return None


async def _plan(conn, run_id: str, target: str, a: dict) -> list[dict]:
    """Experiments to run again on the target: affected (needs_review/unknown), finished, not already redone there."""
    exps = await XS.run_experiments(conn, run_id)
    redone = {(str(x["revalidates"]), str(x["target_snapshot_id"])) for x in exps if x["revalidates"]}
    plan = []
    for x in exps:
        n = a["nodes"].get(str(x["id"]))
        if (n and n["validity"] != "reusable" and str(x["target_snapshot_id"]) != target and x["status"] in ("completed", "failed")
                and (str(x["id"]), target) not in redone):
            plan.append({"experiment_id": str(x["id"]), "reason_codes": n["reason_codes"],
                         "arms": [a_["timezone"] for a_ in x["arms"]], "hypothesis_ids": [str(h) for h in x["hypothesis_ids"]]})
    return plan


@router.get("/runs/{run_id}/impact")
async def impact(run_id: str, request: Request, target_snapshot_id: str = Query(...)):
    ctx = _ctx(request)
    run_id, target = _uuid(run_id, "run_id"), _uuid(target_snapshot_id, "target_snapshot_id")
    async with ctx.app_pool.connection() as conn:
        a = await VS.assess(conn, run_id, target, _runner_id(request))
        a["rerun_plan"] = await _plan(conn, run_id, target, a)
        hy = {str(h["id"]): h for h in await runs.run_hypotheses(conn, run_id)}
        a["hypothesis_status"] = {h: v["status"] for h, v in hy.items()}   # past judgement, kept separate from current validity
        a["recorded"] = [VS.assessment_out(v) for v in await VS.recorded(conn, run_id) if str(v["target_snapshot_id"]) == target]
    return a


@router.post("/runs/{run_id}/revalidations", status_code=202)
async def revalidate(run_id: str, body: RevalidationCreate, request: Request, idem: IdemKey):
    ctx = _ctx(request)
    run_id, target = _uuid(run_id, "run_id"), _uuid(body.target_snapshot_id, "target_snapshot_id")
    req = {"target_snapshot_id": target, "expected_run_revision": body.expected_run_revision}
    scope = f"revalidate:{run_id}"
    info = runner_info(request)
    async with ctx.app_pool.connection() as conn:
        async with conn.transaction():
            prior = await store.receipt_lookup(conn, scope, idem, req)
            if prior:
                return JSONResponse(prior[1], status_code=prior[0])
            run = await runs.get_run(conn, run_id, for_update=True)
            if run["state_revision"] != body.expected_run_revision:
                raise AgentServiceError(Code.REVISION_MISMATCH, "실행 상태가 바뀌었습니다. 최신 상태를 다시 읽어 주세요.", http_status=409,
                                      details=[ErrorDetail("expected_run_revision", str(run["state_revision"]), str(body.expected_run_revision))])
            if run["status"] in ("queued", "running", "cancelling"):
                raise AgentServiceError(Code.REVISION_MISMATCH, "조사가 진행 중일 때는 재검증을 요청할 수 없습니다.", http_status=409,
                                      details=[ErrorDetail("run.status", "not active", run["status"])])
            if str(run["snapshot_id"]) == target:
                raise AgentServiceError(Code.VALIDATION_FAILED, "조사 기준과 같은 스냅샷입니다. 새 기준을 고르세요.", http_status=422,
                                      details=[ErrorDetail("target_snapshot_id", "different snapshot", target)])
            a = await VS.assess(conn, run_id, target, info.image_id)
            plan = await _plan(conn, run_id, target, a)
            await VS.record(conn, a)
            counts = {k: sum(1 for n in a["nodes"].values() if n["validity"] == k) for k in ("reusable", "needs_review", "unknown")}
            await runs.emit(conn, run_id, "validity.updated",
                            f"새 기준 {a['target_commit'][:10]} 평가: 유지 {counts['reusable']} · 재검토 {counts['needs_review']} · 판단 불가 {counts['unknown']} "
                            f"(바뀐 파일 {len(a['diff'])}개)", reason_code="validity_assessed",
                            changed_ids=[e for e, n in a["nodes"].items() if n["validity"] != "reusable"][:50])
            # approvals bound to the old base: never carried over
            for ap in await PS.run_approvals(conn, run_id):
                n = a["nodes"].get(str(ap["id"]))
                if ap["status"] == "approved" and n and n["validity"] != "reusable":
                    await PS.set_approval(conn, ap["id"], "stale")
                    patch = await PS.get_patch(conn, ap["patch_id"], for_update=True)
                    if patch["status"] == "approved":
                        await PS.update_patch(conn, patch["id"], status="stale")
                    await runs.emit(conn, run_id, "validity.updated", "기준 커밋이 바뀌어 원본 반영 승인이 만료됨 — 다시 확인 필요",
                                    entity_id=ap["id"], entity_kind="approval", reason_code="APPROVAL_STALE")
            created = []
            sources = await store.snapshot_sources(conn, target)
            for item in plan:
                old = await XS.get_experiment(conn, item["experiment_id"])
                ids = [str(h) for h in old["hypothesis_ids"]]
                hyps = await _hypotheses(conn, run_id, ids)
                baseline, arms, reasons = await build_baseline(conn, ctx.settings, ctx.blob_root, run, target, info)
                exp = await XS.insert_experiment(conn, run_id, old["hypothesis_ids"], baseline, arms, spec_hash(baseline, arms, ids), reasons, target,
                                                 [h["artifact_revision_id"] for h in hyps] + [s["artifact_revision_id"] for s in sources],
                                                 revalidates=old["id"])
                if old["predictions"]:   # predictions were recorded before the original runs; reused as the same prior
                    await XS.set_experiment(conn, exp["id"], predictions=old["predictions"])
                created.append(str(exp["id"]))
            job = await store.enqueue(conn, "revalidate", {"run_id": run_id, "target_snapshot_id": target, "experiment_ids": created}, run_id=run_id)
            await runs.update_run(conn, run_id)
            await runs.emit(conn, run_id, "run.phase_changed",
                            f"영향 범위 재검증 접수: 실험 {len(created)}개를 새 기준으로 다시 실행 (전체 재실행 아님)", reason_code="revalidation_queued")
            out = store.job_out(job)
            await store.receipt_store(conn, scope, idem, req, 202, out)
    return JSONResponse(out, status_code=202)


@router.get("/runs/{run_id}/source-usage")
async def source_usage(run_id: str, request: Request):
    ctx = _ctx(request)
    run_id = _uuid(run_id, "run_id")
    async with ctx.app_pool.connection() as conn:
        run = await runs.get_run(conn, run_id)
        cur = conn.cursor(row_factory=dict_row)
        calls = await (await cur.execute("SELECT call_key, purpose, provided_refs, is_fake FROM app.model_calls WHERE run_id=%s ORDER BY created_at", (run_id,))).fetchall()
        srcs = {str(s["id"]): s for s in await store.snapshot_sources(conn, run["snapshot_id"])}
        ev = await runs.run_evidence(conn, run_id)
        reads = await (await cur.execute(
            "SELECT count(*) FILTER (WHERE name='read_source') AS read_requests, count(*) AS tool_steps FROM app.tool_invocations WHERE run_id=%s",
            (run_id,))).fetchone()
        execs = await (await cur.execute(
            "SELECT count(*) FILTER (WHERE fresh_execution) AS fresh, count(*) FILTER (WHERE NOT fresh_execution) AS reused FROM app.test_executions WHERE run_id=%s",
            (run_id,))).fetchone()
    usage: dict[str, dict] = {}
    for c in calls:
        for ref in c["provided_refs"]:
            ref = str(ref)
            label = "실패 로그" if ref == str(run["log_artifact_id"]) else (srcs[ref]["path"] if ref in srcs else ref[:8])
            u = usage.setdefault(ref, {"ref": ref, "label": label, "kind": "log" if label == "실패 로그" else "source", "roles": [], "calls": 0})
            u["calls"] += 1
            role = ROLE.get(c["purpose"], c["purpose"])
            if role not in u["roles"]:
                u["roles"].append(role)
    by_source: dict[str, list[str]] = {}
    for e in ev:
        by_source.setdefault(str(e["source_version_id"]), []).append(e["alias"])
    groups = [{"source_id": sid, "path": srcs[sid]["path"] if sid in srcs else sid[:8], "evidence": aliases,
               "text": f"근거 {len(aliases)}개, 원본 1개"} for sid, aliases in by_source.items()]
    items = sorted(usage.values(), key=lambda u: -u["calls"])
    for u in items:
        u["text"] = f"의견 {len(u['roles'])}개, 원본 1개" if len(u["roles"]) > 1 else f"역할 {len(u['roles'])}개가 읽음"
    return {"sources": items, "evidence_groups": groups, "model_calls": len(calls),
            "counts": {"read_requests": reads["read_requests"], "tool_steps": reads["tool_steps"], "fresh_executions": execs["fresh"],
                       "reused_executions": execs["reused"]},
            "note": "같은 원본을 여러 역할이 읽어도 독립된 근거 수로 세지 않습니다. 절감률은 계산하지 않습니다."}
