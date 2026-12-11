"""API: runs (investigations), events (SSE), cancel, resume, artifacts.

* POST /runs checks the model and the snapshot index *before* creating a run,
  then creates the run, its log artifact, a run.queued state and an investigate job in one
  transaction together with the idempotency receipt.
* Events are persisted with per-run seq; SSE replays after Last-Event-ID / ?after= and
  never cancels work when the browser disconnects.
* GET /runs (list) is a read-only extension.
"""

from __future__ import annotations

import asyncio
import json
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from agent_service.api.routes.sources import IdemKey, _ctx, _uuid
from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.core.text import is_node_id
from agent_service.storage import runs, store
from agent_service.system.health import model_status

router = APIRouter()
SSE_POLL_SECONDS = 0.5
SSE_PING_SECONDS = 15.0


class FailureInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot_id: str
    log_text: str = Field(min_length=1, max_length=65536)
    test_profile_id: str = Field(pattern=r"^pytest_sample_v1$")
    test_ids: list[Annotated[str, Field(min_length=1, max_length=240)]] = Field(max_length=20)


class RevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_run_revision: int = Field(ge=0)


class ResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_run_revision: int = Field(ge=0)
    input_text: str = Field(min_length=1, max_length=8192)


def default_model_gate(settings) -> None:
    """Refuse to create a run when the local model is not locked/installed/reachable (no auto pull)."""
    st = model_status(settings)
    if not st.locked:
        raise AgentServiceError(Code.MODEL_NOT_LOCKED, "모델 잠금이 확정되지 않았습니다. make setup-models가 필요합니다.", http_status=503)
    if not st.ready:
        code = Code.MODEL_DIGEST_MISMATCH if any("DIGEST" in i for i in st.issues) else (
            Code.MODEL_MISSING if any("미설치" in i for i in st.issues) else Code.MODEL_UNAVAILABLE)
        raise AgentServiceError(code, "로컬 모델이 준비되지 않았습니다.", retryable=code == Code.MODEL_UNAVAILABLE, http_status=503,
                              details=[ErrorDetail("model", "ready", i) for i in st.issues[:3]])


@router.post("/runs", status_code=202)
async def create_run(body: FailureInput, request: Request, idem: IdemKey):
    ctx = _ctx(request)
    snapshot_id = _uuid(body.snapshot_id, "snapshot_id")
    req = body.model_dump() | {"snapshot_id": snapshot_id}
    async with ctx.app_pool.connection() as conn:
        prior = await store.receipt_lookup(conn, "runs", idem, req)
    if prior:
        return JSONResponse(prior[1], status_code=prior[0])
    gate = getattr(request.app.state, "model_gate", default_model_gate)
    await run_in_threadpool(gate, ctx.settings)
    async with ctx.app_pool.connection() as conn:
        async with conn.transaction():
            prior = await store.receipt_lookup(conn, "runs", idem, req)
            if prior:
                return JSONResponse(prior[1], status_code=prior[0])
            snap = await store.get_snapshot(conn, snapshot_id)
            if snap["index_status"] != "ready":
                raise AgentServiceError(Code.VALIDATION_FAILED, "스냅샷 색인이 준비되지 않았습니다.", http_status=422,
                                      details=[ErrorDetail("snapshot.index_status", "ready", snap["index_status"])])
            tests = {s["path"] for s in await store.snapshot_sources(conn, snapshot_id) if s["kind"] == "test"}
            for t in body.test_ids:
                if not is_node_id(t) or t.split("::", 1)[0] not in tests:
                    raise AgentServiceError(Code.VALIDATION_FAILED, "스냅샷에 없는 테스트 ID입니다.", http_status=422,
                                          details=[ErrorDetail("test_ids", "path::name of a test file in the snapshot", t[:120])])
            run = await runs.insert_run(conn, snapshot_id, body.log_text, body.test_profile_id, list(dict.fromkeys(body.test_ids)))
            await store.enqueue(conn, "investigate", {"run_id": str(run["id"])}, run_id=run["id"])
            out = runs.run_out(run)
            await store.receipt_store(conn, "runs", idem, req, 202, out)
    return JSONResponse(out, status_code=202)


@router.get("/runs")
async def list_runs(request: Request):
    """Read-only extension: recent runs with the model that produced them (fake is labelled)."""
    ctx = _ctx(request)
    async with ctx.app_pool.connection() as conn:
        rows = await runs.list_runs(conn)
        latest = {str(r[0]): r[1] for r in await (await conn.execute(
            "SELECT DISTINCT ON (run_id) run_id, status FROM app.patches ORDER BY run_id, candidate DESC")).fetchall()}
    return [runs.run_out(r) | {"model_id": r["model_id"], "model_is_fake": r["model_is_fake"], "pending_question": r["pending_question"],
                               "patch_status": latest.get(str(r["id"]))} for r in rows]


@router.get("/runs/{run_id}")
async def get_run(run_id: str, request: Request):
    ctx = _ctx(request)
    async with ctx.app_pool.connection() as conn:
        return await runs.run_detail(conn, _uuid(run_id, "run_id"))


