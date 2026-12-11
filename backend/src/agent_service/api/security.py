"""Local boundary middleware: Host/Origin allow-lists and JSON-only mutations."""

from __future__ import annotations

import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from agent_service.core.errors import Code

MUTATING = {"POST", "PUT", "PATCH", "DELETE"}


def error_body(code: str, message: str, retryable: bool = False, details: list | None = None) -> dict:
    return {"code": code, "message": message, "retryable": retryable, "details": details or [], "request_id": str(uuid.uuid4())}


class LocalBoundaryMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, allowed_hosts: list[str], allowed_origins: list[str]):
        super().__init__(app)
        self.allowed_hosts = set(allowed_hosts)
        self.allowed_origins = set(allowed_origins)

    async def dispatch(self, request: Request, call_next):
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in self.allowed_hosts:
            return JSONResponse(error_body(Code.HOST_NOT_ALLOWED, "허용되지 않은 Host입니다."), status_code=403)
        origin = request.headers.get("origin")
        if origin is not None and origin not in self.allowed_origins:
            return JSONResponse(error_body(Code.ORIGIN_NOT_ALLOWED, "허용되지 않은 Origin입니다."), status_code=403)
        if request.method in MUTATING:
            ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                return JSONResponse(error_body(Code.UNSUPPORTED_MEDIA_TYPE, "변경 요청은 application/json만 받습니다."), status_code=415)
        response = await call_next(request)
        if origin is not None:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response
