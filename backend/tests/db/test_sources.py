"""integration: API + real PostgreSQL test DB + local E5 (skipped if E5 is not locked).

Covers repositories/snapshots idempotency, source content ranges, indexing through the
durable worker, Korean/English search, snapshot isolation (RAG-02), fingerprint mismatch
(DB-02/RAG-03), cache reuse, offline loading (RAG-04) and restart restore (RAG-05).
"""

import uuid
from pathlib import Path

import numpy as np
import psycopg
import pytest
from fastapi.testclient import TestClient

from agent_service.api.app import create_app
from agent_service.core.config import PROJECT_ROOT, get_settings

SAMPLES = PROJECT_ROOT / "samples"


def key() -> dict:
    return {"Idempotency-Key": f"test-{uuid.uuid4()}"}


@pytest.fixture(scope="module")
def client():
    get_settings.cache_clear()
    with TestClient(create_app(get_settings()), base_url="http://127.0.0.1:8765") as c:
        yield c


@pytest.fixture(scope="module")
def repo_id(client):
    if not (SAMPLES / "tz_cutoff" / ".git").exists():
        pytest.skip("make samples 먼저 실행")
    with psycopg.connect(__import__("os").environ["MIGRATION_DATABASE_URL"]) as conn:
        conn.execute("TRUNCATE rag.chunks, rag.embedding_cache, app.source_versions, app.artifact_revisions, app.snapshots, app.repositories, app.command_receipts, app.jobs CASCADE")
        conn.commit()
    r = client.post("/api/v1/repositories", json={"source_path": str(SAMPLES / "tz_cutoff"), "display_name": "tz_cutoff"}, headers=key())
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_repository_idempotency(client, repo_id):
    body = {"source_path": str(SAMPLES / "unit_conversion"), "display_name": "unit"}
    k = key()
    a = client.post("/api/v1/repositories", json=body, headers=k)
    b = client.post("/api/v1/repositories", json=body, headers=k)
    assert a.status_code == b.status_code == 201 and a.json() == b.json()
    c = client.post("/api/v1/repositories", json={**body, "display_name": "other"}, headers=k)
    assert c.status_code == 409 and c.json()["code"] == "IDEMPOTENCY_CONFLICT"


def test_missing_idempotency_key_rejected(client):
    r = client.post("/api/v1/repositories", json={"source_path": "/tmp", "display_name": "x"})
    assert r.status_code == 422


def test_snapshot_and_source_content(client, repo_id):
    r = client.post(f"/api/v1/repositories/{repo_id}/snapshots", json={"revision": "HEAD"}, headers=key())
    assert r.status_code == 201, r.text
    snap = r.json()
    detail = client.get(f"/api/v1/snapshots/{snap['id']}").json()
    paths = {s["path"]: s for s in detail["sources"]}
    assert "report/cutoff.py" in paths and "docs/reporting.md" in paths
    src = paths["report/cutoff.py"]
    c = client.get(f"/api/v1/sources/{src['id']}/content", params={"start_line": 6, "end_line": 9}).json()
    assert c["start_line"] == 6 and "fromtimestamp" in c["text"] and c["truncated"] is False
    past_eof = client.get(f"/api/v1/sources/{src['id']}/content", params={"start_line": 1, "end_line": 9999}).json()
    assert past_eof["end_line"] == src["line_count"] and past_eof["truncated"] is False
    bad = client.get(f"/api/v1/sources/{src['id']}/content", params={"start_line": 999})
    assert bad.status_code == 400
    same = client.post(f"/api/v1/repositories/{repo_id}/snapshots", json={"revision": snap["commit"]}, headers=key())
    assert same.json()["id"] == snap["id"]  # one immutable snapshot per commit


def _index(client, snapshot_id):
    import asyncio

    from agent_service.worker.__main__ import main as worker_main

    r = client.post(f"/api/v1/snapshots/{snapshot_id}/index", json={}, headers=key())
    assert r.status_code == 202
    asyncio.run(worker_main(once=True))
    job = client.get(f"/api/v1/jobs/{r.json()['id']}").json()
    assert job["status"] == "completed", job
    return job


@pytest.fixture(scope="module")
def indexed(client, repo_id):
    s = get_settings()
    lock = s.path(s.model.lock_file)
    if not lock.exists() or '"pipeline_fingerprint": null' in lock.read_text() or '"pipeline_fingerprint"' not in lock.read_text():
        pytest.skip("E5 잠금 없음 (make setup-models)")
    head = client.post(f"/api/v1/repositories/{repo_id}/snapshots", json={"revision": "HEAD"}, headers=key()).json()
    prev = client.post(f"/api/v1/repositories/{repo_id}/snapshots", json={"revision": "HEAD~1"}, headers=key()).json()
    _index(client, head["id"])
    _index(client, prev["id"])
    return head, prev


