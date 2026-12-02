"""
Async PostgreSQL connection pool (asyncpg).

One pool is created when the app starts (main.py lifespan) and closed when it stops. A request borrows one
connection from it (dependencies.get_db), and long-lived code such as a Gemini Live tool call borrows one per
call with `async with db.acquire() as conn:`. A voice session itself never holds a connection.

Transactions are the service's job: a service wraps its writes in `async with conn.transaction():` and the
repositories only run queries (see repository/base_repository.py).
"""

import json
from contextlib import AbstractAsyncContextManager

import asyncpg

import config
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


async def _init_connection(conn: asyncpg.Connection) -> None:
    """Runs once for every new connection: json/jsonb columns become Python dicts and lists (and back)."""
    for type_name in ("json", "jsonb"):
        await conn.set_type_codec(type_name, encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


class Database:
    """Owner of the connection pool."""

    def __init__(self) -> None:
        self._pool: asyncpg.Pool | None = None

    @property
    def pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError("The database pool is not open (connect() was not called).")
        return self._pool

    async def connect(self) -> None:
        """
        Opens the pool and checks that the database answers.

        There is no fallback database: if this fails the application stops instead of running without data.
        DATABASE_URL is never logged (it contains the password) and the original error is not chained
        ("from None") because its text can repeat the URL.
        """
        if self._pool is not None:
            return
        if not config.DATABASE_URL:
            logger.critical("DATABASE_URL is not set: the application stops")
            raise RuntimeError("DATABASE_URL is not set. Copy .env.example to .env and fill it in.")

        try:
            self._pool = await asyncpg.create_pool(
                dsn=config.DATABASE_URL,
                min_size=config.DB_POOL_MIN_SIZE,
                max_size=config.DB_POOL_MAX_SIZE,
                command_timeout=config.DB_COMMAND_TIMEOUT_SECONDS,
                init=_init_connection,
            )
        except Exception as e:
            logger.critical("Could not open the database pool (%s): the application stops", type(e).__name__)
            raise RuntimeError(
                f"Could not open the database pool ({type(e).__name__}). "
                "Check DATABASE_URL and that PostgreSQL is running."
            ) from None

        logger.info(
            "Database pool opened (min: %d, max: %d, command timeout: %ds)",
            config.DB_POOL_MIN_SIZE,
            config.DB_POOL_MAX_SIZE,
            config.DB_COMMAND_TIMEOUT_SECONDS,
        )

    async def disconnect(self) -> None:
        """Closes the pool (waits for borrowed connections to be returned)."""
        if self._pool is None:
            return
        await self._pool.close()
        self._pool = None
        logger.info("Database pool closed")

    def acquire(self) -> AbstractAsyncContextManager[asyncpg.Connection]:
        """Borrow a connection: `async with db.acquire() as conn:`. Waits at most DB_ACQUIRE_TIMEOUT_SECONDS."""
        return self.pool.acquire(timeout=config.DB_ACQUIRE_TIMEOUT_SECONDS)


db = Database()
