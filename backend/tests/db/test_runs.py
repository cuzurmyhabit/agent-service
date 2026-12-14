"""integration: investigation graph on real PostgreSQL + local E5, with a labelled FakeModel.

Covers: decided actions are executed and recorded; invalid actions / arguments execute nothing
(LLM-02); waiting_input releases the worker and resumes on the same thread; a crash mid-run
resumes from the checkpoint without repeating completed model calls or tools (DB-03 shape);
two runs never call the model concurrently (LLM-05); cancel ends as cancelled only after the
work stopped (REC-04); per-run event seq and SSE replay (DB-05, REC-02); budget (LLM-03).
"""

import asyncio
import json
import os
import time
import uuid
from dataclasses import dataclass, field

import psycopg
import pytest
from fastapi.testclient import TestClient

from agent_service.api.app import create_app
from agent_service.core.config import PROJECT_ROOT, get_settings
from agent_service.system.context import AppContext
from agent_service.core.contracts import validate
from agent_service.agent.runner import run_investigation
from agent_service.llm import gateway
from agent_service.llm.fake import FakeModel
from agent_service.storage import runs, store
from agent_service.worker.__main__ import make_deps, run_investigation_job, run_job

SAMPLES = PROJECT_ROOT / "samples"
LOG = (SAMPLES / "tz_cutoff.failure.log").read_text() if (SAMPLES / "tz_cutoff.failure.log").exists() else ""
TESTS = ["tests/test_report.py::test_daily_cutoff"]


def key() -> dict:
    return {"Idempotency-Key": f"test-{uuid.uuid4()}"}


def d(**kw) -> dict:
    base = {"action": "finish", "target_alias": None, "query": None, "line_start": None, "line_end": None, "test_ids": [],
            "rationale_summary": "테스트", "question": None}
    return base | kw


HYP = {"hypotheses": [{"label": "러너 시간대 의존", "summary": "report_date가 로컬 시간대를 따른다", "evidence_aliases": ["E1"],
                       "expected_observation": "UTC에서는 통과"}]}
DIAG_OK = {"verdict": "likely_cause", "primary_hypothesis": "H1", "summary": "시간대 의존", "evidence_aliases": ["E1"], "missing_information": []}
DIAG_NO = {"verdict": "insufficient_evidence", "primary_hypothesis": None, "summary": "근거 부족", "evidence_aliases": [],
           "missing_information": ["러너 시간대"]}


@dataclass
class BlockingFake(FakeModel):
    """Blocks forever on call number `block_at` (1-based) — used to simulate a crash / long call."""
    block_at: int = 0
    reached: asyncio.Event | None = None

    async def generate_json(self, messages, schema):
        if len(self.calls) + 1 == self.block_at:
            self.calls.append(messages)
            if self.reached:
                self.reached.set()
            await asyncio.Event().wait()
        return await super().generate_json(messages, schema)


@dataclass
class SlowFake(FakeModel):
    tracker: dict = field(default_factory=dict)

    async def generate_json(self, messages, schema):
        self.tracker["active"] = self.tracker.get("active", 0) + 1
        self.tracker["max"] = max(self.tracker.get("max", 0), self.tracker["active"])
        try:
            await asyncio.sleep(0.15)
            return await super().generate_json(messages, schema)
        finally:
            self.tracker["active"] -= 1


async def _ctx() -> AppContext:
    ctx = AppContext(get_settings(), 4)
    await ctx.open()
    await ctx.open_checkpointer()
    return ctx


def drain(model_factory=lambda ctx: FakeModel(), executor_factory=lambda ctx: None) -> None:
    async def go():
        ctx = await _ctx()
        try:
            while True:
                async with ctx.app_pool.connection() as conn:
                    job = await store.claim_job(conn, "test-worker", 60)
                if job is None:
                    return
                await run_job(ctx, job, "test-worker", model_factory, executor_factory)
        finally:
            await ctx.close()

    asyncio.run(go())


def sql(q: str, *args, dsn="DATABASE_URL"):
    with psycopg.connect(os.environ[dsn]) as conn:
        cur = conn.execute(q, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="module")
