"""API: patch review (approve / reject) and the separate apply command.

* An approval records authorization bound to patch_hash, validation capsule hash, base commit,
  scope and TTL. It does not write any file.
* Apply re-checks the approval and the original repository (HEAD = base commit, clean tree,
  target file hash) and only then queues the apply step on the run's LangGraph thread. The
  worker checks everything again right before `git apply` (state may change in between).
* Both commands are idempotent per `Idempotency-Key`: the same key and body return the same
  result; a second, different apply request is refused because the run is no longer waiting.
* GET /patches/{id} and GET /runs/{id}/executions are read-only extensions for the review UI.
* POST /patches/{id}/rebase (extension): re-validate a validated patch on a newer snapshot of the
  same repository. It creates a new run that carries the same edits (no model call), validates
  them in fresh containers and waits for a new approval. Nothing is applied automatically and the
  original patch, approval and run are not rewritten.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from agent_service.api.routes.sources import IdemKey, _ctx, _uuid
from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.domain import patches as P
from agent_service.execution import source_repo
from agent_service.storage import patches as PS
from agent_service.storage import runs, store

router = APIRouter()
HASH = r"^[0-9a-f]{64}$"


class ApprovalCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: str = Field(pattern=r"^(approve|reject)$")
    scope: str = Field(pattern=r"^apply_working_tree$")
    expected_patch_hash: str = Field(pattern=HASH)
    expected_capsule_hash: str = Field(pattern=HASH)
    expected_base_commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    expected_run_revision: int = Field(ge=0)


class ApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approval_id: str
    expected_patch_hash: str = Field(pattern=HASH)
    expected_capsule_hash: str = Field(pattern=HASH)


class RebaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_snapshot_id: str
    expected_patch_hash: str = Field(pattern=HASH)


def _stale(message: str, *details: ErrorDetail) -> AgentServiceError:
    return AgentServiceError(Code.APPROVAL_STALE, message, details=list(details), http_status=409)


@router.post("/patches/{patch_id}/approvals", status_code=201)
async def review_patch(patch_id: str, body: ApprovalCreate, request: Request, idem: IdemKey):
    ctx = _ctx(request)
    patch_id = _uuid(patch_id, "patch_id")
    req = body.model_dump()
    scope = f"approval:{patch_id}"
    async with ctx.app_pool.connection() as conn:
        async with conn.transaction():
            prior = await store.receipt_lookup(conn, scope, idem, req)
            if prior:
                return JSONResponse(prior[1], status_code=prior[0])
            patch = await PS.get_patch(conn, patch_id, for_update=True)
            run = await runs.get_run(conn, patch["run_id"], for_update=True)
            if run["state_revision"] != body.expected_run_revision:
                raise AgentServiceError(Code.REVISION_MISMATCH, "실행 상태가 바뀌었습니다. 최신 상태를 다시 읽어 주세요.", http_status=409,
                                      details=[ErrorDetail("expected_run_revision", str(run["state_revision"]), str(body.expected_run_revision))])
            if run["status"] != "waiting_approval":
                raise _stale("승인을 기다리는 실행이 아닙니다.", ErrorDetail("run.status", "waiting_approval", run["status"]))
            if patch["status"] not in ("validated_waiting_review", "approved") or not patch["validation_passed"]:
                raise _stale("검증을 통과해 검토를 기다리는 수정안이 아닙니다.", ErrorDetail("patch.status", "validated_waiting_review", patch["status"]))
            for f, exp, act in (("expected_patch_hash", patch["patch_hash"], body.expected_patch_hash),
                                ("expected_capsule_hash", patch["validation_capsule_hash"], body.expected_capsule_hash),
                                ("expected_base_commit", patch["base_commit"], body.expected_base_commit)):
                if exp != act:
                    raise _stale("검토한 내용이 현재 수정안·검증 결과와 다릅니다.", ErrorDetail(f, exp, act))
            now = datetime.now(UTC)
            for a in await PS.run_approvals(conn, run["id"]):
                if str(a["patch_id"]) == patch_id and a["status"] == "approved":
                    if a["expires_at"] > now:
                        raise _stale("이미 유효한 승인이 있습니다.", ErrorDetail("approval_id", "none", str(a["id"])))
                    await PS.set_approval(conn, a["id"], "stale")  # expired authorization is never reused
            approval = await PS.insert_approval(conn, patch, body.decision, ctx.settings.approval.ttl_seconds, now)
            if body.decision == "approve":
                await PS.update_patch(conn, patch_id, status="approved")
                await runs.update_run(conn, run["id"], phase="approved")
                await runs.emit(conn, run["id"], "run.phase_changed",
                                f"승인 기록 (만료 {ctx.settings.approval.ttl_seconds // 60}분). 원본 반영은 별도 명령입니다.",
                                entity_id=approval["id"], entity_kind="approval", reason_code="approved")
            else:
                await PS.update_patch(conn, patch_id, status="rejected")
                await store.enqueue(conn, "resume", {"run_id": str(run["id"]), "approval": {"decision": "reject", "approval_id": str(approval["id"])}},
                                    run_id=run["id"])
                await runs.update_run(conn, run["id"], status="queued", phase="queued")
                await runs.emit(conn, run["id"], "run.phase_changed", "승인 거절: 원본을 바꾸지 않고 보고서를 마무리합니다",
                                entity_id=approval["id"], entity_kind="approval", reason_code="rejected")
            out = PS.approval_out(approval)
            await store.receipt_store(conn, scope, idem, req, 201, out)
    return JSONResponse(out, status_code=201)


@router.post("/patches/{patch_id}/apply", status_code=202)
async def apply_patch(patch_id: str, body: ApplyRequest, request: Request, idem: IdemKey):
    ctx = _ctx(request)
    patch_id = _uuid(patch_id, "patch_id")
    approval_id = _uuid(body.approval_id, "approval_id")
    req = body.model_dump() | {"approval_id": approval_id}
    scope = f"apply:{patch_id}"
    async with ctx.app_pool.connection() as conn:
        prior = await store.receipt_lookup(conn, scope, idem, req)
        if prior:
            return JSONResponse(prior[1], status_code=prior[0])
        patch = await PS.get_patch(conn, patch_id)
        snap = await store.get_snapshot(conn, (await runs.get_run(conn, patch["run_id"]))["snapshot_id"])
        repo = await store.get_repository(conn, snap["repository_id"])
    # Original repository state, read outside any transaction (git may take a moment).
    state = await run_in_threadpool(source_repo.read_state, Path(repo["source_path"]), patch["path"])
    async with ctx.app_pool.connection() as conn:
        async with conn.transaction():
            prior = await store.receipt_lookup(conn, scope, idem, req)
            if prior:
                return JSONResponse(prior[1], status_code=prior[0])
            patch = await PS.get_patch(conn, patch_id, for_update=True)
            run = await runs.get_run(conn, patch["run_id"], for_update=True)
            approval = await PS.get_approval(conn, approval_id, for_update=True)
            if run["status"] != "waiting_approval":
                raise _stale("원본 반영을 기다리는 실행이 아닙니다(이미 처리됐거나 취소됨).", ErrorDetail("run.status", "waiting_approval", run["status"]))
            P.check_approval(approval, patch, datetime.now(UTC), body.expected_patch_hash, body.expected_capsule_hash)
            try:
                P.check_source(state, patch["base_commit"], patch["path"], patch["before_hash"])
            except AgentServiceError as exc:
                if exc.code == Code.APPROVAL_STALE:  # base commit moved: this authorization can never be used again
                    stale_exc = exc
                else:
                    raise
            else:
                stale_exc = None
            if stale_exc is None:
                job = await store.enqueue(conn, "apply", {"run_id": str(run["id"]), "approval": {"decision": "approve", "approval_id": approval_id}},
                                          run_id=run["id"])
                await runs.update_run(conn, run["id"], status="queued", phase="apply_queued")
                await runs.emit(conn, run["id"], "run.phase_changed", "원본 반영 요청: 반영 직전에 기준을 다시 확인합니다",
                                entity_id=patch["id"], entity_kind="patch", reason_code="apply_queued")
                out = store.job_out(job)
                await store.receipt_store(conn, scope, idem, req, 202, out)
    if stale_exc is not None:
        async with ctx.app_pool.connection() as conn:
            async with conn.transaction():
                await PS.set_approval(conn, approval_id, "stale")
                await PS.update_patch(conn, patch_id, status="stale")
                await runs.update_run(conn, patch["run_id"], phase="approval_stale")
                await runs.emit(conn, patch["run_id"], "run.phase_changed", "승인 만료: 원본 HEAD가 검증 기준과 다릅니다. 새 기준에서 다시 검증·승인해야 합니다.",
                                entity_id=patch["id"], entity_kind="patch", reason_code=Code.APPROVAL_STALE)
        raise stale_exc
    return JSONResponse(out, status_code=202)


@router.get("/patches/{patch_id}")
async def get_patch(patch_id: str, request: Request):
    """Read-only extension: patch + capsule + approvals + apply ledger, for the review screen."""
    ctx = _ctx(request)
    patch_id = _uuid(patch_id, "patch_id")
    async with ctx.app_pool.connection() as conn:
        p = await PS.get_patch(conn, patch_id)
        approvals = [PS.approval_out(a) for a in await PS.run_approvals(conn, p["run_id"]) if str(a["patch_id"]) == patch_id]
        ledger = PS.ledger_out(await PS.ledger_row(conn, patch_id))
    return {"patch": PS.patch_out(p), "extra": PS.patch_extra(p), "approvals": approvals, "apply_ledger": ledger,
            "approval_ttl_seconds": ctx.settings.approval.ttl_seconds}


@router.get("/runs/{run_id}/executions")
async def list_executions(run_id: str, request: Request):
    """Read-only extension: isolated test executions of a run (fresh runs, observed manifests)."""
    ctx = _ctx(request)
    async with ctx.app_pool.connection() as conn:
        return [PS.execution_out(x) for x in await PS.run_executions(conn, _uuid(run_id, "run_id"))]


REBASABLE = ("validated_waiting_review", "approved", "stale")


@router.post("/patches/{patch_id}/rebase", status_code=202)
async def rebase_patch(patch_id: str, body: RebaseRequest, request: Request, idem: IdemKey):
    from agent_service.api.routes.experiments import runner_info
    from agent_service.retrieval.snapshot import read_blob

    ctx = _ctx(request)
    patch_id = _uuid(patch_id, "patch_id")
    target = _uuid(body.target_snapshot_id, "target_snapshot_id")
    req = body.model_dump() | {"target_snapshot_id": target}
    scope = f"rebase:{patch_id}"
    runner_info(request)   # no isolated runner → explicit error, no run is created
    refused: AgentServiceError | None = None
    async with ctx.app_pool.connection() as conn:
        async with conn.transaction():
            prior = await store.receipt_lookup(conn, scope, idem, req)
            if prior:
                return JSONResponse(prior[1], status_code=prior[0])
            patch = await PS.get_patch(conn, patch_id, for_update=True)
            old_run = await runs.get_run(conn, patch["run_id"], for_update=True)
            old_snap = await store.get_snapshot(conn, old_run["snapshot_id"])
            snap = await store.get_snapshot(conn, target)
            if body.expected_patch_hash != patch["patch_hash"]:
                raise _stale("검토한 수정안과 현재 수정안이 다릅니다.", ErrorDetail("expected_patch_hash", patch["patch_hash"], body.expected_patch_hash))
            if patch["status"] not in REBASABLE or not patch["validation_passed"]:
                raise AgentServiceError(Code.VALIDATION_FAILED, "격리 검증을 통과했고 아직 반영되지 않은 수정안만 새 기준에서 다시 검증합니다.", http_status=409,
                                      details=[ErrorDetail("patch.status", "|".join(REBASABLE), patch["status"])])
            if str(snap["repository_id"]) != str(old_snap["repository_id"]):
                raise AgentServiceError(Code.VALIDATION_FAILED, "같은 저장소의 스냅샷이어야 합니다.", http_status=422,
                                      details=[ErrorDetail("target_snapshot_id", str(old_snap["repository_id"]), str(snap["repository_id"]))])
            if snap["commit"] == patch["base_commit"]:
                raise AgentServiceError(Code.VALIDATION_FAILED, "수정안의 기준 커밋과 같은 스냅샷입니다. 다시 검증할 새 기준이 아닙니다.", http_status=409,
                                      details=[ErrorDetail("target_snapshot_id", "newer commit", snap["commit"])])
            src = next((x for x in await store.snapshot_sources(conn, target) if x["path"] == patch["path"]), None)
            try:   # the same anchors must still match the new file exactly once (no fuzzy matching)
                if src is None:
                    raise AgentServiceError(Code.PATCH_ANCHOR_AMBIGUOUS, "새 기준에 수정 대상 파일이 없습니다.", http_status=409,
                                          details=[ErrorDetail("path", patch["path"], "missing")])
                P.apply_edits(patch["path"], read_blob(ctx.blob_root, src["content_hash"]).decode("utf-8"), P.record_edits(patch["edit"]),
                              P.Limits(ctx.settings.execution.max_changed_lines, ctx.settings.execution.max_replacement_utf8_bytes))
            except AgentServiceError as exc:
                refused = AgentServiceError(exc.code, "새 기준에서 수정안이 그대로 적용되지 않습니다. 새 조사에서 수정안을 다시 만들어야 합니다.",
                                          details=exc.details, http_status=409)
            if refused is None:
                log = (await runs.get_artifact(conn, old_run["log_artifact_id"]))["text"]
                run = await runs.insert_run(conn, target, log, old_run["test_profile_id"], list(old_run["test_ids"]))
                await conn.execute("UPDATE app.runs SET rebase_of_patch_id=%s WHERE id=%s", (patch["id"], run["id"]))
                for a in await PS.run_approvals(conn, old_run["id"]):   # the old base's authorization is never carried over
                    if str(a["patch_id"]) == patch_id and a["status"] == "approved":
                        await PS.set_approval(conn, a["id"], "stale")
                await store.enqueue(conn, "investigate", {"run_id": str(run["id"])}, run_id=run["id"])
                await runs.emit(conn, run["id"], "run.phase_changed", f"수정안 재검증 대기: 원래 조사 {str(old_run['id'])[:8]} · 새 기준 {snap['commit'][:10]}",
                                entity_id=patch["id"], entity_kind="patch", reason_code="rebase")
                await runs.emit(conn, old_run["id"], "run.phase_changed",
                                f"새 기준 {snap['commit'][:10]}에서 수정안 #{patch['candidate']} 재검증 실행 생성: {str(run['id'])[:8]} (이 기록은 그대로)",
                                entity_id=patch["id"], entity_kind="patch", reason_code="rebase_requested")
                out = runs.run_out(await runs.get_run(conn, run["id"])) | {"rebase_of_patch_id": str(patch["id"])}
                await store.receipt_store(conn, scope, idem, req, 202, out)
    if refused is not None:
        async with ctx.app_pool.connection() as conn:
            async with conn.transaction():
                detail = "; ".join(f"{d.field}: {d.actual}" for d in refused.details)
                await runs.emit(conn, patch["run_id"], "run.phase_changed",
                                f"새 기준 {snap['commit'][:10]}에 수정안 #{patch['candidate']}을 그대로 적용할 수 없음 ({refused.code}) {detail}"[:300],
                                entity_id=patch["id"], entity_kind="patch", reason_code=refused.code)
        raise refused
    return JSONResponse(out, status_code=202)
