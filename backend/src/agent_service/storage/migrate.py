"""Explicit DB initialization & migration (`make db-migrate`). Never run on app start.

1. admin connection: roles (passwords from .env), schemas, vector extension, grants.
2. migrator connection: versioned SQL files in backend/migrations, recorded with sha256.
3. migrator connection with search_path=langgraph: AsyncPostgresSaver.setup().
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from agent_service.core.config import get_settings
from agent_service.core.hashing import sha256_hex
from agent_service.storage.db import MIGRATIONS_DIR

BOOTSTRAP = Path(__file__).with_name("bootstrap.sql")
ROLES = {"agent_service_migrator": "MIGRATION_DATABASE_URL", "agent_service_app": "DATABASE_URL", "agent_service_checkpoint": "CHECKPOINT_DATABASE_URL"}


def _password(env: str) -> str:
    pw = urlparse(os.environ[env]).password
    if not pw:
        raise SystemExit(f"{env}에 비밀번호가 없습니다")
    return pw


def bootstrap(admin_dsn: str, dbname: str = "agent_service") -> None:
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        for role, env in ROLES.items():
            exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone()
            stmt = "ALTER ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}" if exists else "CREATE ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}"
            conn.execute(sql.SQL(stmt).format(sql.Identifier(role), sql.Literal(_password(env))))
        text = BOOTSTRAP.read_text(encoding="utf-8").replace("DATABASE agent_service", f"DATABASE {dbname}")
        conn.execute(text)


def apply_migrations(migrator_dsn: str) -> list[str]:
    applied: list[str] = []
    files = sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9][0-9]_*.sql"))
    with psycopg.connect(migrator_dsn) as conn:
        done = {r[0]: r[1] for r in conn.execute("SELECT version, sha256 FROM app.schema_migrations").fetchall()}
        for f in files:
            version = int(f.name.split("_", 1)[0])
            body = f.read_text(encoding="utf-8")
            digest = sha256_hex(body.encode())
            if version in done:
                if done[version] != digest:
                    raise SystemExit(f"이미 적용된 마이그레이션 {f.name}의 내용이 바뀌었습니다. 새 버전 파일을 추가하세요.")
                continue
            with conn.transaction():
                conn.execute(body)
                conn.execute("INSERT INTO app.schema_migrations(version, name, sha256) VALUES (%s,%s,%s)", (version, f.name, digest))
            applied.append(f.name)
    return applied


async def setup_checkpointer(migrator_dsn: str) -> None:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    async with await psycopg.AsyncConnection.connect(migrator_dsn, autocommit=True, row_factory=dict_row, prepare_threshold=None) as conn:
        await conn.execute("SET search_path = langgraph")
        await AsyncPostgresSaver(conn).setup()


def main(argv: list[str]) -> int:
    settings = get_settings()
    admin = os.environ.get("ADMIN_DATABASE_URL")
    migrator = settings.env_dsn("migration")
    if not admin or not migrator:
        print("ADMIN_DATABASE_URL / MIGRATION_DATABASE_URL이 필요합니다 (.env)", file=sys.stderr)
        return 2
    dbname = urlparse(migrator).path.lstrip("/")
    bootstrap(admin, dbname)
    print("bootstrap: roles/schemas/extension/grants OK")
    applied = apply_migrations(migrator)
    print("migrations applied:", applied or "none (up to date)")
    asyncio.run(setup_checkpointer(migrator))
    print("checkpointer setup: OK (search_path=langgraph)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