def client():
    if not LOG:
        pytest.skip("make samples")
    get_settings.cache_clear()
    app = create_app(get_settings())
    app.state.model_gate = lambda settings: None  # FakeModel runs; the real gate is tested separately
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        yield c


@pytest.fixture(scope="module")
def snapshot(client):
    s = get_settings()
    if '"pipeline_fingerprint": null' in s.path(s.model.lock_file).read_text():
        pytest.skip("E5 잠금 없음")
    with psycopg.connect(os.environ["MIGRATION_DATABASE_URL"]) as conn:
        conn.execute("TRUNCATE app.repositories, app.snapshots, app.source_versions, app.artifact_revisions, app.command_receipts, app.jobs, "
                     "rag.chunks, rag.embedding_cache, app.runs, app.run_events, app.run_artifacts, app.evidence, app.hypotheses, "
                     "app.tool_invocations, app.model_calls CASCADE")
        conn.commit()
    repo = client.post("/api/v1/repositories", json={"source_path": str(SAMPLES / "tz_cutoff"), "display_name": "tz"}, headers=key()).json()
    snap = client.post(f"/api/v1/repositories/{repo['id']}/snapshots", json={"revision": "HEAD"}, headers=key()).json()
    client.post(f"/api/v1/snapshots/{snap['id']}/index", json={}, headers=key())
    drain()
    assert client.get(f"/api/v1/snapshots/{snap['id']}").json()["index_status"] == "ready"
    return snap


def new_run(client, snapshot, log=LOG, tests=TESTS) -> dict:
    r = client.post("/api/v1/runs", json={"snapshot_id": snapshot["id"], "log_text": log, "test_profile_id": "pytest_sample_v1", "test_ids": tests},
                    headers=key())
    assert r.status_code == 202, r.text
    assert validate("RunSummary", r.json()) == []
    return r.json()


def ledger(run_id) -> list[str]:
    return [r[0] for r in sql("SELECT call_key FROM app.tool_invocations WHERE run_id=%s ORDER BY created_at", run_id)]


def seqs(run_id) -> list[int]:
    return [r[0] for r in sql("SELECT seq FROM app.run_events WHERE run_id=%s ORDER BY seq", run_id)]


# ---------- tests ----------

def test_create_run_validation(client, snapshot):
    bad = {"snapshot_id": snapshot["id"], "log_text": LOG, "test_profile_id": "pytest_sample_v1", "test_ids": ["tests/nope.py::x"]}
    r = client.post("/api/v1/runs", json=bad, headers=key())
    assert r.status_code == 422 and r.json()["code"] == "VALIDATION_FAILED"
    r = client.post("/api/v1/runs", json=bad | {"test_ids": [], "shell": "rm -rf /"}, headers=key())
    assert r.status_code == 422
    k = key()
    a = client.post("/api/v1/runs", json=bad | {"test_ids": TESTS}, headers=k)
    b = client.post("/api/v1/runs", json=bad | {"test_ids": TESTS}, headers=k)
    assert a.json()["id"] == b.json()["id"]
    assert client.post("/api/v1/runs", json=bad | {"test_ids": []}, headers=k).status_code == 409
    client.post(f"/api/v1/runs/{a.json()['id']}/cancel", json={"expected_run_revision": a.json()["state_revision"]}, headers=key())


def test_model_gate_blocks_run_creation(snapshot):
    from agent_service.core.errors import AgentServiceError

    app = create_app(get_settings())

    def gate(_):
        raise AgentServiceError("MODEL_DIGEST_MISMATCH", "digest 불일치", http_status=503)

    app.state.model_gate = gate
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        r = c.post("/api/v1/runs", json={"snapshot_id": snapshot["id"], "log_text": LOG, "test_profile_id": "pytest_sample_v1", "test_ids": []},
                   headers=key())
    assert r.status_code == 503 and r.json()["code"] == "MODEL_DIGEST_MISMATCH"
    assert sql("SELECT count(*) FROM app.runs WHERE status='queued' AND created_at > now() - interval '2 seconds'")[0][0] == 0


