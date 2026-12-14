"""Chat with the local model: POST /chat streams the answer as server-sent events.

Nothing is stored: the browser keeps the conversation. With a snapshot, the question is first
searched in that snapshot (the same hybrid search the investigation uses) and the excerpts are
given to the model as cited data.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool

from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.llm import chat as chat_mod
from agent_service.llm.budget import count_tokens
from agent_service.llm.factory import make_model
from agent_service.retrieval import search as search_mod
from agent_service.storage import store

router = APIRouter()
SOURCE_LIMIT = 4


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=chat_mod.MAX_CHARS)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messages: list[Turn] = Field(min_length=1, max_length=chat_mod.MAX_TURNS)
    snapshot_id: str | None = None

    @field_validator("messages")
    @classmethod
    def _ends_with_question(cls, v: list[Turn]) -> list[Turn]:
        if v[-1].role != "user" or not v[-1].content.strip():
            raise ValueError("마지막 메시지는 사용자 질문이어야 합니다.")
        return v


def _event(kind: str, **data) -> str:
    return f"data: {json.dumps({'type': kind, **data}, ensure_ascii=False)}\n\n"


async def _sources(request: Request, snapshot_id: str, question: str) -> list[chat_mod.Source]:
    ctx = request.app.state.ctx
    ctx.require_db()
    try:
        sid = str(uuid.UUID(snapshot_id))
    except ValueError as exc:
        raise AgentServiceError(Code.NOT_FOUND, "형식이 맞지 않는 ID입니다.", details=[ErrorDetail("snapshot_id", "uuid", snapshot_id[:60])], http_status=404) from exc
    emb = await run_in_threadpool(ctx.embedder)
    r = ctx.settings.retrieval
    async with ctx.app_pool.connection() as conn:
        snap = await store.get_snapshot(conn, sid)
        if snap.get("index_status") != "ready":
            raise AgentServiceError(Code.VALIDATION_FAILED, "아직 검색 준비(색인)가 끝나지 않은 커밋입니다.", http_status=409,
                                    details=[ErrorDetail("index_status", "ready", str(snap.get("index_status")))])
        hits = await search_mod.search(conn, sid, question[:300], emb, keyword_n=r.keyword_candidates, semantic_n=r.semantic_candidates,
                                       rrf_k=r.rrf_k, limit=SOURCE_LIMIT)
    return [chat_mod.Source(f"S{i}", h.source_version_id, h.path, h.start_line, h.end_line, h.body) for i, h in enumerate(hits, 1)]


@router.post("/chat")
async def chat(body: ChatRequest, request: Request):
    settings = request.app.state.settings
    model = make_model(settings)                    # refuses an unresolved lock
    await run_in_threadpool(model.verify)           # the served alias must still have the locked digest
    history = [{"role": t.role, "content": t.content} for t in body.messages]
    sources = await _sources(request, body.snapshot_id, history[-1]["content"]) if body.snapshot_id else []
    tok_dir = settings.path(settings.model.tokenizer_local_path)
    count = (lambda m: count_tokens(tok_dir, m)) if (tok_dir / "tokenizer.json").exists() else chat_mod.rough_count
    fitted = chat_mod.fit(history, sources, count, settings.model.input_target_tokens)

    async def gen():
        yield _event("start", model_id=model.model_id, dropped_turns=fitted.dropped_turns,
                     sources=[s.as_dict() for s in fitted.sources])
        try:
            async for kind, value in chat_mod.stream_reply(settings, model, fitted.messages):
                if kind == "delta":
                    yield _event("delta", text=value)
                else:
                    yield _event("done", **value, input_tokens=fitted.input_tokens)
        except AgentServiceError as exc:
            yield _event("error", code=exc.code, message=exc.message, retryable=exc.retryable)
        except asyncio.CancelledError:
            raise   # the browser went away; stream_reply has marked the model server for confirmation

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
