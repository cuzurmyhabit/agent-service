"""Long evaluation on the synthetic corpus (eval/cases.json, eval/corpus_queries.json).

`make eval-corpus-retrieval` (DB + E5, no LLM): Recall@5 / MRR of hybrid search on 40 queries.
`make eval-corpus` (DB + real local 8B + Docker runner): 25 investigations — 20 injected bugs,
5 failures whose cause is outside the repository. Nothing is answered for the model (no human in
the loop); a run that stops to ask is measured where it stopped.

Metric definitions (also written into the record):
* cause_top3: the root-cause file is cited by the primary hypothesis or by one of the first
  three hypotheses (H1..H3 order, primary first).
* cause_top1: cited by the primary hypothesis.
* evidence_hit: any grounded evidence item is in the root-cause file.
* insufficient_ok: an insufficient case ends `inconclusive` or `waiting_input` and no patch passed
  validation. A `completed` likely-cause verdict there is a false claim.
* patch_validated: a patch passed the isolated Docker validation (base fails, patched passes, no
  regression). It is never applied here.
Every run is recorded, including failures, before any target is asserted. EVAL_CASES=id,id runs a subset.
"""

import json
import os
import sys
import time
from datetime import UTC, datetime

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg_pool import PoolTimeout

from agent_service.api.app import create_app
from agent_service.core.config import BACKEND_ROOT, PROJECT_ROOT, get_settings
from agent_service.worker.__main__ import LEASE_SECONDS

from test_runs import drain, key  # tests/db is on sys.path (prepend import mode)

sys.path.insert(0, str(BACKEND_ROOT / "eval"))
import harness as H  # noqa: E402

pytestmark = pytest.mark.eval_long
OUT = BACKEND_ROOT / "eval" / "results"


def q(sql, *a):
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        cur = c.execute(sql, a)
        return cur.fetchall() if cur.description else None


def stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


@pytest.fixture(scope="module")
def client():
    get_settings.cache_clear()
    with TestClient(create_app(get_settings()), base_url="http://127.0.0.1:8765") as c:
        yield c


def snapshot(client, path, name) -> str:
    repo = client.post("/api/v1/repositories", json={"source_path": str(path), "display_name": name}, headers=key())
    assert repo.status_code in (200, 201), repo.text
    snap = client.post(f"/api/v1/repositories/{repo.json()['id']}/snapshots", json={"revision": "HEAD"}, headers=key()).json()
    client.post(f"/api/v1/snapshots/{snap['id']}/index", json={}, headers=key())
    drain()
    st = client.get(f"/api/v1/snapshots/{snap['id']}").json()["index_status"]
    assert st == "ready", st
    return snap["id"]


def test_corpus_retrieval(client, tmp_path_factory):
    base = tmp_path_factory.mktemp("corpus")
    snaps = {r: snapshot(client, H.materialize({"id": r, "repo": r, "path": None}, base / r), f"eval-{r}") for r in ("shop", "telemetry")}
    rows = []
    for qu in H.queries():
        t0 = time.monotonic()
        r = client.get(f"/api/v1/snapshots/{snaps[qu['repo']]}/search", params={"q": qu["q"], "limit": 5}).json()
        paths = [h["path"] for h in r["hits"]]
        rank = next((i + 1 for i, p in enumerate(paths) if p in qu["expect"]), None)
        rows.append({"repo": qu["repo"], "q": qu["q"], "expect": qu["expect"], "top5": paths, "first_relevant_rank": rank,
                     "ms": int((time.monotonic() - t0) * 1000), "embedding_fingerprint": r["embedding_fingerprint"]})
    hits = sum(1 for r in rows if r["first_relevant_rank"])
    korean = [r for r in rows if any("가" <= ch <= "힣" for ch in r["q"])]
    rec = {"kind": "corpus-retrieval", "synthetic": True, "queries": len(rows), "hits": hits, "recall_at_5": round(hits / len(rows), 3),
           "mrr": round(sum(1 / r["first_relevant_rank"] for r in rows if r["first_relevant_rank"]) / len(rows), 3),
           "korean": {"queries": len(korean), "hits": sum(1 for r in korean if r["first_relevant_rank"])},
           "files_per_repo": {r: sum(1 for p in (H.CORPUS / r).rglob("*") if p.is_file()) for r in ("shop", "telemetry")}, "rows": rows}
    dst = OUT / f"corpus-retrieval-{stamp()}.json"
    dst.write_text(json.dumps(rec, ensure_ascii=False, indent=1))
    print(f"\nRecall@5 {hits}/{len(rows)} MRR {rec['mrr']} → {dst.relative_to(PROJECT_ROOT)}")
    for r in rows:
        if not r["first_relevant_rank"]:
            print("  miss:", r["q"], r["top5"])
    assert rec["recall_at_5"] >= 0.8, "초기 목표 Recall@5 80%"


def _diagnosis(run_id):
    rows = q("SELECT result FROM app.tool_invocations WHERE run_id=%s AND result ? 'diagnosis' ORDER BY created_at DESC LIMIT 1", run_id)
    return rows[0][0]["diagnosis"] if rows else None


