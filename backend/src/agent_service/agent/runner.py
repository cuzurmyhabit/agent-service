"""Drive one run's graph for a worker job (investigate or resume).

* Same LangGraph thread (`run.thread_id`) on every attempt; an existing checkpoint is
  continued, so a reclaimed job resumes where the last completed node left off.
* An interrupt (request_input) ends the job: the run becomes `waiting_input` and the
  worker slot and model slot are released (nothing waits inside the worker).
* Model failures mark the run `failed` with an ErrorEnvelope (an API failure is not a
  hypothesis verdict). A lost database connection is raised to the worker, which replays the job. Cancellation ends as `cancelled` after the work actually stopped.
"""

from __future__ import annotations

import logging
import uuid

import psycopg
from langgraph.types import Command
from psycopg_pool import PoolTimeout

from agent_service.agent.investigation import Deps, RunCancelled, build_graph
from agent_service.core.errors import AgentServiceError
from agent_service.storage import runs

log = logging.getLogger("agent_service.graph")


def _envelope(code: str, message: str, retryable: bool) -> dict:
    return {"code": code, "message": message, "retryable": retryable, "details": [], "request_id": str(uuid.uuid4())}


async def run_investigation(deps: Deps, checkpointer, run_id: str, resume_text: str | dict | None = None) -> str:
    """Returns the run status after this job."""
    async with deps.pool.connection() as conn:
        run = await runs.get_run(conn, run_id)
        if run["status"] in runs.TERMINAL:
            return run["status"]
        if run["status"] == "cancelling":
            return await _finish_cancel(deps, run_id)
        async with conn.transaction():
            await runs.update_run(conn, run_id, status="running")
    graph = build_graph(deps, checkpointer)
    config = {"configurable": {"thread_id": run["thread_id"]}, "recursion_limit": 100}
    try:
        snap = await graph.aget_state(config)
        if resume_text is not None and (snap.interrupts or not snap.next):
            inp = Command(resume=resume_text)   # a replayed job whose answer was already consumed continues below instead
        elif not snap.values:
            inp = {"run_id": str(run_id)}
        elif snap.interrupts:
            return await _mark_waiting(deps, run_id, snap)  # still waiting: nothing to do without input
        else:
            inp = None  # continue from the last checkpoint
        await graph.ainvoke(inp, config)
        snap = await graph.aget_state(config)
        if snap.interrupts:
            return await _mark_waiting(deps, run_id, snap)
    except RunCancelled:
        return await _finish_cancel(deps, run_id)
    except AgentServiceError as exc:
        return await _fail(deps, run_id, _envelope(exc.code, exc.message, exc.retryable))
    except (psycopg.OperationalError, PoolTimeout):
        raise   # the database went away, not the investigation: the worker keeps the job and replays it from the ledger
    except Exception as exc:  # recorded, not swallowed
        log.exception("run %s failed", run_id)
        return await _fail(deps, run_id, _envelope("INTERNAL", f"{type(exc).__name__}: {str(exc)[:300]}", False))
    async with deps.pool.connection() as conn:
        return (await runs.get_run(conn, run_id))["status"]


async def _mark_waiting(deps: Deps, run_id: str, snap) -> str:
    question = ""
    approval = False
    for it in snap.interrupts:
        if isinstance(it.value, dict):
            approval = approval or it.value.get("kind") == "approval"
            question = str(it.value.get("question", ""))[:300]
    if approval:  # waiting for a person to review the validated patch: no slot is held
        async with deps.pool.connection() as conn:
            async with conn.transaction():
                run = await runs.get_run(conn, run_id, for_update=True)
                if run["status"] != "waiting_approval":
                    await runs.update_run(conn, run_id, status="waiting_approval", phase="await_approval")
        return "waiting_approval"
    async with deps.pool.connection() as conn:
        async with conn.transaction():
            run = await runs.get_run(conn, run_id, for_update=True)
            if run["status"] != "waiting_input":
                await runs.update_run(conn, run_id, status="waiting_input", phase="await_input", pending_question=question)
                await runs.emit(conn, run_id, "run.phase_changed", f"추가 정보 요청: {question}", reason_code="waiting_input")
    return "waiting_input"


async def _finish_cancel(deps: Deps, run_id: str) -> str:
    async with deps.pool.connection() as conn:
        async with conn.transaction():
            run = await runs.get_run(conn, run_id, for_update=True)
            if run["status"] not in runs.TERMINAL:
                await runs.update_run(conn, run_id, status="cancelled", phase="cancelled")
                await runs.emit(conn, run_id, "run.finished", "취소됨 (진행 중이던 작업 종료 확인)", reason_code="cancelled")
    return "cancelled"


async def _fail(deps: Deps, run_id: str, err: dict) -> str:
    async with deps.pool.connection() as conn:
        async with conn.transaction():
            run = await runs.get_run(conn, run_id, for_update=True)
            if run["status"] == "cancelling":
                pass
            elif run["status"] not in runs.TERMINAL:
                await runs.update_run(conn, run_id, status="failed", error=err)
                await runs.emit(conn, run_id, "run.finished", f"실패: {err['message'][:160]}", reason_code=err["code"])
                return "failed"
    if run["status"] == "cancelling":
        return await _finish_cancel(deps, run_id)
    return run["status"]
