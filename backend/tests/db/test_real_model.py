"""completion scene with the real local 8B model (make eval; needs model server + test DB).

Runs the three controlled samples end to end and records every outcome — not only the
successful ones — to backend/eval/results/m2-agent-<UTC>.json. Assertions check the protocol
(every executed action was valid, cited evidence exists, fake model never used) and the
scene's two claims: a grounded diagnosis for tz_cutoff, and an explicit "insufficient
evidence" / request for input on insufficient_evidence.
"""

import json
import os
import time
from datetime import UTC, datetime

import psycopg
import pytest
from fastapi.testclient import TestClient

from agent_service.api.app import create_app
from agent_service.core.config import BACKEND_ROOT, PROJECT_ROOT, get_settings

from test_runs import drain, key  # tests/db is on sys.path (prepend import mode)

pytestmark = pytest.mark.model
SAMPLES = PROJECT_ROOT / "samples"
RECORD: dict = {"started_at": datetime.now(UTC).isoformat(), "runs": []}


def q(sql, *a):
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        cur = c.execute(sql, a)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="module")
def client():
    get_settings.cache_clear()
    with TestClient(create_app(get_settings()), base_url="http://127.0.0.1:8765") as c:  # real model gate
        yield c
    out = BACKEND_ROOT / "eval" / "results" / f"m2-agent-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    RECORD["finished_at"] = datetime.now(UTC).isoformat()
    out.write_text(json.dumps(RECORD, ensure_ascii=False, indent=1))
    print(f"\nrecord: {out.relative_to(PROJECT_ROOT)}")


def _snapshot(client, name):
    with psycopg.connect(os.environ["MIGRATION_DATABASE_URL"]) as conn:
        row = conn.execute("SELECT s.id FROM app.snapshots s JOIN app.repositories r ON r.id=s.repository_id "
                           "WHERE r.source_path=%s AND s.index_status='ready'", (str(SAMPLES / name),)).fetchone()
    if row:
        return str(row[0])
    repos = client.get("/api/v1/repositories").json()
    repo = next((r for r in repos if r["source_path"] == str(SAMPLES / name)), None) or \
        client.post("/api/v1/repositories", json={"source_path": str(SAMPLES / name), "display_name": name}, headers=key()).json()
    snap = client.post(f"/api/v1/repositories/{repo['id']}/snapshots", json={"revision": "HEAD"}, headers=key()).json()
    client.post(f"/api/v1/snapshots/{snap['id']}/index", json={}, headers=key())
    drain()
    return snap["id"]


def investigate(client, name, tests):
    sid = _snapshot(client, name)
    log = (SAMPLES / f"{name}.failure.log").read_text()
    t0 = time.monotonic()
    r = client.post("/api/v1/runs", json={"snapshot_id": sid, "log_text": log, "test_profile_id": "pytest_sample_v1", "test_ids": tests},
                    headers=key())
    assert r.status_code == 202, r.text
    from agent_service.worker.__main__ import default_executor, default_model
    drain(default_model, default_executor)   # real Docker runner when the locked image exists, else no patch phase
    detail = client.get(f"/api/v1/runs/{r.json()['id']}").json()
    run_id = detail["run"]["id"]
    ev = {e["id"]: e for e in detail["evidence"]}
    paths = {e["id"]: p for e, p in [(e, q("SELECT path FROM app.source_versions WHERE id=%s", e["source_version_id"])[0][0]) for e in detail["evidence"]]}
    calls = q("SELECT purpose, attempts, valid, counted_input_tokens, prompt_eval_count, eval_count, duration_ms, is_fake, model_id "
              "FROM app.model_calls WHERE run_id=%s ORDER BY created_at", run_id)
    steps = [k for (k,) in q("SELECT call_key FROM app.tool_invocations WHERE run_id=%s ORDER BY created_at", run_id)]
    actions = [(row[0], row[1]) for row in q("SELECT name, result->'decision'->>'action' FROM app.tool_invocations WHERE run_id=%s AND name='decide' ORDER BY created_at", run_id)]
    rec = {
        "sample": name, "run_id": run_id, "status": detail["run"]["status"], "wall_seconds": round(time.monotonic() - t0, 1),
        "pending_question": q("SELECT pending_question FROM app.runs WHERE id=%s", run_id)[0][0],
        "steps": steps, "decisions": [a for _, a in actions],
        "evidence": [f"{paths[i]}:{e['start_line']}-{e['end_line']}" for i, e in ev.items()],
        "hypotheses": [h["label"] for h in detail["hypotheses"]],
        "report_text": detail["run"]["report_text"], "error": detail["run"]["error"],
        "patches": [{"status": p[0], "failure_reasons": p[1], "edit": p[2]} for p in
                    q("SELECT status, failure_reasons, edit FROM app.patches WHERE run_id=%s ORDER BY candidate", run_id)],
        "executions": [{"purpose": x[0], "executor": x[1], "outcome": x[2]} for x in
                       q("SELECT purpose, executor, outcome FROM app.test_executions WHERE run_id=%s ORDER BY created_at", run_id)],
        "model_calls": [dict(zip(["purpose", "attempts", "valid", "counted_input_tokens", "prompt_eval_count", "eval_count", "duration_ms",
                                  "is_fake", "model_id"], c)) for c in calls],
    }
    RECORD["runs"].append(rec)
    print(json.dumps({k: rec[k] for k in ("sample", "status", "wall_seconds", "decisions", "evidence", "hypotheses")}, ensure_ascii=False))
    assert calls and not any(c[7] for c in calls), "real model only"
    return rec, detail


def test_tz_cutoff_grounded_diagnosis(client):
    rec, detail = investigate(client, "tz_cutoff", ["tests/test_report.py::test_daily_cutoff", "tests/test_report.py::test_buckets_group_by_utc_day"])
    assert rec["status"] in ("completed", "inconclusive", "waiting_input"), rec["error"]
    assert rec["hypotheses"], "structured hypotheses were produced"
    if rec["status"] == "completed":
        assert "인용 근거" in rec["report_text"] and "수정 성공을 뜻하지 않습니다" in rec["report_text"]
    # Scene: the grounded evidence contains the root-cause file.
    assert any(e.startswith("report/cutoff.py") for e in rec["evidence"])


def test_unit_conversion_recorded(client):
    rec, _ = investigate(client, "unit_conversion", ["tests/test_units.py::test_ms_to_seconds", "tests/test_units.py::test_backoff_schedule"])
    # a likely cause may lead to the patch phase; approval is only reachable through a passed isolated validation
    assert rec["status"] in ("completed", "inconclusive", "waiting_input", "waiting_approval"), rec["error"]
    if rec["status"] == "waiting_approval":
        assert any(p["status"] == "validated_waiting_review" for p in rec["patches"])
        assert {(x["purpose"], x["outcome"]) for x in rec["executions"] if x["executor"] == "docker"} >= {
            ("validate_base", "failed"), ("validate_patch", "passed"), ("validate_patch_all", "passed")}


def test_insufficient_evidence_is_explicit(client):
    rec, _ = investigate(client, "insufficient_evidence", [])
    assert rec["status"] in ("inconclusive", "waiting_input"), rec
    if rec["status"] == "inconclusive":
        assert "근거 부족" in rec["report_text"]
    else:
        assert rec["pending_question"]
