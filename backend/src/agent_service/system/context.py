"""Process-wide resources for the API and worker (pools, blob store, embedder)."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from agent_service.core.config import Settings
from agent_service.core.errors import AgentServiceError, Code, ErrorDetail
from agent_service.storage.db import check_readiness, make_app_pool


@dataclass
class AppContext:
    settings: Settings
    pool_size: int
    app_name: str = "agent-service-api"
    app_pool: object = None
    checkpoint_pool: object = None
    checkpointer: object = None
    _ready_at: float = 0.0
    _ready: bool = False
    _issues: list[str] = field(default_factory=list)

    @property
    def blob_root(self) -> Path:
        return self.settings.data_dir / "blobs"

    async def open(self) -> None:
        if self.settings.env_dsn("app"):
            self.app_pool = make_app_pool(self.settings, self.pool_size, app_name=self.app_name)
            await self.app_pool.open(wait=False)

    async def open_checkpointer(self) -> None:
        """Worker only: LangGraph AsyncPostgresSaver on its own pool (search_path=langgraph).
        setup() is not called here; it runs in the explicit migrate step."""
        if self.settings.env_dsn("checkpoint") and self.checkpointer is None:
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

            from agent_service.storage.db import make_checkpoint_pool

            self.checkpoint_pool = make_checkpoint_pool(self.settings)
            await self.checkpoint_pool.open(wait=False)
            self.checkpointer = AsyncPostgresSaver(self.checkpoint_pool)

    async def close(self) -> None:
        if self.checkpoint_pool is not None:
            await self.checkpoint_pool.close()
        if self.app_pool is not None:
            await self.app_pool.close()

    def require_db(self) -> None:
        """database_ready gate for every data endpoint (DB-01); cached for 5 s."""
        now = time.monotonic()
        if now - self._ready_at > 5 or not self._ready:
            r = check_readiness(self.settings)
            if not r.ready and self.app_pool is not None:  # one immediate re-check: never report a transient hiccup as "DB down"
                r = check_readiness(self.settings)
            if not r.ready:
                logging.getLogger("agent_service.db").warning("database not ready: %s", "; ".join(r.issues)[:300])
            self._ready, self._issues, self._ready_at = r.ready, r.issues, now
        if not self._ready or self.app_pool is None:
            raise AgentServiceError(Code.DATABASE_NOT_READY, "DB가 준비되지 않아 요청을 처리하지 않습니다.", retryable=True,
                                  details=[ErrorDetail("database", "ready", i) for i in self._issues[:3]], http_status=503)

    def embedder(self):
        from agent_service.retrieval.embedding import get_embedder

        s = self.settings
        return get_embedder(str(s.path(s.embedding.local_path)), str(s.path(s.model.lock_file)), s.embedding.batch_size)
