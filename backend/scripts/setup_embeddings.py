"""Download and lock the E5-small embedding model (part of `make setup-models`).

Only the files the Sentence Transformers CPU pipeline needs are fetched (no ONNX/OpenVINO).
Records revision, file fingerprint and pipeline fingerprint into model-lock.json.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime

from huggingface_hub import HfApi, snapshot_download

from agent_service.core.config import get_settings
from agent_service.core.hashing import files_fingerprint
from agent_service.llm.capability import dumps
from agent_service.retrieval.embedding import pipeline_fingerprint, pipeline_spec

ALLOW = [
    "config.json", "modules.json", "sentence_bert_config.json", "config_sentence_transformers.json",
    "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json", "sentencepiece.bpe.model",
    "model.safetensors", "1_Pooling/config.json",
]


def main() -> int:
    s = get_settings()
    e = s.embedding
    lock_path = s.path(s.model.lock_file)
    if not lock_path.exists():
        print("model-lock.json이 없습니다. 생성 모델 설치(setup_models.py)를 먼저 실행하세요.", file=sys.stderr)
        return 1
    dest = s.path(e.local_path)
    revision = HfApi().model_info(e.model_id).sha
    snapshot_download(e.model_id, revision=revision, local_dir=dest, allow_patterns=ALLOW)
    files = sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file() and not str(p.relative_to(dest)).startswith(".cache"))
    files_fp = files_fingerprint(dest, files)
    lock = json.loads(lock_path.read_text())
    lock["embedding"] = {
        "model_id": e.model_id,
        "revision": revision,
        "files": files,
        "files_fingerprint": files_fp,
        "pipeline_fingerprint": pipeline_fingerprint(e.model_id, revision, files_fp),
        "pipeline": pipeline_spec(e.model_id, revision, files_fp),
        "verified_at": datetime.now(UTC).isoformat(),
    }
    lock_path.write_text(dumps(lock))
    modules = json.loads((dest / "modules.json").read_text())
    pooling = json.loads((dest / "1_Pooling" / "config.json").read_text())
    print("E5 revision", revision)
    print("modules", [m["type"].rsplit(".", 1)[-1] for m in modules])
    print("pooling_mode_mean_tokens", pooling.get("pooling_mode_mean_tokens"))
    print("files", len(files), "fingerprint", files_fp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