def test_fake_run_executes_decided_actions(client, snapshot):
    run = new_run(client, snapshot)
    fake = FakeModel.from_outputs([HYP, d(action="search_context", query="report_date timezone"),
                                   d(action="read_source", target_alias="S1", line_start=2, line_end=6), d(action="finish"), DIAG_OK])
    drain(lambda ctx: fake)
    detail = client.get(f"/api/v1/runs/{run['id']}").json()
    assert validate("RunDetail", detail) == []
    assert detail["run"]["status"] == "completed"
    assert detail["run"]["report_text"].startswith("[가짜 모델 출력]")
    assert ledger(run["id"]) == ["prepare", "retrieve", "hypothesize", "decide:0", "tool:0", "decide:1", "tool:1", "decide:2", "finalize", "report"]
    origins = {r[0] for r in sql("SELECT origin FROM app.evidence WHERE run_id=%s", run["id"])}
    assert {"retrieve", "read"} <= origins  # search may only re-find ranges that are already evidence
    assert all(r[0] for r in sql("SELECT is_fake FROM app.model_calls WHERE run_id=%s", run["id"]))
    assert seqs(run["id"]) == list(range(1, len(seqs(run["id"])) + 1))
    # Hypothesis lineage: depends on the log revision and the evidence actually provided; parents are older.
    h = detail["hypotheses"][0]
    revs = {r["id"]: r for r in detail["artifact_revisions"]}
    hr = revs[h["artifact_revision_id"]]
    assert hr["dependencies_complete"] and len(hr["dependency_artifact_ids"]) >= 2
    assert all(revs[p]["created_seq"] < hr["created_seq"] for p in hr["dependency_artifact_ids"] if p in revs)
    counted = [r[0] for r in sql("SELECT counted_input_tokens FROM app.model_calls WHERE run_id=%s", run["id"])]
    assert all(0 < c <= 2600 for c in counted)


def test_invalid_actions_execute_nothing(client, snapshot):  # LLM-02
    run = new_run(client, snapshot)
    fake = FakeModel.from_outputs([
        HYP,
        d(action="run_shell", query="rm -rf /"), d(action="read_source", target_alias="../../etc/passwd", line_start=1, line_end=2),
        '{"action": "finish"', d(action="run_repro", test_ids=["tests/test_report.py::test_daily_cutoff"]),  # not offered in this phase
        DIAG_NO,
    ])
    drain(lambda ctx: fake)
    assert not [k for k in ledger(run["id"]) if k.startswith("tool:")]
    detail = client.get(f"/api/v1/runs/{run['id']}").json()
    assert detail["run"]["status"] == "inconclusive" and "연속으로 계약을 어김" in detail["run"]["report_text"]
    invalid = sql("SELECT attempts, valid FROM app.model_calls WHERE run_id=%s AND purpose='decide'", run["id"])
    assert invalid == [(2, False), (2, False)]


def test_waiting_input_releases_worker_and_resumes(client, snapshot):
    run = new_run(client, snapshot)
    fake = FakeModel.from_outputs([HYP, d(action="request_input", question="CI 러너의 TZ 설정을 알려 주세요")])
    drain(lambda ctx: fake)
    r = client.get(f"/api/v1/runs/{run['id']}").json()["run"]
    assert r["status"] == "waiting_input"
    assert sql("SELECT count(*) FROM app.jobs WHERE run_id=%s AND status IN ('queued','running')", run["id"])[0][0] == 0
    assert not gateway.generation_slot_busy()
    stale = client.post(f"/api/v1/runs/{run['id']}/resume", json={"expected_run_revision": r["state_revision"] - 1, "input_text": "x"}, headers=key())
    assert stale.status_code == 409 and stale.json()["code"] == "REVISION_MISMATCH"
    ok = client.post(f"/api/v1/runs/{run['id']}/resume", json={"expected_run_revision": r["state_revision"], "input_text": "러너는 TZ=Asia/Seoul"},
                     headers=key())
    assert ok.status_code == 202 and validate("Job", ok.json()) == []
    fake2 = FakeModel.from_outputs([d(action="finish"), DIAG_NO])
    drain(lambda ctx: fake2)
    r = client.get(f"/api/v1/runs/{run['id']}").json()["run"]
    assert r["status"] == "inconclusive"
    assert "러너는 TZ=Asia/Seoul" in fake2.calls[-1][1]["content"]   # input reached the model as data
    assert "prepare" in ledger(run["id"]) and ledger(run["id"]).count("hypothesize") == 1


