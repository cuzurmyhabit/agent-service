"""PostgreSQL connections and readiness.

App pool: app/rag DML, pgvector adapter registered per connection.
Checkpoint pool: autocommit, dict_row, search_path=langgraph, prepare_threshold=None
(prepared statements disabled; chosen for a direct local connection without surprises).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from agent_service.core.config import BACKEND_ROOT, Settings

MIGRATIONS_DIR = BACKEND_ROOT / "migrations"
REQUIRED_SCHEMAS = ("app", "rag", "langgraph", "ext")
CHECKPOINT_TABLES = ("checkpoint_migrations", "checkpoints", "checkpoint_blobs", "checkpoint_writes")


def expected_migration_version(directory: Path = MIGRATIONS_DIR) -> int:
    versions = [int(p.name.split("_", 1)[0]) for p in directory.glob("[0-9][0-9][0-9][0-9]_*.sql")]
    return max(versions, default=0)


@dataclass
class DbReadiness:
    ready: bool
    issues: list[str] = field(default_factory=list)
    server_version: str | None = None
    vector_version: str | None = None
    migration_version: int | None = None


def check_readiness(settings: Settings, dsn: str | None = None) -> DbReadiness:
    """Connection + schemas + extension + supported migration version. Read-only."""
    dsn = dsn or settings.env_dsn("app")
    if not dsn:
        return DbReadiness(False, [f"{settings.database.database_url_env} 미설정 (make db-up 후 .env 확인)"])
    r = DbReadiness(False)
    try:
        with psycopg.connect(dsn, connect_timeout=settings.database.connect_timeout_seconds, autocommit=True) as conn:
            cur = conn.cursor()
            r.server_version = cur.execute("SHOW server_version").fetchone()[0]
            if not r.server_version.startswith("17"):
                r.issues.append(f"PostgreSQL 17 필요, 실제 {r.server_version}")
            have = {row[0] for row in cur.execute("SELECT nspname FROM pg_namespace").fetchall()}
            for s in REQUIRED_SCHEMAS:
                if s not in have:
                    r.issues.append(f"스키마 없음: {s}")
            row = cur.execute("SELECT extversion FROM pg_extension WHERE extname='vector'").fetchone()
            if row:
                r.vector_version = row[0]
            else:
                r.issues.append("vector 확장 없음")
            if "app" in have:
                exists = cur.execute("SELECT to_regclass('app.schema_migrations') IS NOT NULL").fetchone()[0]
                if exists:
                    r.migration_version = cur.execute("SELECT coalesce(max(version),0) FROM app.schema_migrations").fetchone()[0]
                    want = expected_migration_version()
                    if r.migration_version != want:
                        r.issues.append(f"마이그레이션 버전 {r.migration_version}, 필요 {want}"
                                        + (" — 새 마이그레이션 파일이 아직 적용되지 않았습니다. make db-migrate 후 앱을 다시 시작하세요"
                                           if r.migration_version < want else " — 앱 코드보다 DB가 새 버전입니다"))
                else:
                    r.issues.append("app.schema_migrations 없음 (make db-migrate 필요)")
            tables = {row[0] for row in cur.execute("SELECT tablename FROM pg_tables WHERE schemaname='langgraph'").fetchall()}
            missing = [t for t in CHECKPOINT_TABLES if t not in tables]
            if missing:
                r.issues.append("체크포인터 테이블 없음: " + ",".join(missing))
    except psycopg.Error as exc:
        r.issues.append(f"DB 연결 실패: {type(exc).__name__}: {str(exc).strip().splitlines()[0][:160]}")
        return r
    r.ready = not r.issues
    return r


WORKER_APP = "agent-service-worker"


@dataclass
class Activity:
    worker_running: bool
    active_job_id: str | None


def read_activity(settings: Settings) -> Activity | None:
    """Is a worker connected, and which job does it hold? None when the database cannot say.
    The worker polls the queue every second, so it always has a connection with its application name."""
    try:
        with psycopg.connect(settings.env_dsn("app") or "", connect_timeout=settings.database.connect_timeout_seconds, autocommit=True) as conn:
            worker = conn.execute("SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND application_name=%s)",
                                  (WORKER_APP,)).fetchone()[0]
            job = conn.execute("SELECT id::text FROM app.jobs WHERE status='running' AND lease_expires_at > now() ORDER BY updated_at DESC LIMIT 1").fetchone()
    except psycopg.Error:
        return None
    return Activity(worker, job[0] if job else None)


async def configure_app_connection(conn: psycopg.AsyncConnection) -> None:
    from pgvector.psycopg import register_vector_async

    await register_vector_async(conn)


async def configure_checkpoint_connection(conn: psycopg.AsyncConnection) -> None:
    await conn.execute("SET search_path = langgraph")


def make_app_pool(settings: Settings, max_size: int, dsn: str | None = None, app_name: str = "agent-service-api"):
    from psycopg_pool import AsyncConnectionPool

    return AsyncConnectionPool(
        dsn or settings.env_dsn("app") or "",
        min_size=0,
        max_size=max_size,
        open=False,
        configure=configure_app_connection,
        # no server-side prepared statements: an additive migration (new column) would otherwise make
        # every cached `SELECT *` plan fail with "cached plan must not change result type" until restart
        kwargs={"options": f"-c statement_timeout={settings.database.statement_timeout_ms}", "prepare_threshold": None, "application_name": app_name},
    )


def make_checkpoint_pool(settings: Settings, dsn: str | None = None):
    from psycopg_pool import AsyncConnectionPool

    return AsyncConnectionPool(
        dsn or settings.env_dsn("checkpoint") or "",
        min_size=0,
        max_size=settings.database.checkpoint_pool_max_size,
        open=False,
        configure=configure_checkpoint_connection,
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": None},
    )
