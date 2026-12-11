"""Kapitsa adapter (runtime `kapitsa_macos`, config/app.kapitsa.yaml).

Kapitsa is an Apple-silicon inference engine with an OpenAI-compatible API and speculative
decoding (a DFlash block-diffusion drafter downloaded with the model). Same rules as the Ollama
adapter: loopback only, no proxy/redirects, an unresolved lock never allows inference, and the
installed files must match the lock before every call:

* the lock pins the Hugging Face revisions and the sha256 of every file in the model folder
  (weights, tokenizer, drafter, MTP head); `weights_fingerprint` is sha256 over (name, sha256);
* files are hashed once per process and re-hashed when their size or mtime changes;
* the server must list the locked API model name.

Generation: `response_format: json_schema` with `strict: true` (grammar-constrained, the same
contract as Ollama's `format`), temperature from config (0), thinking off through the chat template.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import httpx

from agent_service.core.config import Settings
from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.llm.lock import ModelLock, load_lock, require_resolved
from agent_service.llm.ollama_client import safe_async_client, safe_client

_HASHED: dict[str, tuple[int, int, str]] = {}   # path -> (size, mtime_ns, sha256), per process


def file_sha256(path: Path) -> str:
    st = path.stat()
    hit = _HASHED.get(str(path))
    if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
        return hit[2]
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    _HASHED[str(path)] = (st.st_size, st.st_mtime_ns, h.hexdigest())
    return h.hexdigest()


def folder_files(model_dir: Path) -> dict[str, str]:
    """Every regular file under the model folder (symlinks resolved), name -> sha256."""
    out = {}
    for p in sorted(model_dir.rglob("*")):
        if p.is_file() and not p.name.startswith("."):
            out[str(p.relative_to(model_dir))] = file_sha256(p.resolve())
    return out


def fingerprint(files: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(sorted(files.items())).encode()).hexdigest()


def verify_files(lock: ModelLock) -> str:
    sec = lock.section
    model_dir = Path(sec["model_dir"]).expanduser()
    if not model_dir.is_dir():
        raise AgentServiceError(Code.MODEL_MISSING, f"Kapitsa 모델 폴더가 없습니다: {model_dir}", http_status=503,
                              details=[ErrorDetail("model_dir", str(model_dir), None)])
    actual = folder_files(model_dir)
    fp = fingerprint(actual)
    if fp != lock.digest:
        changed = sorted(k for k in set(actual) | set(sec.get("files", {})) if actual.get(k) != sec.get("files", {}).get(k))
        raise AgentServiceError(Code.MODEL_DIGEST_MISMATCH, "Kapitsa 모델 파일이 잠금과 다릅니다. 모델 호출을 거절합니다.", http_status=503,
                              details=[ErrorDetail("weights_fingerprint", lock.digest, fp)] + [ErrorDetail(f"file:{k}", "locked", "changed") for k in changed[:5]])
    return fp


def probe_models(base_url: str, timeout: float = 3.0) -> list[str] | None:
    try:
        with safe_client(base_url, timeout) as c:
            r = c.get("/v1/models")
            r.raise_for_status()
            return [m.get("id") for m in r.json().get("data", [])]
    except (httpx.HTTPError, ValueError):
        return None


class KapitsaJsonModel:
    is_fake = False

    def __init__(self, settings: Settings, lock: ModelLock | None = None, cold: bool = False, allow_candidate: bool = False,
                 num_predict: int | None = None, timeout: float | None = None):
        self.settings = settings
        lock = lock or load_lock(settings.path(settings.model.lock_file))
        self.lock = lock if (allow_candidate and lock is not None and lock.digest) else require_resolved(lock)
        if self.lock.runtime != "kapitsa":
            raise AgentServiceError(Code.MODEL_NOT_LOCKED, "Kapitsa 설정에 Kapitsa 잠금이 아닌 파일이 지정됐습니다.", http_status=503)
        self.model_id = f"kapitsa:{self.lock.alias}@{self.lock.digest}"
        self.timeout = timeout or (settings.model.cold_timeout_seconds if cold else settings.model.warm_timeout_seconds)
        self.num_predict = num_predict or settings.model.output_max_tokens
        self.last_metadata: dict[str, Any] = {}

    def verify(self) -> str:
        ids = probe_models(self.settings.model.base_url)
        if ids is None:
            raise AgentServiceError(Code.MODEL_UNAVAILABLE, f"Kapitsa 서버({self.settings.model.base_url})에 연결할 수 없습니다.", retryable=True, http_status=503)
        if self.lock.alias not in ids:
            raise AgentServiceError(Code.MODEL_MISSING, f"Kapitsa 서버가 {self.lock.alias}를 제공하지 않습니다.", http_status=503,
                                  details=[ErrorDetail("model", self.lock.alias, ",".join(map(str, ids))[:200])])
        return verify_files(self.lock)

    def _body(self, messages: list[dict[str, str]], schema: dict[str, Any] | None, max_tokens: int) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.lock.alias, "messages": messages, "stream": False,
            "temperature": self.settings.model.temperature, "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": False}, "reasoning_effort": "none",
        }
        if schema is not None:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "agent_service", "schema": schema, "strict": True}}
        return body

    async def confirm_idle(self, timeout: float = 20.0) -> bool:
        try:
            async with safe_async_client(self.settings.model.base_url, timeout) as c:
                r = await c.post("/v1/chat/completions", json=self._body([{"role": "user", "content": "ok"}], None, 1))
                return r.status_code == 200 and bool(r.json().get("choices"))
        except (httpx.HTTPError, ValueError):
            return False

    async def generate_json(self, messages: list[dict[str, str]], schema: dict[str, Any]) -> str:
        self.verify()
        try:
            async with safe_async_client(self.settings.model.base_url, self.timeout) as c:
                r = await c.post("/v1/chat/completions", json=self._body(messages, schema, self.num_predict))
        except httpx.TimeoutException as exc:
            raise AgentServiceError(Code.MODEL_TIMEOUT, "모델 응답 시간이 제한을 넘었습니다.", retryable=True, http_status=504) from exc
        except (httpx.TransportError, ConnectionError) as exc:
            raise AgentServiceError(Code.MODEL_UNAVAILABLE, "모델 서버 연결이 끊겼습니다.", retryable=True, http_status=503) from exc
        if r.status_code != 200:
            raise AgentServiceError(Code.MODEL_UNAVAILABLE, f"Kapitsa 서버 오류 {r.status_code}", retryable=r.status_code >= 500, http_status=503,
                                  details=[ErrorDetail("response", "200", r.text[:300])])
        data = r.json()
        choice = (data.get("choices") or [{}])[0]
        usage = data.get("usage") or {}
        content = (choice.get("message") or {}).get("content") or ""
        self.last_metadata = {"done_reason": choice.get("finish_reason"), "prompt_eval_count": usage.get("prompt_tokens"),
                              "eval_count": usage.get("completion_tokens"), "timings": data.get("timings") or usage.get("timings")}
        if choice.get("finish_reason") == "length":
            return content + "\u0000TRUNCATED"   # never a valid result (LLM-04)
        return content