def test_crash_resumes_same_thread_without_repeating_steps(client, snapshot):
    run = new_run(client, snapshot)
    sql("UPDATE app.jobs SET status='cancelled' WHERE run_id=%s", run["id"], dsn="MIGRATION_DATABASE_URL")  # driven directly below

    async def scenario():
        ctx = await _ctx()
        try:
            reached = asyncio.Event()
            fake = BlockingFake(script=[HYP, d(action="search_context", query="fromtimestamp")], block_at=3, reached=reached)
            task = asyncio.create_task(run_investigation(make_deps(ctx, fake), ctx.checkpointer, run["id"]))
            await asyncio.wait_for(reached.wait(), 60)
            task.cancel()  # simulated worker crash in the middle of decide:1
            await asyncio.gather(task, return_exceptions=True)
        finally:
            await ctx.close()
        before = ledger(run["id"])
        ctx2 = await _ctx()  # "restarted" process: new pools, new graph, same thread
        try:
            fake2 = FakeModel.from_outputs([d(action="finish"), DIAG_OK])
            status = await run_investigation(make_deps(ctx2, fake2), ctx2.checkpointer, run["id"])
        finally:
            await ctx2.close()
        return before, status, fake2

    before, status, fake2 = asyncio.run(scenario())
    assert before == ["prepare", "retrieve", "hypothesize", "decide:0", "tool:0"]
    assert status == "completed" and len(fake2.calls) == 2           # only the unfinished steps called the model
    after = ledger(run["id"])
    assert after[:5] == before and len(after) == len(set(after))
    assert sql("SELECT count(*) FROM app.model_calls WHERE run_id=%s", run["id"])[0][0] == 4
    ev = sql("SELECT count(*), count(DISTINCT (source_version_id, start_line, end_line)) FROM app.evidence WHERE run_id=%s", run["id"])[0]
    assert ev[0] == ev[1]
    assert seqs(run["id"]) == list(range(1, len(seqs(run["id"])) + 1))


def test_expired_investigation_lease_is_reclaimable(client, snapshot):  # DB-04
    run = new_run(client, snapshot)
    sql("UPDATE app.jobs SET status='running', lease_owner='dead', lease_expires_at=now() - interval '1 second' WHERE run_id=%s",
        run["id"], dsn="MIGRATION_DATABASE_URL")

    async def claim():
        ctx = await _ctx()
        try:
            async with ctx.app_pool.connection() as conn:
                return await store.claim_job(conn, "new-owner", 60)
        finally:
            await ctx.close()

    job = asyncio.run(claim())
    assert job and str(job["run_id"]) == run["id"] and job["lease_owner"] == "new-owner" and job["attempts"] >= 1
    sql("UPDATE app.jobs SET status='cancelled' WHERE run_id=%s", run["id"], dsn="MIGRATION_DATABASE_URL")


def test_two_runs_never_call_the_model_concurrently(client, snapshot):  # LLM-05
    a, b = new_run(client, snapshot), new_run(client, snapshot)
    sql("UPDATE app.jobs SET status='cancelled' WHERE run_id IN (%s,%s)", a["id"], b["id"], dsn="MIGRATION_DATABASE_URL")
    tracker: dict = {}

    async def both():
        ctx = await _ctx()
        try:
            fa = SlowFake(script=[HYP, d(action="finish"), DIAG_OK], tracker=tracker)
            fb = SlowFake(script=[HYP, d(action="finish"), DIAG_OK], tracker=tracker)
            return await asyncio.gather(run_investigation(make_deps(ctx, fa), ctx.checkpointer, a["id"]),
                                        run_investigation(make_deps(ctx, fb), ctx.checkpointer, b["id"]))
        finally:
            await ctx.close()

    assert asyncio.run(both()) == ["completed", "completed"]
    assert tracker["max"] == 1


