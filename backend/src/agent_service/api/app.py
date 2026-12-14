"""FastAPI application: /api/v1 + built frontend on the same origin (127.0.0.1:8765)."""

from __future__ import annotations

from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg_pool import PoolTimeout
from starlette.concurrency import run_in_threadpool

from agent_service import __version__
from agent_service.api.routes.chat import router as chat_router
from agent_service.api.routes.experiments import router as experiments_router
from agent_service.api.routes.impact import router as impact_router
from agent_service.api.routes.patches import router as patches_router
from agent_service.api.routes.runs import router as runs_router
from agent_service.api.routes.sources import router as sources_router
from agent_service.api.security import LocalBoundaryMiddleware, error_body
from agent_service.core.config import PROJECT_ROOT, Settings, get_settings
from agent_service.core.errors import AgentServiceError, Code
from agent_service.system.context import AppContext
from agent_service.system.health import health_payload

FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    ctx = AppContext(settings, settings.database.api_pool_max_size)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await ctx.open()
        try:
            yield
        finally:
            await ctx.close()

    app = FastAPI(title="Agent Service", version=__version__, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.ctx = ctx
    app.add_middleware(
        LocalBoundaryMiddleware, allowed_hosts=settings.app.allowed_hosts, allowed_origins=settings.app.allowed_origins
    )

    @app.exception_handler(AgentServiceError)
    async def _domain_error(_: Request, exc: AgentServiceError):
        return JSONResponse(
            error_body(exc.code, exc.message, exc.retryable, [d.as_dict() for d in exc.details]), status_code=exc.http_status
        )

    @app.exception_handler(psycopg.OperationalError)
    @app.exception_handler(PoolTimeout)
    async def _db_down(_: Request, exc: Exception):
        # DB stopped/restarting: an explicit, retryable 503 (never a bare 500, never an automatic re-init)
        return JSONResponse(error_body(Code.DATABASE_NOT_READY, "DB에 연결할 수 없습니다. `make db-up` 후 다시 시도하세요.", True,
                                       [{"field": "database", "expected": "reachable", "actual": type(exc).__name__}]), status_code=503)

    @app.exception_handler(psycopg.DataError)
    async def _bad_value(_: Request, exc: psycopg.DataError):   # e.g. a NUL character, which PostgreSQL text cannot hold
        return JSONResponse(error_body(Code.VALIDATION_FAILED, "저장할 수 없는 값이 들어 있습니다(NUL 문자 등)."), status_code=422)

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception):   # the traceback still goes to the server log
        return JSONResponse(error_body(Code.INTERNAL, "서버 내부 오류입니다. API 로그를 확인하세요.", False,
                                       [{"field": "exception", "expected": None, "actual": type(exc).__name__}]), status_code=500)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError):
        details = [
            {"field": "/".join(map(str, e.get("loc", []))), "expected": e.get("type"), "actual": None} for e in exc.errors()[:10]
        ]
        return JSONResponse(error_body(Code.VALIDATION_FAILED, "요청 형식이 계약과 다릅니다.", False, details), status_code=422)

    prefix = settings.app.api_prefix

    @app.get(f"{prefix}/health")
    async def get_health():
        return await run_in_threadpool(health_payload, settings)

    app.include_router(sources_router, prefix=prefix)
    app.include_router(runs_router, prefix=prefix)
    app.include_router(patches_router, prefix=prefix)
    app.include_router(experiments_router, prefix=prefix)
    app.include_router(impact_router, prefix=prefix)
    app.include_router(chat_router, prefix=prefix)

    @app.api_route(f"{prefix}/{{rest:path}}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def _api_not_found(rest: str):
        return JSONResponse(error_body(Code.NOT_FOUND, "없는 API 경로입니다."), status_code=404)

    if FRONTEND_DIST.exists():
        app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

        @app.get("/{path:path}")
        async def spa(path: str):
            candidate = (FRONTEND_DIST / path).resolve()
            if path and path != "index.html" and candidate.is_file() and FRONTEND_DIST in candidate.parents:
                return FileResponse(candidate)
            # assets have hashed names and may be cached; the page that names them must be re-checked, or an update stays invisible
            return FileResponse(FRONTEND_DIST / "index.html", headers={"Cache-Control": "no-cache"})

    return app


def main() -> None:
    import uvicorn

    s = get_settings()
    uvicorn.run(create_app(s), host=s.app.host, port=s.app.port, proxy_headers=False, server_header=False)


if __name__ == "__main__":
    main()
