"""Local E5-small CPU embeddings.

* Offline only: HF_HUB_OFFLINE / TRANSFORMERS_OFFLINE are forced before import and the
  model is loaded from the locked local folder with local_files_only=True. A missing
  cache raises an explicit error instead of downloading (RAG-04).
* E5 contract: "query: " / "passage: " prefixes, mean pooling over non-padding tokens,
  L2 normalisation, ≤ 512 tokens including prefix and metadata.
* The pipeline fingerprint covers model revision + file fingerprint + every preprocessing
  choice. Vectors from different fingerprints are never mixed (RAG-03, DB-02).
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.core.hashing import canonical_hash, files_fingerprint

QUERY_PREFIX = "query: "
PASSAGE_PREFIX = "passage: "
MAX_TOKENS = 512
DIMENSIONS = 384
CHUNKER_VERSION = "ast-md-lines/1"
METADATA_TEMPLATE = "path: {path}\nsymbol: {symbol}\n"


def force_offline() -> None:
    for k, v in {
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "HF_DATASETS_OFFLINE": "1",
        "TOKENIZERS_PARALLELISM": "false",
    }.items():
        os.environ[k] = v


@dataclass(frozen=True)
class EmbeddingLock:
    model_id: str
    revision: str
    files: list[str]
    files_fingerprint: str
    pipeline_fingerprint: str


def pipeline_spec(model_id: str, revision: str, files_fp: str) -> dict:
    return {
        "model_id": model_id,
        "revision": revision,
        "files_fingerprint": files_fp,
        "query_prefix": QUERY_PREFIX,
        "passage_prefix": PASSAGE_PREFIX,
        "pooling": "mean",
        "normalize": "l2",
        "max_tokens": MAX_TOKENS,
        "dimensions": DIMENSIONS,
        "chunker": CHUNKER_VERSION,
        "metadata_template": METADATA_TEMPLATE,
        "device": "cpu",
    }


def pipeline_fingerprint(model_id: str, revision: str, files_fp: str) -> str:
    return canonical_hash(pipeline_spec(model_id, revision, files_fp))


def load_embedding_lock(lock_file: Path) -> EmbeddingLock:
    if not lock_file.exists():
        raise AgentServiceError(Code.MODEL_NOT_LOCKED, "임베딩 모델 잠금이 없습니다. make setup-models를 실행하세요.", http_status=503)
    e = json.loads(lock_file.read_text())["embedding"]
    if not e.get("revision") or not e.get("pipeline_fingerprint"):
        raise AgentServiceError(Code.MODEL_NOT_LOCKED, "임베딩 모델 잠금이 미확정입니다.", http_status=503)
    return EmbeddingLock(e["model_id"], e["revision"], e["files"], e["files_fingerprint"], e["pipeline_fingerprint"])


class E5Embedder:
    def __init__(self, local_path: Path, lock: EmbeddingLock, batch_size: int = 8, verify_files: bool = True):
        force_offline()
        if not (local_path / "config.json").exists():
            raise AgentServiceError(
                Code.MODEL_MISSING, "로컬 E5 모델 파일이 없습니다. 다운로드하지 않고 중단합니다 (make setup-models).",
                details=[ErrorDetail("embedding.local_path", "downloaded model", str(local_path))], http_status=503,
            )
        if verify_files:
            actual = files_fingerprint(local_path, lock.files)
            if actual != lock.files_fingerprint:
                raise AgentServiceError(Code.MODEL_DIGEST_MISMATCH, "E5 파일 지문이 잠금과 다릅니다.", details=[ErrorDetail("files_fingerprint", lock.files_fingerprint, actual)], http_status=503)
        if pipeline_fingerprint(lock.model_id, lock.revision, lock.files_fingerprint) != lock.pipeline_fingerprint:
            raise AgentServiceError(Code.MODEL_DIGEST_MISMATCH, "E5 전처리 지문이 현재 코드와 다릅니다. 재색인이 필요합니다.", http_status=503)
        from sentence_transformers import SentenceTransformer

        self.model = SentenceTransformer(str(local_path), device="cpu", local_files_only=True)
        self.model.max_seq_length = MAX_TOKENS
        self._check_pooling()
        self.lock = lock
        self.fingerprint = lock.pipeline_fingerprint
        self.batch_size = batch_size
        self.tokenizer = self.model.tokenizer
        self._lock = threading.RLock()   # searches run in worker threads; the tokenizer is not re-entrant across threads

    def _check_pooling(self) -> None:
        pooling = [m for m in self.model if type(m).__name__ == "Pooling"]
        mode = getattr(pooling[0], "pooling_mode", None) if pooling else None  # sentence-transformers 6.x attribute
        if mode != "mean":
            raise AgentServiceError(Code.MODEL_PROTOCOL_INVALID, "E5 풀링이 mean이 아닙니다.", http_status=503)

    def count_tokens(self, text: str) -> int:
        with self._lock:
            return len(self.tokenizer(text, add_special_tokens=True, truncation=False)["input_ids"])

    def _encode(self, texts: list[str]):
        with self._lock:
            for t in texts:
                n = self.count_tokens(t)
                if n > MAX_TOKENS:
                    raise AgentServiceError(Code.CONTEXT_BUDGET_EXCEEDED, "E5 입력이 512토큰을 넘습니다.", details=[ErrorDetail("e5_tokens", "<= 512", str(n))])
            return self.model.encode(texts, batch_size=self.batch_size, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False)

    def embed_queries(self, queries: list[str]):
        return self._encode([QUERY_PREFIX + q for q in queries])

    def embed_passages(self, inputs: list[str]):
        """`inputs` must already be full passage inputs built by passage_input()."""
        for i in inputs:
            if not i.startswith(PASSAGE_PREFIX):
                raise ValueError("passage input without prefix")
        return self._encode(inputs)


def passage_input(path: str, symbol: str | None, body: str) -> str:
    return PASSAGE_PREFIX + METADATA_TEMPLATE.format(path=path, symbol=symbol or "-") + body


def fit_passage(path: str, symbol: str | None, body: str, count: Callable[[str], int]) -> str:
    """Passage input within the model limit. Chunks are cut at line ends, so one long line (a README
    paragraph, minified JSON) or a long heading can still exceed it: embed its beginning instead of
    refusing to index the whole repository. The stored chunk body is not shortened."""
    inp = passage_input(path, symbol, body)
    while count(inp) > MAX_TOKENS and (len(body) > 1 or (symbol and len(symbol) > 1)):
        if symbol and len(symbol) > 120:
            symbol = symbol[:120]
        else:
            body = body[: max(1, len(body) * 3 // 4)]
            if len(body) == 1:
                symbol = None
        inp = passage_input(path, symbol, body)
    return inp


_LOAD = threading.Lock()


def get_embedder(local_path: str, lock_file: str, batch_size: int = 8) -> E5Embedder:
    """One model per process: without the lock, searches that arrive during the first load would each load a copy."""
    with _LOAD:
        return _load_embedder(local_path, lock_file, batch_size)


@lru_cache(maxsize=1)
def _load_embedder(local_path: str, lock_file: str, batch_size: int) -> E5Embedder:
    return E5Embedder(Path(local_path), load_embedding_lock(Path(lock_file)), batch_size)