async def _command(request: Request, run_id: str, idem: str, scope: str, req: dict, fn):
    ctx = _ctx(request)
    async with ctx.app_pool.connection() as conn:
        async with conn.transaction():
            prior = await store.receipt_lookup(conn, scope, idem, req)
            if prior:
                return JSONResponse(prior[1], status_code=prior[0])
            run = await runs.get_run(conn, run_id, for_update=True)
            if run["state_revision"] != req["expected_run_revision"]:
                raise AgentServiceError(Code.REVISION_MISMATCH, "실행 상태가 바뀌었습니다. 최신 상태를 다시 읽어 주세요.", http_status=409,
                                      details=[ErrorDetail("expected_run_revision", str(run["state_revision"]), str(req["expected_run_revision"]))])
            out = await fn(conn, run)
            await store.receipt_store(conn, scope, idem, req, 202, out)
    return JSONResponse(out, status_code=202)


@router.post("/runs/{run_id}/cancel", status_code=202)
async def cancel_run(run_id: str, body: RevisionRequest, request: Request, idem: IdemKey):
    run_id = _uuid(run_id, "run_id")

    async def fn(conn, run):
        if run["status"] in runs.TERMINAL:
            raise AgentServiceError(Code.REVISION_MISMATCH, "이미 끝난 실행입니다.", http_status=409)
        if run["status"] in ("queued", "waiting_input", "waiting_approval"):
            # Nothing is executing: cancel pending jobs and finish now. Live approvals can no longer be used.
            await conn.execute("UPDATE app.jobs SET status='cancelled', updated_at=now() WHERE run_id=%s AND status='queued'", (run_id,))
            await conn.execute("UPDATE app.approvals SET status='stale' WHERE run_id=%s AND status='approved'", (run_id,))
            # a comparison whose job was just cancelled would otherwise look planned forever
            await conn.execute("UPDATE app.experiments SET status='cancelled', updated_at=now() WHERE run_id=%s AND status IN ('planned','queued')", (run_id,))
            await runs.update_run(conn, run_id, status="cancelled", phase="cancelled", pending_question=None)
            await runs.emit(conn, run_id, "run.finished", "취소됨", reason_code="cancelled")
        elif run["status"] != "cancelling":
            # Running: the worker stops the in-flight call, then marks cancelled (REC-04).
            await runs.update_run(conn, run_id, status="cancelling")
            await runs.emit(conn, run_id, "run.phase_changed", "취소 요청: 진행 중인 작업이 멈추면 취소로 표시합니다", reason_code="cancelling")
        return runs.run_out(await runs.get_run(conn, run_id))

    return await _command(request, run_id, idem, f"cancel:{run_id}", {"expected_run_revision": body.expected_run_revision}, fn)


@router.post("/runs/{run_id}/resume", status_code=202)
async def resume_run(run_id: str, body: ResumeRequest, request: Request, idem: IdemKey):
    run_id = _uuid(run_id, "run_id")

    async def fn(conn, run):
        if run["status"] != "waiting_input":
            raise AgentServiceError(Code.REVISION_MISMATCH, "추가 입력을 기다리는 실행이 아닙니다.", http_status=409,
                                  details=[ErrorDetail("status", "waiting_input", run["status"])])
        job = await store.enqueue(conn, "resume", {"run_id": run_id, "input_text": body.input_text}, run_id=run_id)
        await runs.update_run(conn, run_id, status="queued", phase="queued")
        await runs.emit(conn, run_id, "run.phase_changed", "보완 입력 접수, 조사 재개 대기", reason_code="queued")
        return store.job_out(job)

    return await _command(request, run_id, idem, f"resume:{run_id}",
                          {"expected_run_revision": body.expected_run_revision, "input_text": body.input_text}, fn)


@router.get("/artifacts/{artifact_id}")
async def get_artifact(artifact_id: str, request: Request):
    ctx = _ctx(request)
    async with ctx.app_pool.connection() as conn:
        return runs.artifact_out(await runs.get_artifact(conn, _uuid(artifact_id, "artifact_id")))


def _after(last_event_id: str | None, after: int | None) -> int:
    if last_event_id:
        try:
            return int(last_event_id.rsplit(":", 1)[-1])
        except ValueError:
            return 0
    return after or 0


@router.get("/runs/{run_id}/events")
async def stream_events(run_id: str, request: Request, after: int | None = Query(None, ge=0),
                        last_event_id: str | None = Header(None, alias="Last-Event-ID")):
    ctx = _ctx(request)
    run_id = _uuid(run_id, "run_id")
    async with ctx.app_pool.connection() as conn:
        await runs.get_run(conn, run_id)
        start = _after(last_event_id, after)
        if await runs.is_settled(conn, run_id) and not await runs.events_after(conn, run_id, start):
            return Response(status_code=204)   # nothing more will come: 204 is how SSE tells a browser to stop reconnecting

    async def gen():
        last, idle = start, 0.0
        yield "retry: 2000\n\n"
        while True:
            if await request.is_disconnected():
                return  # the run keeps going; the client reconnects with Last-Event-ID
            async with ctx.app_pool.connection() as conn:
                # read "is anything still running" before the events: a job writes its last event before it ends
                done = await runs.is_settled(conn, run_id)
                evs = await runs.events_after(conn, run_id, last)
            for e in evs:
                last = e["seq"]
                yield f"id: {e['event_id']}\ndata: {json.dumps(runs.event_out(e), ensure_ascii=False)}\n\n"
            if evs:
                idle = 0.0
                continue
            if done:
                return   # the client reconnects once with Last-Event-ID and gets the 204 above
            await asyncio.sleep(SSE_POLL_SECONDS)
            idle += SSE_POLL_SECONDS
            if idle >= SSE_PING_SECONDS:
                idle = 0.0
                yield ": ping\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
