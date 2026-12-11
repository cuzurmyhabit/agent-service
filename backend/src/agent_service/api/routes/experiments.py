"""API: graph projection, canvas layout, comparison experiments.

* GET /runs/{id}/graph projects the domain DB into nodes/edges (+ saved layout). The canvas
  never writes edges; PUT /layout accepts only positions/viewport (strict schema), so moving
  nodes or drawing lines cannot change any policy or verdict.
* POST /runs/{id}/experiments fixes the baseline manifest *now* (snapshot, tree hash, locked
  runner image, command, tests, fixed-clock contract checked on the snapshot, Python, deps,
  network) and queues a `compare` job. Only TZ differs between the two arms.
* GET /runs/{id}/experiment-preview and GET /experiments/{id} are read-only extensions.
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agent_service.agent import prompt_context as ctxb
from agent_service.agent.comparison_job import snapshot_files
from agent_service.api.routes.sources import IdemKey, _ctx, _uuid
from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.core.hashing import canonical_hash
from agent_service.domain import comparison as C
from agent_service.execution.docker_runner import RunnerInfo, command_argv
from agent_service.storage import experiments as XS
from agent_service.storage import runs, store

router = APIRouter()


class ExperimentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hypothesis_ids: list[str] = Field(min_length=2, max_length=2)
    intervention: str = Field(pattern=r"^timezone$")
    expected_run_revision: int = Field(ge=0)


class Position(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node_id: str
    x: float = Field(ge=-1_000_000, le=1_000_000)
    y: float = Field(ge=-1_000_000, le=1_000_000)


class Viewport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: float
    y: float
    zoom: float = Field(ge=0.25, le=2)


class CanvasLayout(BaseModel):
    model_config = ConfigDict(extra="forbid")
    layout_revision: int = Field(ge=0)
    positions: list[Position] = Field(max_length=2000)
    viewport: Viewport


def runner_info(request: Request) -> RunnerInfo:
    override = getattr(request.app.state, "runner_info", None)
    if override is not None:
        return override
    return RunnerInfo.load(_ctx(request).settings.data_dir / "runner-lock.json")


async def build_baseline(conn, settings, blob_root, run: dict, target_snapshot_id, info: RunnerInfo) -> tuple[dict, list[dict], list[str]]:
    snap = await store.get_snapshot(conn, target_snapshot_id)
    log = (await runs.get_artifact(conn, run["log_artifact_id"]))["text"]
    files = await snapshot_files(conn, target_snapshot_id, blob_root)
    contract, value, reasons = C.clock_contract(files)
    tzs = list(settings.comparison.timezones)
    control, _ = ctxb.env_timezone(log, tzs)
    treatment = next(t for t in tzs if t != control)
    ids = list(run["test_ids"]) or ctxb.failing_tests(log)
    baseline = {"snapshot_id": str(target_snapshot_id), "source_tree_hash": snap["source_tree_hash"], "runner_image_digest": info.image_id,
                "test_profile_id": run["test_profile_id"], "command_argv": command_argv(ids), "test_ids": ids, "fixed_clock_contract": contract,
                "fixed_clock_value": value, "timezone": control, "python_version": info.python_version,
                "dependency_lock_hash": info.dependency_lock_hash, "network_policy": "none"}
    arms = [{"key": "control", "timezone": control}, {"key": "treatment", "timezone": treatment}]
    return baseline, arms, reasons


def spec_hash(baseline: dict, arms: list[dict], hypothesis_ids: list[str]) -> str:
    return canonical_hash({"baseline": {k: v for k, v in baseline.items() if k != "timezone"}, "arms": arms,
                           "hypothesis_ids": sorted(hypothesis_ids), "repetitions_per_arm": 3})


async def _hypotheses(conn, run_id: str, ids: list[str]) -> list[dict]:
    if len(set(ids)) != 2:
        raise AgentServiceError(Code.VALIDATION_FAILED, "서로 다른 가설 두 개를 고르세요.", http_status=422)
    by_id = {str(h["id"]): h for h in await runs.run_hypotheses(conn, run_id)}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise AgentServiceError(Code.VALIDATION_FAILED, "이 조사에 속한 가설이 아닙니다.", http_status=422,
                              details=[ErrorDetail("hypothesis_ids", "hypotheses of this run", missing[0])])
    return [by_id[i] for i in ids]


@router.get("/runs/{run_id}/graph")
async def get_graph(run_id: str, request: Request, target_snapshot_id: str | None = Query(None)):
    ctx = _ctx(request)
    run_id = _uuid(run_id, "run_id")
    async with ctx.app_pool.connection() as conn:
        run = await runs.get_run(conn, run_id)
        target = _uuid(target_snapshot_id, "target_snapshot_id") if target_snapshot_id else str(run["snapshot_id"])
        from agent_service.storage import validity as VS

        validity = await VS.latest_validity(conn, run_id, target)
        return await XS.graph(conn, run_id, target, validity)


@router.put("/runs/{run_id}/layout")
async def save_layout(run_id: str, body: CanvasLayout, request: Request, idem: IdemKey):
    ctx = _ctx(request)
    run_id = _uuid(run_id, "run_id")
    req = body.model_dump()
    scope = f"layout:{run_id}"
    async with ctx.app_pool.connection() as conn:
        async with conn.transaction():
            prior = await store.receipt_lookup(conn, scope, idem, req)
            if prior:
                return JSONResponse(prior[1], status_code=prior[0])
            await runs.get_run(conn, run_id, for_update=True)
            g = await XS.graph(conn, run_id, None)
            known = {n["id"] for n in g["nodes"]}
            for p in body.positions:
                if p.node_id not in known:
                    raise AgentServiceError(Code.VALIDATION_FAILED, "이 조사의 노드가 아닙니다.", http_status=422,
                                          details=[ErrorDetail("positions.node_id", "node of this run", p.node_id[:40])])
            out = await XS.save_layout(conn, run_id, body.layout_revision, [p.model_dump() for p in body.positions], body.viewport.model_dump())
            await store.receipt_store(conn, scope, idem, req, 200, out)
    return JSONResponse(out, status_code=200)


@router.get("/runs/{run_id}/experiment-preview")
async def preview(run_id: str, request: Request, hypothesis_ids: str = Query(...)):
    """Read-only extension: the conditions an experiment would fix, before creating it."""
    ctx = _ctx(request)
    run_id = _uuid(run_id, "run_id")
    ids = [_uuid(x, "hypothesis_ids") for x in hypothesis_ids.split(",") if x]
    info = runner_info(request)
    async with ctx.app_pool.connection() as conn:
        run = await runs.get_run(conn, run_id)
        hyps = await _hypotheses(conn, run_id, ids)
        baseline, arms, reasons = await build_baseline(conn, ctx.settings, ctx.blob_root, run, run["snapshot_id"], info)
    warnings = list(reasons)
    if not baseline["test_ids"]:
        warnings.append("실패 테스트 ID가 없어 실행할 테스트를 정할 수 없음")
    return {"baseline": baseline, "arms": arms, "repetitions_per_arm": 3, "hypotheses": [{"id": str(h["id"]), "alias": h["alias"], "label": h["label"]} for h in hyps],
            "allowed_difference": "timezone", "warnings": warnings, "expected_comparability": "unknown" if warnings else "comparable (실행 후 실제 manifest로 다시 확인)"}


@router.post("/runs/{run_id}/experiments", status_code=202)
async def create_experiment(run_id: str, body: ExperimentCreate, request: Request, idem: IdemKey):
    ctx = _ctx(request)
    run_id = _uuid(run_id, "run_id")
    ids = [_uuid(x, "hypothesis_ids") for x in body.hypothesis_ids]
    req = body.model_dump() | {"hypothesis_ids": ids}
    scope = f"experiment:{run_id}"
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
            if run["status"] in ("queued", "running", "cancelling", "cancelled", "failed"):
                raise AgentServiceError(Code.REVISION_MISMATCH, "조사가 진행 중이거나 끝나지 못한 실행에는 실험을 만들 수 없습니다.", http_status=409,
                                      details=[ErrorDetail("run.status", "completed | inconclusive | waiting_*", run["status"])])
            hyps = await _hypotheses(conn, run_id, ids)
            baseline, arms, reasons = await build_baseline(conn, ctx.settings, ctx.blob_root, run, run["snapshot_id"], info)
            sources = await store.snapshot_sources(conn, run["snapshot_id"])
            parents = [h["artifact_revision_id"] for h in hyps] + [s["artifact_revision_id"] for s in sources]
            exp = await XS.insert_experiment(conn, run_id, [h["id"] for h in hyps], baseline, arms, spec_hash(baseline, arms, ids), reasons,
                                             run["snapshot_id"], parents)
            await store.enqueue(conn, "compare", {"run_id": run_id, "experiment_id": str(exp["id"])}, run_id=run_id)
            await runs.update_run(conn, run_id)
            await runs.emit(conn, run_id, "run.phase_changed", f"비교 실험 접수: {hyps[0]['alias']} vs {hyps[1]['alias']}, TZ {arms[0]['timezone']} / {arms[1]['timezone']} × 3",
                            entity_id=exp["id"], entity_kind="experiment", reason_code="experiment_queued")
            out = XS.experiment_out(exp)
            await store.receipt_store(conn, scope, idem, req, 202, out)
    return JSONResponse(out, status_code=202)


@router.get("/experiments/{experiment_id}")
async def get_experiment(experiment_id: str, request: Request):
    """Read-only extension: experiment, predictions recorded before the runs, observations, verdict."""
    ctx = _ctx(request)
    async with ctx.app_pool.connection() as conn:
        e = await XS.get_experiment(conn, _uuid(experiment_id, "experiment_id"))
        obs = await XS.experiment_observations(conn, e["id"])
        comp = next((c for c in await XS.run_comparisons(conn, e["run_id"]) if c["experiment_id"] == e["id"]), None)
    return {"experiment": XS.experiment_out(e), "predictions": e["predictions"], "clock_reasons": e["clock_reasons"], "clock_probe": e.get("clock_probe"),
            "revalidates": str(e["revalidates"]) if e["revalidates"] else None, "target_snapshot_id": str(e["target_snapshot_id"]),
            "observations": [XS.observation_out(o) | {"executor": o["executor"]} for o in obs],
            "comparison": XS.comparison_out(comp) | {"pattern": comp["pattern"], "verdicts": comp["verdicts"]} if comp else None}
