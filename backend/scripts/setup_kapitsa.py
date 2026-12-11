"""`make setup-kapitsa`: lock and gate the Kapitsa model (config/app.kapitsa.yaml).

The model itself is downloaded by `kapitsa pull 9b` (Kapitsa verifies every file against its
pinned checksums). This script downloads nothing. It:
 1. reads what the model name resolves to (`kapitsa pull --dry-run --json`: pinned HF revisions
    of the weights, MTP head and DFlash drafter);
 2. hashes every file in the model folder → `weights_fingerprint`;
 3. copies the model's own tokenizer files to `model.tokenizer_local_path` (input budget);
 4. runs the same capability gate as `make setup-models` (≥ 9/10 valid within one repair)
    through the real adapter against the running server (`make kapitsa-up`);
 5. writes `model.lock_file`: "resolved" only if the gate passes, else "gate_failed".
The Ollama lock (.agent-service/model-lock.json) is not touched; the E5 section is copied from it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from agent_service.core.config import BACKEND_ROOT, config_path, get_settings
from agent_service.core.hashing import files_fingerprint, sha256_hex
from agent_service.llm.capability import dumps, run_gate_sync
from agent_service.llm.kapitsa_model import KapitsaJsonModel, fingerprint, folder_files, probe_models
from agent_service.llm.lock import ModelLock

TOKENIZER_FILES = ["tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt", "config.json", "generation_config.json",
                   "chat_template.jinja"]


def main(name: str = "9b") -> int:
    s = get_settings()
    m = s.model
    if m.runtime != "kapitsa_macos":
        print(f"Kapitsa 설정이 아닙니다 ({config_path()}). AGENT_SERVICE_CONFIG=config/app.kapitsa.yaml 로 실행하세요.", file=sys.stderr)
        return 1
    version = subprocess.run(["kapitsa", "--version"], capture_output=True, text=True).stdout.strip()
    dry = subprocess.run(["kapitsa", "pull", name, "--dry-run", "--json"], capture_output=True, text=True)
    try:
        resolved = json.loads(dry.stdout[dry.stdout.index("{"):])
    except ValueError:
        print("kapitsa pull --dry-run --json 결과를 읽지 못했습니다:\n" + dry.stdout[-500:] + dry.stderr[-500:], file=sys.stderr)
        return 1
    model_dir = Path(resolved.get("dir") or "").expanduser()
    if not resolved.get("downloaded"):
        print(f"아직 내려받지 않았습니다. 먼저 kapitsa pull {name}", file=sys.stderr)
        return 1
    if not model_dir.is_dir():
        print(f"모델 폴더가 없습니다: {model_dir}. 먼저 kapitsa pull {name}", file=sys.stderr)
        return 1
    ids = probe_models(m.base_url)
    if ids is None or m.local_alias not in ids:
        print(f"Kapitsa 서버({m.base_url})가 {m.local_alias}를 제공하지 않습니다: {ids}. 먼저 make kapitsa-up", file=sys.stderr)
        return 1

    t0 = time.perf_counter()
    files = folder_files(model_dir)
    fp = fingerprint(files)
    print(f"{len(files)} files hashed in {time.perf_counter() - t0:.1f}s → {fp}")

    tok_dir = s.path(m.tokenizer_local_path)
    tok_dir.mkdir(parents=True, exist_ok=True)
    got = []
    for f in TOKENIZER_FILES:
        if (model_dir / f).is_file():
            shutil.copyfile(model_dir / f, tok_dir / f)
            got.append(f)
    tcfg = json.loads((tok_dir / "tokenizer_config.json").read_text()) if (tok_dir / "tokenizer_config.json").exists() else {}
    chat_template = tcfg.get("chat_template") or ((tok_dir / "chat_template.jinja").read_text() if (tok_dir / "chat_template.jinja").exists() else "")

    lock_path = s.path(m.lock_file)
    ollama_lock = s.path(".agent-service/model-lock.json")
    lock = {
        "schema_version": 1,
        "status": "candidate",
        "kapitsa": {
            "source_tag": m.source_tag,
            "local_alias": m.local_alias,
            "model_dir": str(model_dir),
            "resolved": resolved,
            "weights_fingerprint": fp,
            "files": files,
            "runtime_version": version,
            "verified_at": None,
        },
        "tokenizer": {"repository": "kapitsa model folder", "path": str(model_dir), "files": got,
                      "files_fingerprint": files_fingerprint(tok_dir, got), "chat_template_fingerprint": sha256_hex(chat_template.encode())},
        "embedding": json.loads(ollama_lock.read_text()).get("embedding") if ollama_lock.exists() else None,
        "runtime_benchmark_completed": False,
    }
    lock_path.write_text(dumps(lock))

    gate = run_gate_sync(KapitsaJsonModel(s, ModelLock(lock), cold=True, allow_candidate=True))
    out_dir = BACKEND_ROOT / "eval" / "results"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    record = f"eval/results/m0-kapitsa-{stamp}.json"
    (BACKEND_ROOT / record).write_text(dumps({"model": m.local_alias, "runtime": "kapitsa", "kapitsa_version": version, "weights_fingerprint": fp,
                                              "resolved": resolved, "gate": gate}))
    lock["status"] = "resolved" if gate["passed"] else "gate_failed"
    lock["kapitsa"]["verified_at"] = datetime.now(UTC).isoformat()
    lock["capability_gate"] = {"valid": gate["valid"], "total": gate["total"], "threshold": gate["threshold"], "record": record}
    lock_path.write_text(dumps(lock))
    print(f"gate {gate['valid']}/{gate['total']} (행동 일치 {gate['action_matches']}) → lock status {lock['status']} · {record}")
    for c in gate["cases"]:
        print(f"  {c['case']}: valid={c['valid']} attempts={c['attempts']} action={c['action']} {c['seconds']}s", c["errors"][-1:] if c["errors"] else "")
    return 0 if gate["passed"] else 3


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