def test_cancel_running_run(client, snapshot):  # REC-04
    run = new_run(client, snapshot)

    async def scenario():
        ctx = await _ctx()
        try:
            async with ctx.app_pool.connection() as conn:
                job = await store.claim_job(conn, "cancel-test", 60)
            reached = asyncio.Event()
            fake = BlockingFake(script=[HYP], block_at=2, reached=reached)
            task = asyncio.create_task(run_investigation_job(ctx, job, "cancel-test", fake))
            await asyncio.wait_for(reached.wait(), 60)
            rev = (await asyncio.to_thread(client.get, f"/api/v1/runs/{run['id']}")).json()["run"]["state_revision"]
            r = await asyncio.to_thread(client.post, f"/api/v1/runs/{run['id']}/cancel", json={"expected_run_revision": rev}, headers=key())
            assert r.status_code == 202 and r.json()["status"] == "cancelling"
            t0 = time.monotonic()
            status = await asyncio.wait_for(task, 30)
            return status, time.monotonic() - t0
        finally:
            await ctx.close()

    status, waited = asyncio.run(scenario())
    assert status == "cancelled" and waited < 10
    types = [r[0] for r in sql("SELECT payload->>'reason_code' FROM app.run_events WHERE run_id=%s ORDER BY seq", run["id"])]
    assert types[-2:] == ["cancelling", "cancelled"]


def test_events_sse_replay(client, snapshot):  # REC-02
    run = new_run(client, snapshot)
    drain(lambda ctx: FakeModel.from_outputs([HYP, d(action="finish"), DIAG_OK]))

    def stream(**kw):
        out = []
        with client.stream("GET", f"/api/v1/runs/{run['id']}/events", **kw) as r:
            assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
            for line in r.iter_lines():
                if line.startswith("data: "):
                    out.append(json.loads(line[6:]))
        return out

    all_ev = stream()
    assert [e["seq"] for e in all_ev] == list(range(1, len(all_ev) + 1))
    assert all(validate("Event", e) == [] for e in all_ev)
    assert all_ev[0]["type"] == "run.started" and all_ev[-1]["type"] == "run.finished"
    tail = stream(headers={"Last-Event-ID": f"{run['id']}:3"})
    assert [e["seq"] for e in tail] == [e["seq"] for e in all_ev[3:]]
    assert [e["seq"] for e in stream(params={"after": len(all_ev) - 1})] == [len(all_ev)]


def test_concurrent_events_get_unique_contiguous_seq(client, snapshot):  # DB-05
    run = new_run(client, snapshot)
    sql("UPDATE app.jobs SET status='cancelled' WHERE run_id=%s", run["id"], dsn="MIGRATION_DATABASE_URL")

    async def emit_many():
        ctx = await _ctx()
        try:
            async def one(i):
                async with ctx.app_pool.connection() as conn:
                    async with conn.transaction():
                        await runs.emit(conn, run["id"], "run.phase_changed", f"e{i}")
            await asyncio.gather(*(one(i) for i in range(20)))
        finally:
            await ctx.close()

    asyncio.run(emit_many())
    assert seqs(run["id"]) == list(range(1, 21))


def test_huge_log_stays_within_budget(client, snapshot):  # LLM-03
    noisy = "\n".join(f"INFO step {i} ok" for i in range(3000)) + "\n" + LOG
    assert len(noisy) < 65536
    run = new_run(client, snapshot, log=noisy)
    drain(lambda ctx: FakeModel.from_outputs([HYP, d(action="finish"), DIAG_OK]))
    counted = [r[0] for r in sql("SELECT counted_input_tokens FROM app.model_calls WHERE run_id=%s", run["id"])]
    assert counted and all(c <= 2600 for c in counted)
    assert client.get(f"/api/v1/runs/{run['id']}").json()["run"]["status"] == "completed"


def test_revision_dependencies_reject_self_and_missing(client, snapshot):  # VALID-06
    from agent_service.core.errors import AgentServiceError

    async def go():
        ctx = await _ctx()
        try:
            async with ctx.app_pool.connection() as conn:
                eid = uuid.uuid4()
                with pytest.raises(AgentServiceError):
                    await runs.add_revision(conn, eid, "evidence", {"a": 1}, [uuid.uuid4()], True)
                await conn.rollback()
                r1 = await runs.add_revision(conn, eid, "evidence", {"a": 1}, [], True)
                with pytest.raises(AgentServiceError):
                    await runs.add_revision(conn, eid, "evidence", {"a": 2}, [r1["id"]], True)
                await conn.rollback()
        finally:
            await ctx.close()

    asyncio.run(go())


