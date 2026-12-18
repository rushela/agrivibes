"""PostgreSQL connection pool, the LangGraph store and the checkpointer that live on it."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres import AsyncPostgresStore
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


@asynccontextmanager
async def postgres_persistence(database_url: str) -> AsyncIterator[tuple[AsyncPostgresStore, AsyncPostgresSaver]]:
    """Opens one pool, creates the store's and the checkpointer's tables if missing, and closes the pool on shutdown.

    Yields:
        The long-term store and the checkpointer, both on the same pool.
    """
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
        checkpointer = AsyncPostgresSaver(pool)
        await store.setup()  # idempotent: safe on every start
        await checkpointer.setup()
        yield store, checkpointer
