"""Durable worker (one process, one job at a time). `python -m agent_service.worker`

Jobs: `index`, `investigate` and `resume`. Claims are short SKIP LOCKED
transactions; a heartbeat task extends the lease while the job runs and watches for a
cancel request. Index jobs rebuild deterministically; investigation jobs replay through the
LangGraph checkpoint + step ledger, so an expired lease may be reclaimed for them.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import sys
import uuid

import psycopg
from psycopg_pool import PoolTimeout

from agent_service.agent.investigation import Deps
from agent_service.agent.runner import _fail, _finish_cancel, run_investigation
from agent_service.core.config import get_settings
from agent_service.core.errors import AgentServiceError
from agent_service.llm import budget
from agent_service.retrieval.indexer import index_snapshot
from agent_service.storage import runs, store
from agent_service.storage.db import WORKER_APP
from agent_service.system.context import AppContext

LEASE_SECONDS = 60
CANCEL_POLL_SECONDS = 2.0
MAX_ATTEMPTS = 5          # a job that loses the database this often is recorded as failed instead of being replayed again
DB_LOST = (psycopg.OperationalError, PoolTimeout)
DB_LOST_ERROR = {"code": "DATABASE_NOT_READY", "message": "DB 연결이 반복해서 끊겨 작업을 마치지 못했습니다."}
log = logging.getLogger("agent_service.worker")


async def _heartbeat(ctx: AppContext, job: dict, owner: str, stop: asyncio.Event, work: asyncio.Task | None = None,
                     interval: float = LEASE_SECONDS / 3) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            try:
                async with ctx.app_pool.connection() as conn:
                    if not await store.heartbeat(conn, job["id"], owner, LEASE_SECONDS):
                        log.warning("lease lost for job %s", job["id"])
                        return
                    if work is not None and job.get("run_id"):
                        run = await runs.get_run(conn, job["run_id"])
                        if run["status"] == "cancelling" and not work.done():
                            log.info("cancel requested for run %s", job["run_id"])
                            work.cancel()  # stops the in-flight model/tool call; the run is marked after it ended
            except DB_LOST as exc:   # a short outage must not end the job: try again at the next beat
                log.warning("heartbeat for job %s not recorded (%s)", job["id"], type(exc).__name__)


def make_deps(ctx: AppContext, model, executor=None) -> Deps:
    s = ctx.settings
    tok = s.path(s.model.tokenizer_local_path)
    return Deps(settings=s, pool=ctx.app_pool, model=model, embedder=ctx.embedder,
                count_tokens=lambda msgs: budget.count_tokens(tok, msgs), blob_root=ctx.blob_root, executor=executor)


def default_executor(ctx: AppContext):
    """Docker executor from the runner lock; None (no repro/patch phase, reported) when not prepared."""
    from agent_service.execution.docker_runner import default_executor as make

    try:
        return make(ctx.settings)
    except AgentServiceError as exc:
        log.warning("isolated executor unavailable: %s", exc.message)
        return None


def default_model(ctx: AppContext):
    from agent_service.llm.factory import make_model

    return make_model(ctx.settings)


async def run_investigation_job(ctx: AppContext, job: dict, owner: str, model, executor=None) -> str:
    """Run (or resume) one investigation with cancel watching and the active-run timeout."""
    deps = make_deps(ctx, model, executor)
    resume = None
    if job["kind"] in ("resume", "apply"):
        resume = job["payload"].get("approval") or job["payload"].get("input_text")
    work = asyncio.create_task(run_investigation(deps, ctx.checkpointer, job["run_id"], resume))
    stop = asyncio.Event()
    hb = asyncio.create_task(_heartbeat(ctx, job, owner, stop, work, interval=min(LEASE_SECONDS / 3, CANCEL_POLL_SECONDS)))
    try:
        async with asyncio.timeout(ctx.settings.execution.active_run_timeout_seconds):
            return await asyncio.shield(work)
    except asyncio.CancelledError:
        if work.cancelled():
            return await _finish_cancel(deps, job["run_id"])
        raise
    except TimeoutError:
        work.cancel()
        await asyncio.gather(work, return_exceptions=True)  # make sure the work really stopped first
        return await _fail(deps, job["run_id"], {"code": "RESOURCE_LIMIT", "message": "조사 실행 시간 한도를 넘었습니다.", "retryable": False,
                                                 "details": [], "request_id": str(uuid.uuid4())})
    finally:
        stop.set()
        await hb


async def run_compare_job(ctx: AppContext, job: dict, owner: str, model, executor) -> None:
    from agent_service.agent.comparison_job import fail_experiment, run_comparison

    deps = make_deps(ctx, model, executor)
    ids = job["payload"]["experiment_ids"] if "experiment_ids" in job["payload"] else [job["payload"]["experiment_id"]]
    stop = asyncio.Event()
    hb = asyncio.create_task(_heartbeat(ctx, job, owner, stop))
    status, error = "completed", None
    try:
        for eid in ids:   # one experiment at a time; a failed one is recorded and the rest still run
            try:
                await run_comparison(deps, eid)
            except AgentServiceError as exc:
                status, error = "failed", {"code": exc.code, "message": exc.message}
                await fail_experiment(deps, eid, exc.message)
            except DB_LOST:
                if job["attempts"] < MAX_ATTEMPTS:
                    raise
                status, error = "failed", DB_LOST_ERROR
                await fail_experiment(deps, eid, DB_LOST_ERROR["message"])
            except Exception as exc:  # recorded, not swallowed
                log.exception("compare job %s failed", job["id"])
                status, error = "failed", {"code": "INTERNAL", "message": f"{type(exc).__name__}: {str(exc)[:300]}"}
                await fail_experiment(deps, eid, error["message"])
        if job["kind"] == "revalidate":
            async with ctx.app_pool.connection() as conn:
                async with conn.transaction():
                    from agent_service.storage import runs as _runs
                    await _runs.update_run(conn, job["payload"]["run_id"])
                    await _runs.emit(conn, job["payload"]["run_id"], "validity.updated", f"영향 범위 재검증 완료: 실험 {len(ids)}개",
                                     reason_code="revalidation_done")
    finally:
        stop.set()
        await hb
    async with ctx.app_pool.connection() as conn:
        await store.finish_job(conn, job["id"], owner, status, error)


async def run_job(ctx: AppContext, job: dict, owner: str, model_factory=default_model, executor_factory=default_executor) -> None:
    if job["kind"] in ("investigate", "resume", "apply"):
        try:
            await run_investigation_job(ctx, job, owner, model_factory(ctx), executor_factory(ctx))
            status, error = "completed", None
        except DB_LOST:
            if job["attempts"] < MAX_ATTEMPTS:
                raise   # keep the lease: main() waits for the database and the job is reclaimed and replayed from the ledger
            status, error = "failed", DB_LOST_ERROR
            await _fail(make_deps(ctx, None), job["run_id"], {**DB_LOST_ERROR, "retryable": True, "details": [], "request_id": str(uuid.uuid4())})
        except Exception as exc:  # the run itself records model/tool failures; this is the job record
            log.exception("job %s failed", job["id"])
            status, error = "failed", {"code": "INTERNAL", "message": f"{type(exc).__name__}: {str(exc)[:300]}"}
        async with ctx.app_pool.connection() as conn:
            await store.finish_job(conn, job["id"], owner, status, error)
        return
    if job["kind"] in ("compare", "revalidate"):
        await run_compare_job(ctx, job, owner, model_factory(ctx), executor_factory(ctx))
        return
    stop = asyncio.Event()
    hb = asyncio.create_task(_heartbeat(ctx, job, owner, stop))
    try:
        if job["kind"] == "index":
            sid = job["payload"]["snapshot_id"]
            async with ctx.app_pool.connection() as conn:
                await store.set_index_status(conn, sid, "indexing")
            emb = await asyncio.to_thread(ctx.embedder)
            async with ctx.app_pool.connection() as conn:
                stats = await index_snapshot(conn, sid, emb, ctx.blob_root, ctx.settings.retrieval.max_chunks)
            log.info("indexed %s %s", sid, stats)
        else:
            raise AgentServiceError("UNSUPPORTED_JOB", f"아직 구현하지 않은 작업 종류: {job['kind']}")
        status, error = "completed", None
    except AgentServiceError as exc:
        status, error = "failed", {"code": exc.code, "message": exc.message}
    except DB_LOST:
        if job["attempts"] < MAX_ATTEMPTS:
            raise
        status, error = "failed", DB_LOST_ERROR
    except Exception as exc:  # recorded, not swallowed
        log.exception("job %s failed", job["id"])
        status, error = "failed", {"code": "INTERNAL", "message": f"{type(exc).__name__}: {str(exc)[:300]}"}
    finally:
        stop.set()
        await hb
    async with ctx.app_pool.connection() as conn:
        if status == "failed" and job["kind"] == "index":
            await store.set_index_status(conn, job["payload"]["snapshot_id"], "failed")
        await store.finish_job(conn, job["id"], owner, status, error)


async def main(once: bool = False, model_factory=default_model, executor_factory=default_executor) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    ctx = AppContext(settings, settings.database.worker_pool_max_size, WORKER_APP)
    await ctx.open()
    await ctx.open_checkpointer()
    owner = f"{socket.gethostname()}:{os.getpid()}"
    log.info("worker %s started", owner)
    try:  # containers left by a crashed worker never keep running (one worker per installation)
        from agent_service.execution.docker_runner import remove_orphans

        removed = await remove_orphans()
        if removed:
            log.warning("removed %d orphan test containers", len(removed))
    except FileNotFoundError:
        log.warning("docker CLI not found")
    try:
        while True:
            try:
                ctx.require_db()
            except AgentServiceError as exc:
                log.warning("DB not ready: %s", exc.message)
                await asyncio.sleep(5)
                continue
            try:
                async with ctx.app_pool.connection() as conn:
                    job = await store.claim_job(conn, owner, LEASE_SECONDS)
                if job is None:
                    if once:
                        return 0
                    await asyncio.sleep(1.0)
                    continue
                log.info("claimed %s %s", job["kind"], job["id"])
                await run_job(ctx, job, owner, model_factory, executor_factory)
            except DB_LOST as exc:
                # DB stopped or restarting: keep the process; an interrupted job keeps its lease and is
                # reclaimed after it expires, then replays from the step ledger (no repeated side effects)
                log.warning("DB connection lost (%s); waiting for the database", type(exc).__name__)
                ctx._ready = False   # re-check readiness before the next claim
                await asyncio.sleep(5)
    finally:
        await ctx.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(once="--once" in sys.argv)))
