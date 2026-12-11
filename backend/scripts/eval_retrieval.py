"""`make eval-retrieval`: Recall@5 of hybrid search on the synthetic query set (eval/retrieval_queries.json).

Uses the running local API (127.0.0.1:8765): registers/indexes the three sample repos if they
are not there yet, runs every query once and writes backend/eval/results/retrieval-<UTC>.json.
Reports exactly what was measured; no threshold is asserted and nothing is extrapolated.
"""

import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
B = "http://127.0.0.1:8765/api/v1"


def call(method, path, body=None):
    req = urllib.request.Request(B + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "Idempotency-Key": f"eval-{uuid.uuid4()}", "Origin": "http://127.0.0.1:8765"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def snapshot_for(sample: str) -> str:
    src = str((ROOT / "samples" / sample).resolve())
    repo = next((r for r in call("GET", "/repositories") if r["source_path"] == src), None)
    if repo is None:
        repo = call("POST", "/repositories", {"source_path": src, "display_name": sample})
        repo["snapshots"] = []
    ready = [s for s in repo.get("snapshots", []) if s["index_status"] == "ready"]
    if ready:
        return ready[-1]["id"]
    snap = call("POST", f"/repositories/{repo['id']}/snapshots", {"revision": "HEAD"})
    call("POST", f"/snapshots/{snap['id']}/index", {})
    for _ in range(300):
        st = call("GET", f"/snapshots/{snap['id']}")["index_status"]
        if st == "ready":
            return snap["id"]
        if st == "failed":
            raise SystemExit(f"{sample}: 색인 실패")
        time.sleep(2)
    raise SystemExit(f"{sample}: 색인 시간 초과")


def main() -> int:
    qs = json.loads((BACKEND / "eval/retrieval_queries.json").read_text())
    try:
        snaps = {s: snapshot_for(s) for s in sorted({q["sample"] for q in qs["queries"]})}
    except urllib.error.URLError as exc:
        print(f"API에 연결할 수 없습니다 (make up 필요): {exc}")
        return 2
    rows, fp = [], None
    for q in qs["queries"]:
        t0 = time.monotonic()
        r = call("GET", f"/snapshots/{snaps[q['sample']]}/search?q={urllib.parse.quote(q['q'])}&limit=5")
        ms = int((time.monotonic() - t0) * 1000)
        fp = r["embedding_fingerprint"]
        paths = [h["path"] for h in r["hits"]]
        rank = next((i + 1 for i, p in enumerate(paths) if p in q["expect"]), None)
        rows.append({"sample": q["sample"], "q": q["q"], "expect": q["expect"], "top5": paths, "first_relevant_rank": rank, "ms": ms})
    hit = sum(1 for r in rows if r["first_relevant_rank"])
    out = {"measured_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "query_set": "eval/retrieval_queries.json (synthetic, 18)",
           "embedding_fingerprint": fp, "snapshots": snaps, "recall_at_5": round(hit / len(rows), 3), "hits": hit, "queries": len(rows),
           "mrr": round(sum(1 / r["first_relevant_rank"] for r in rows if r["first_relevant_rank"]) / len(rows), 3), "rows": rows,
           "note": qs["note"]}
    dst = BACKEND / "eval/results" / f"retrieval-{out['measured_at'].replace(':', '').replace('-', '')}.json"
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    print(f"Recall@5 {hit}/{len(rows)} = {out['recall_at_5']}  MRR {out['mrr']}  → {dst.relative_to(ROOT)}")
    for r in rows:
        if not r["first_relevant_rank"]:
            print("  놓침:", r["sample"], "|", r["q"], "→", r["top5"][:3])
    return 0


if __name__ == "__main__":
    import urllib.parse  # noqa: F401
    sys.exit(main())
