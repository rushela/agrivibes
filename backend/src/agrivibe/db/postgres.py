"""PostgreSQL connection pool and the LangGraph store that lives on it."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.store.postgres import AsyncPostgresStore
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


@asynccontextmanager
async def postgres_store(database_url: str) -> AsyncIterator[AsyncPostgresStore]:
    """Opens a pool, creates the store's tables if missing, and closes the pool on shutdown."""
    pool = AsyncConnectionPool(
        conninfo=database_url,
        min_size=1,
        max_size=10,
        open=False,
        # LangGraph's Postgres classes need autocommit, no prepared statements and dict rows.
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    async with pool:
        await pool.wait(timeout=10)
        store = AsyncPostgresStore(conn=pool)
        await store.setup()  # idempotent: safe on every start
        yield store