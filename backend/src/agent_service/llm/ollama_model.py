"""Real local 8B adapter (ChatOllama → dedicated server on 127.0.0.1:11435).

Every call path first verifies the lock and the alias digest reported by /api/tags.
Request options pin num_ctx/num_predict/keep_alive and `reasoning=False` (ChatOllama
name for Ollama's native `think=false`). No proxy, no redirects, loopback only.
"""

from __future__ import annotations

from typing import Any

import httpx

from agent_service.core.config import Settings
from agent_service.core.errors import AgentServiceError, Code
from agent_service.llm.lock import (
    ModelLock,
    load_lock,
    require_resolved,
    verify_tag_digest,
)
from agent_service.llm.ollama_client import probe


class OllamaJsonModel:
    is_fake = False

    def __init__(self, settings: Settings, lock: ModelLock | None = None, cold: bool = False, allow_candidate: bool = False,
                 num_predict: int | None = None, timeout: float | None = None):
        """allow_candidate is used only by setup-models' capability gate, before the lock is resolved."""
        self.settings = settings
        lock = lock or load_lock(settings.path(settings.model.lock_file))
        self.lock = lock if (allow_candidate and lock is not None and lock.digest) else require_resolved(lock)
        self.allow_candidate = allow_candidate
        self.model_id = f"{self.lock.alias}@{self.lock.digest}"
        self.timeout = timeout or (settings.model.cold_timeout_seconds if cold else settings.model.warm_timeout_seconds)
        self.num_predict = num_predict or settings.model.output_max_tokens
        self.last_metadata: dict[str, Any] = {}
        self._chat = None
        from agent_service.llm.cancel_guard import path_for

        self.guard_path = path_for(settings.path(settings.app.data_dir))

    async def confirm_idle(self, timeout: float = 20.0) -> bool:
        """1-token request on the same serialized server: it can only complete after any earlier
        (cancelled) generation finished. Read-only; never restarts or reconfigures the server."""
        from agent_service.llm.ollama_client import safe_async_client

        try:
            async with safe_async_client(self.settings.model.base_url, timeout) as c:
                r = await c.post("/api/generate", json={"model": self.lock.alias, "prompt": "ok", "stream": False, "think": False,
                                                        "keep_alive": self.settings.model.keep_alive, "options": {"num_predict": 1, "temperature": 0}})
                return r.status_code == 200 and r.json().get("done") is True
        except (httpx.HTTPError, ValueError):
            return False

    def verify(self) -> str:
        res = probe(self.settings.model.base_url)
        if not res.reachable:
            raise AgentServiceError(Code.MODEL_UNAVAILABLE, "전용 모델 서버(11435)에 연결할 수 없습니다.", retryable=True, http_status=503)
        return verify_tag_digest(self.lock, res.tags or [], allow_candidate=self.allow_candidate)

    def _client(self):
        if self._chat is None:
            from langchain_ollama import ChatOllama

            m = self.settings.model
            self._chat = ChatOllama(
                model=self.lock.alias,
                base_url=m.base_url,
                reasoning=False,
                temperature=m.temperature,
                num_ctx=m.context_tokens,
                num_predict=self.num_predict,
                keep_alive=m.keep_alive,
                client_kwargs={"timeout": self.timeout, "trust_env": False, "follow_redirects": False},
            )
        return self._chat

    async def generate_json(self, messages: list[dict[str, str]], schema: dict[str, Any]) -> str:
        self.verify()
        runnable = self._client().with_structured_output(schema, method="json_schema", include_raw=True)
        try:
            result = await runnable.ainvoke([(m["role"], m["content"]) for m in messages])
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise AgentServiceError(Code.MODEL_TIMEOUT, "모델 응답 시간이 제한을 넘었습니다.", retryable=True, http_status=504) from exc
        except (httpx.TransportError, ConnectionError) as exc:
            raise AgentServiceError(Code.MODEL_UNAVAILABLE, "모델 서버 연결이 끊겼습니다.", retryable=True, http_status=503) from exc
        raw = result.get("raw")
        content = getattr(raw, "content", "") if raw is not None else ""
        meta = getattr(raw, "response_metadata", {}) or {}
        self.last_metadata = {k: meta.get(k) for k in ("done_reason", "prompt_eval_count", "eval_count", "eval_duration", "load_duration", "total_duration")}
        if meta.get("done_reason") == "length":
            # Truncated by num_predict: never treat as a valid result (LLM-04).
            return content + "\u0000TRUNCATED"
        return content if isinstance(content, str) else str(content)