@pytest.mark.model
def test_corpus_cases(client, tmp_path_factory):
    from agent_service.worker.__main__ import default_executor, default_model

    want = {x for x in os.environ.get("EVAL_CASES", "").split(",") if x}
    cases = [c for c in H.cases() if not want or c["id"] in want]
    base = tmp_path_factory.mktemp("cases")
    record = {"kind": "corpus-cases", "synthetic": True, "started_at": datetime.now(UTC).isoformat(), "model": get_settings().model.local_alias, "temperature": get_settings().model.temperature,
              "definitions": __doc__.split("Metric definitions (also written into the record):")[1].strip(), "runs": []}
    dst = OUT / f"corpus-cases-{stamp()}.json"
    for case in cases:
        root = H.materialize(case, base / case["id"])
        log = H.failure_log(case, root)
        ids = [t for t in (H.failed_ids(log) or case["failing"]) if (root / t.split("::")[0]).is_file()][:20]
        sid = snapshot(client, root, f"eval-{case['id']}")
        t0 = time.monotonic()
        r = client.post("/api/v1/runs", json={"snapshot_id": sid, "log_text": log, "test_profile_id": "pytest_sample_v1", "test_ids": ids},
                        headers=key())
        assert r.status_code == 202, r.text
        for _ in range(5):   # like worker.main(): after a short DB outage the job is reclaimed once its lease ends
            try:
                drain(default_model, default_executor)
                if not q("SELECT 1 FROM app.jobs WHERE run_id=%s AND status='running'", r.json()["id"]):
                    break
            except (psycopg.OperationalError, PoolTimeout) as exc:
                print(json.dumps({"db_outage": case["id"], "error": type(exc).__name__}), flush=True)
            time.sleep(LEASE_SECONDS + 5)
        d = client.get(f"/api/v1/runs/{r.json()['id']}").json()
        run_id = d["run"]["id"]
        ev_path = {e["id"]: q("SELECT path FROM app.source_versions WHERE id=%s", e["source_version_id"])[0][0] for e in d["evidence"]}
        diag = _diagnosis(run_id) or {}
        alias = {h["id"]: a for h, (a,) in zip(d["hypotheses"], [q("SELECT alias FROM app.hypotheses WHERE id=%s", h["id"])[0] for h in d["hypotheses"]])}
        hyps = sorted(d["hypotheses"], key=lambda h: (alias[h["id"]] != diag.get("primary_hypothesis"), alias[h["id"]]))
        cites = [[ev_path.get(e) for e in h["evidence_ids"]] for h in hyps]
        cause = case.get("path")
        patches = [p[0] for p in q("SELECT status FROM app.patches WHERE run_id=%s ORDER BY candidate", run_id)]
        row = {"id": case["id"], "kind": case["kind"], "cause_path": cause, "run_id": run_id, "status": d["run"]["status"],
               "verdict": diag.get("verdict"), "wall_seconds": round(time.monotonic() - t0, 1), "test_ids": ids,
               "pending_question": q("SELECT pending_question FROM app.runs WHERE id=%s", run_id)[0][0],
               "hypotheses": [{"alias": alias[h["id"]], "label": h["label"], "cites": c} for h, c in zip(hyps, cites)],
               "evidence_paths": sorted(set(ev_path.values())), "patches": patches,
               "model_calls": q("SELECT count(*) FROM app.model_calls WHERE run_id=%s", run_id)[0][0],
               "executions": [x[0] for x in q("SELECT executor FROM app.test_executions WHERE run_id=%s", run_id)],
               "error": d["run"]["error"]}
        if cause:
            row |= {"cause_top1": bool(cites) and cause in cites[0], "cause_top3": any(cause in c for c in cites[:3]),
                    "evidence_hit": cause in row["evidence_paths"], "patch_validated": any(p in ("validated_waiting_review",) for p in patches)}
        else:
            row |= {"insufficient_ok": d["run"]["status"] in ("inconclusive", "waiting_input") and "validated_waiting_review" not in patches}
        record["runs"].append(row)
        dst.write_text(json.dumps(record, ensure_ascii=False, indent=1))   # written after every case, failures included
        print(json.dumps({k: row.get(k) for k in ("id", "status", "verdict", "cause_top3", "insufficient_ok", "patch_validated", "wall_seconds")},
                         ensure_ascii=False), flush=True)
    bugs = [r for r in record["runs"] if r["cause_path"]]
    ins = [r for r in record["runs"] if not r["cause_path"]]
    record["summary"] = {
        "bug_cases": len(bugs), "cause_top3": sum(r["cause_top3"] for r in bugs), "cause_top1": sum(r["cause_top1"] for r in bugs),
        "evidence_hit": sum(r["evidence_hit"] for r in bugs), "patch_validated": sum(r["patch_validated"] for r in bugs),
        "insufficient_cases": len(ins), "insufficient_ok": sum(r["insufficient_ok"] for r in ins),
        "wall_seconds": round(sum(r["wall_seconds"] for r in record["runs"]), 1)}
    record["finished_at"] = datetime.now(UTC).isoformat()
    dst.write_text(json.dumps(record, ensure_ascii=False, indent=1))
    print("\n", json.dumps(record["summary"], ensure_ascii=False), "→", dst.relative_to(PROJECT_ROOT))
    if not want:  # the initial target, checked only on the full set
        assert record["summary"]["cause_top3"] >= 14, "초기 목표: 원인 Top3 포함 14/20"