@pytest.mark.parametrize("q,path", [
    ("report_date", "report/cutoff.py"),
    ("timezone of the runner changes the report day", "report/cutoff.py"),
    ("보고 기준일은 UTC 자정", "docs/reporting.md"),
    ("시간대에 따라 날짜가 달라지는 문제", None),
])
def test_search_ko_en(client, indexed, q, path):  # RAG-01
    head, _ = indexed
    r = client.get(f"/api/v1/snapshots/{head['id']}/search", params={"q": q, "limit": 5})
    assert r.status_code == 200, r.text
    hits = r.json()["hits"]
    assert hits
    top_paths = [h["path"] for h in hits[:3]]
    if path:
        assert path in top_paths, top_paths
    else:
        assert {"report/cutoff.py", "docs/reporting.md"} & set(top_paths), top_paths
    src = client.get(f"/api/v1/sources/{hits[0]['source_version_id']}/content",
                     params={"start_line": hits[0]["start_line"], "end_line": hits[0]["end_line"]})
    assert src.status_code == 200 and src.json()["text"].strip()


def test_snapshot_isolation(client, indexed):  # RAG-02
    head, prev = indexed
    h = client.get(f"/api/v1/snapshots/{head['id']}/search", params={"q": "report_date", "limit": 3}).json()["hits"]
    p = client.get(f"/api/v1/snapshots/{prev['id']}/search", params={"q": "report_date", "limit": 3}).json()["hits"]
    body_h = next(x["body"] for x in h if x["symbol"] == "report_date")
    body_p = next(x["body"] for x in p if x["symbol"] == "report_date")
    assert "tz=timezone.utc" not in body_h and "tz=timezone.utc" in body_p
    with psycopg.connect(__import__("os").environ["DATABASE_URL"]) as conn:
        ids_h = {r[0] for r in conn.execute("SELECT source_version_id FROM rag.chunks WHERE snapshot_id=%s", (head["id"],))}
        ids_p = {r[0] for r in conn.execute("SELECT source_version_id FROM rag.chunks WHERE snapshot_id=%s", (prev["id"],))}
    assert ids_h.isdisjoint(ids_p)


def test_cache_reuse_counts_only_identical_inputs(client, indexed):
    head, prev = indexed
    with psycopg.connect(__import__("os").environ["DATABASE_URL"]) as conn:
        shared = conn.execute(
            "SELECT count(*) FROM rag.chunks a JOIN rag.chunks b ON a.input_hash=b.input_hash WHERE a.snapshot_id=%s AND b.snapshot_id=%s",
            (head["id"], prev["id"]),
        ).fetchone()[0]
        cache = conn.execute("SELECT count(*) FROM rag.embedding_cache").fetchone()[0]
        chunks = conn.execute("SELECT count(*) FROM rag.chunks").fetchone()[0]
    assert shared >= 1 and cache == chunks - shared


def test_fingerprint_mismatch_rejected(client, indexed):  # DB-02 / RAG-03
    head, _ = indexed
    with psycopg.connect(__import__("os").environ["MIGRATION_DATABASE_URL"]) as conn:
        fp = conn.execute("SELECT embedding_fingerprint FROM rag.chunks WHERE snapshot_id=%s LIMIT 1", (head["id"],)).fetchone()[0]
        other = "f" * 64
        conn.execute("INSERT INTO rag.embedding_pipelines SELECT %s, model_id, model_revision, files_fingerprint, dimensions, pipeline || '{\"chunker\":\"other\"}' FROM rag.embedding_pipelines WHERE fingerprint=%s ON CONFLICT DO NOTHING", (other, fp))
        conn.execute("UPDATE rag.chunks SET embedding_fingerprint=%s WHERE snapshot_id=%s", (other, head["id"]))
        conn.commit()
        try:
            r = client.get(f"/api/v1/snapshots/{head['id']}/search", params={"q": "report_date"})
            assert r.status_code == 409 and r.json()["code"] == "MODEL_DIGEST_MISMATCH"
        finally:
            conn.execute("UPDATE rag.chunks SET embedding_fingerprint=%s WHERE snapshot_id=%s", (fp, head["id"]))
            conn.commit()
        with pytest.raises(psycopg.errors.DataException):
            conn.execute("SELECT %s::ext.vector(384)", (np.zeros(383, dtype=np.float32).tolist(),))


def test_restart_restores_index(indexed):  # RAG-05: a fresh app process searches the stored index
    head, _ = indexed
    get_settings.cache_clear()
    with TestClient(create_app(get_settings()), base_url="http://127.0.0.1:8765") as c2:
        r = c2.get(f"/api/v1/snapshots/{head['id']}/search", params={"q": "report_date"})
    assert r.status_code == 200 and r.json()["hits"][0]["path"] == "report/cutoff.py"


def test_missing_local_model_does_not_download(tmp_path):  # RAG-04
    from agent_service.core.errors import AgentServiceError
    from agent_service.retrieval.embedding import E5Embedder, load_embedding_lock

    s = get_settings()
    with pytest.raises(AgentServiceError) as e:
        E5Embedder(Path(tmp_path), load_embedding_lock(s.path(s.model.lock_file)))
    assert e.value.code == "MODEL_MISSING"