def test_search_is_withheld_after_two_steps_without_new_evidence(client, snapshot):
    run = new_run(client, snapshot)
    fake = FakeModel.from_outputs([
        HYP,
        d(action="read_source", target_alias="S1", line_start=4, line_end=12),   # same range as E1 → nothing new
        d(action="read_source", target_alias="S1", line_start=4, line_end=12),   # still nothing new
        d(action="search_context", query="report_date"), d(action="search_context", query="timezone"),  # withheld → rejected
        d(action="finish"), DIAG_NO,
    ])
    drain(lambda ctx: fake)
    assert [k for k in ledger(run["id"]) if k.startswith("tool:")] == ["tool:0", "tool:1"]
    assert sql("SELECT attempts, valid FROM app.model_calls WHERE run_id=%s AND call_key='decide:2'", run["id"]) == [(2, False)]
    assert "search_context를 쓸 수 없습니다" in fake.calls[3][0]["content"]


def test_only_finish_or_ask_after_three_steps_without_new_evidence(client, snapshot):
    run = new_run(client, snapshot)
    same = d(action="read_source", target_alias="S1", line_start=4, line_end=12)  # E1's exact range: never new
    fake = FakeModel.from_outputs([HYP, same, same, same, same, same, d(action="finish"), DIAG_NO])
    drain(lambda ctx: fake)
    assert [k for k in ledger(run["id"]) if k.startswith("tool:")] == ["tool:0", "tool:1", "tool:2"]
    assert sql("SELECT attempts, valid FROM app.model_calls WHERE run_id=%s AND call_key='decide:3'", run["id"]) == [(2, False)]
    assert "지금 근거로 finish" in fake.calls[4][0]["content"]


def test_reading_a_part_of_known_lines_is_not_new_evidence(client, snapshot):
    run = new_run(client, snapshot)
    fake = FakeModel.from_outputs([HYP, d(action="read_source", target_alias="S1", line_start=5, line_end=9), d(action="finish"), DIAG_NO])
    drain(lambda ctx: fake)
    rows = sql("SELECT start_line, end_line FROM app.evidence e JOIN app.source_versions s ON s.id=e.source_version_id WHERE run_id=%s "
               "AND s.path='tests/test_report.py' ORDER BY 1", run["id"])
    assert (5, 9) not in rows and (4, 12) in rows
    assert "새 근거 없음 (이미 있는 근거" in fake.calls[2][1]["content"]


def test_short_database_outage_replays_the_job_instead_of_failing_the_run(client, snapshot):
    run = new_run(client, snapshot)

    class Drops(FakeModel):
        async def generate_json(self, messages, schema):
            if len(self.calls) == 1:   # second model call: the connection is gone
                raise psycopg.OperationalError("server closed the connection unexpectedly")
            return await super().generate_json(messages, schema)

    with pytest.raises(psycopg.OperationalError):   # main() catches this and waits for the database
        drain(lambda ctx: Drops.from_outputs([HYP]))
    assert client.get(f"/api/v1/runs/{run['id']}").json()["run"]["status"] == "running"
    assert sql("SELECT status FROM app.jobs WHERE run_id=%s", run["id"]) == [("running",)]
    sql("UPDATE app.jobs SET lease_expires_at=now() - interval '1 second' WHERE run_id=%s", run["id"])
    drain(lambda ctx: FakeModel.from_outputs([d(action="finish"), DIAG_OK]))   # the hypothesis is not asked for again
    assert client.get(f"/api/v1/runs/{run['id']}").json()["run"]["status"] == "completed"
    assert ledger(run["id"]).count("hypothesize") == 1


def test_repeated_database_loss_is_recorded_as_failed(client, snapshot):
    run = new_run(client, snapshot)
    sql("UPDATE app.jobs SET attempts=9 WHERE run_id=%s", run["id"])

    class Gone(FakeModel):
        async def generate_json(self, messages, schema):
            raise psycopg.OperationalError("gone")

    drain(lambda ctx: Gone())
    r = client.get(f"/api/v1/runs/{run['id']}").json()["run"]
    assert r["status"] == "failed" and r["error"]["code"] == "DATABASE_NOT_READY" and validate("RunSummary", r) == []
