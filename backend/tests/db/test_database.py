"""DB checks against the real local PostgreSQL test database."""

import uuid

import psycopg
import pytest

from agent_service.core.config import load_settings
from agent_service.storage.db import check_readiness, make_app_pool, make_checkpoint_pool


def test_readiness_true_after_migrate(dsns):
    r = check_readiness(load_settings(), dsns["DATABASE_URL"])
    assert r.ready, r.issues
    assert r.server_version.startswith("17") and r.vector_version


def test_readiness_false_on_bad_connection():  # DB-01
    r = check_readiness(load_settings(), "postgresql://nobody:x@127.0.0.1:5433/agent_service_test")
    assert not r.ready and r.issues[0].startswith("DB 연결 실패")


def test_readiness_false_without_migrations(dsns):  # DB-01: empty DB is not ready, nothing auto-created
    admin = dsns["MIGRATION_DATABASE_URL"]
    r = check_readiness(load_settings(), admin.rsplit("/", 1)[0] + "/postgres")
    assert not r.ready and any("스키마 없음" in i for i in r.issues)


@pytest.mark.parametrize(
    "stmt",
    [
        "CREATE TABLE app.x (id int)",
        "CREATE TABLE public.x (id int)",
        "CREATE SCHEMA evil",
        "DROP TABLE app.installation",
        "SELECT * FROM langgraph.checkpoints",
    ],
)
def test_app_role_has_no_ddl_or_checkpoint_access(dsns, stmt):
    with psycopg.connect(dsns["DATABASE_URL"]) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(stmt)


def test_app_role_dml_on_app(dsns):
    with psycopg.connect(dsns["DATABASE_URL"]) as conn:
        i = uuid.uuid4()
        conn.execute("INSERT INTO app.installation(id, note) VALUES (%s, 'test')", (i,))
        assert conn.execute("SELECT count(*) FROM app.installation WHERE id=%s", (i,)).fetchone()[0] == 1
        conn.rollback()


def test_checkpoint_role_cannot_touch_app(dsns):
    with psycopg.connect(dsns["CHECKPOINT_DATABASE_URL"]) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT * FROM app.installation")


async def test_vector_adapter_and_cosine(dsns):
    import numpy as np

    pool = make_app_pool(load_settings(), 1, dsns["DATABASE_URL"])
    await pool.open()
    try:
        async with pool.connection() as conn:
            a = np.array([1.0] + [0.0] * 383, dtype=np.float32)
            b = np.array([0.0, 1.0] + [0.0] * 382, dtype=np.float32)
            cur = await conn.execute("SELECT %s::vector(384) <=> %s::vector(384), %s::vector(384) <=> %s::vector(384)", (a, a, a, b))
            same, ortho = await cur.fetchone()
            assert same == pytest.approx(0.0) and ortho == pytest.approx(1.0)
    finally:
        await pool.close()


async def test_checkpointer_roundtrip_in_langgraph_schema(dsns):
    from typing import TypedDict

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from langgraph.graph import END, START, StateGraph

    class S(TypedDict):
        n: int

    g = StateGraph(S)
    g.add_node("inc", lambda s: {"n": s["n"] + 1})
    g.add_edge(START, "inc")
    g.add_edge("inc", END)

    pool = make_checkpoint_pool(load_settings(), dsns["CHECKPOINT_DATABASE_URL"])
    await pool.open()
    try:
        saver = AsyncPostgresSaver(pool)
        thread = {"configurable": {"thread_id": f"m0-{uuid.uuid4()}"}}
        app = g.compile(checkpointer=saver)
        assert (await app.ainvoke({"n": 1}, thread))["n"] == 2
        # A fresh compiled graph (new "process") restores the same thread state.
        state = await g.compile(checkpointer=AsyncPostgresSaver(pool)).aget_state(thread)
        assert state.values["n"] == 2
    finally:
        await pool.close()
    with psycopg.connect(dsns["MIGRATION_DATABASE_URL"]) as conn:
        assert conn.execute("SELECT count(*) FROM langgraph.checkpoints").fetchone()[0] >= 1
        assert conn.execute("SELECT to_regclass('public.checkpoints')").fetchone()[0] is None
