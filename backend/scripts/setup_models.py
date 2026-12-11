"""`make setup-models`: the ONLY command that downloads models.

Steps (each recorded, nothing invented):
 1. Pull qwen3:8b-q4_K_M into the project's dedicated Ollama server (11435, own model dir).
 2. Copy it to the project alias and read the full digest from /api/tags.
 3. Download Qwen3 tokenizer/config files only (no generation weights) and fingerprint them.
 4. Run the capability gate through the real ChatOllama path, then measure cold/warm.
 5. Write .agent-service/model-lock.json: status "resolved" only if the gate passes;
    otherwise "gate_failed" (inference stays blocked) and report the failing cases.

The E5 embedding model is downloaded by the same command (setup_embeddings.py).
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from agent_service.core.config import get_settings
from agent_service.core.hashing import files_fingerprint, sha256_hex
from agent_service.llm.capability import dumps, measure, run_gate_sync
from agent_service.llm.lock import ModelLock, normalize_digest
from agent_service.llm.ollama_client import probe, safe_client
from agent_service.llm.ollama_model import OllamaJsonModel

TOKENIZER_FILES = ["tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt", "config.json", "generation_config.json"]


def main() -> int:
    s = get_settings()
    m = s.model
    res = probe(m.base_url)
    if not res.reachable:
        print("전용 모델 서버가 꺼져 있습니다. 먼저 make model-up", file=sys.stderr)
        return 1
    print(f"Ollama {res.version} @ {m.base_url}")

    with safe_client(m.base_url, timeout=None) as c:  # pull can take long; streaming progress
        print(f"pull {m.source_tag} …")
        with c.stream("POST", "/api/pull", json={"model": m.source_tag, "stream": True}) as r:
            r.raise_for_status()
            last = ""
            for line in r.iter_lines():
                if not line:
                    continue
                ev = json.loads(line)
                if "error" in ev:
                    print("pull 실패:", ev["error"], file=sys.stderr)
                    return 1
                st = ev.get("status", "")
                if st != last:
                    print("  ", st)
                    last = st
        c.post("/api/copy", json={"source": m.source_tag, "destination": m.local_alias}).raise_for_status()
        tags = c.get("/api/tags").json()["models"]
        show = c.post("/api/show", json={"model": m.local_alias}).json()

    entry = next(t for t in tags if t["name"] == m.local_alias)
    src = next(t for t in tags if t["name"] == m.source_tag)
    digest = normalize_digest(entry["digest"])
    assert len(digest) == 64, "전체 digest가 아닙니다"
    if normalize_digest(src["digest"]) != digest:
        print("원본 태그와 별칭 digest가 다릅니다", file=sys.stderr)
        return 1
    print("digest", digest)

    from huggingface_hub import HfApi, hf_hub_download

    tok_dir = s.path(m.tokenizer_local_path)
    tok_dir.mkdir(parents=True, exist_ok=True)
    info = HfApi().model_info("Qwen/Qwen3-8B")
    revision = info.sha
    got = []
    for f in TOKENIZER_FILES:
        try:
            hf_hub_download("Qwen/Qwen3-8B", f, revision=revision, local_dir=tok_dir)
            got.append(f)
        except Exception as exc:  # file may not exist in the repo
            print(f"  tokenizer 파일 {f} 없음: {type(exc).__name__}")
    tcfg = json.loads((tok_dir / "tokenizer_config.json").read_text())
    chat_template = tcfg.get("chat_template") or ""

    lock_path = s.path(m.lock_file)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = {
        "schema_version": 1,
        "status": "candidate",
        "ollama": {
            "source_tag": m.source_tag,
            "local_alias": m.local_alias,
            "manifest_digest": digest,
            "runtime_version": res.version,
            "quantization": (show.get("details") or {}).get("quantization_level"),
            "parameter_size": (show.get("details") or {}).get("parameter_size"),
            "ollama_template_sha256": sha256_hex((show.get("template") or "").encode()),
            "verified_at": None,
        },
        "tokenizer": {
            "repository": "Qwen/Qwen3-8B",
            "revision": revision,
            "files": got,
            "files_fingerprint": files_fingerprint(tok_dir, got),
            "chat_template_fingerprint": sha256_hex(chat_template.encode()),
        },
        # Keep an existing E5 lock (written by setup_embeddings.py); otherwise unresolved.
        "embedding": (json.loads(lock_path.read_text()).get("embedding") if lock_path.exists() else None)
        or {"model_id": s.embedding.model_id, "revision": None, "files_fingerprint": None, "pipeline_fingerprint": None, "verified_at": None},
        "runtime_benchmark_completed": False,
    }
    lock_path.write_text(dumps(lock))

    gate = run_gate_sync(OllamaJsonModel(s, ModelLock(lock), cold=True, allow_candidate=True))
    bench = measure(s, m.local_alias)
    out_dir = Path(__file__).resolve().parents[1] / "eval" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    (out_dir / f"m0-model-{stamp}.json").write_text(dumps({"model": m.local_alias, "digest": digest, "gate": gate, "benchmark": bench}))

    lock["status"] = "resolved" if gate["passed"] else "gate_failed"
    lock["ollama"]["verified_at"] = datetime.now(UTC).isoformat()
    lock["runtime_benchmark_completed"] = True
    lock["capability_gate"] = {"valid": gate["valid"], "total": gate["total"], "threshold": gate["threshold"], "record": f"eval/results/m0-model-{stamp}.json"}
    lock_path.write_text(dumps(lock))
    print(f"gate {gate['valid']}/{gate['total']} → lock status {lock['status']}")
    for c in gate["cases"]:
        if not c["valid"]:
            print("  실패:", c["case"], c["errors"][-1:] if c["errors"] else "")
    return 0 if gate["passed"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
