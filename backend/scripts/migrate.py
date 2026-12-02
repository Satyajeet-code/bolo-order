"""
Applies the SQL files of backend/migrations/ to the database, in filename order, each one in its own transaction.

Run it from the backend folder:  python -m scripts.migrate

A file that was applied is recorded in the schema_migrations table and is never run again, so running this
script twice is safe. A merged migration is never edited: a change is a new file. Developer A uses the numbers
0001-0099 and Developer B 0100-0199 (see CLAUDE.md).

An advisory lock makes two copies of this script (two developers, two instances) wait for each other instead of
applying the same file twice.
"""

import asyncio
import sys

import asyncpg

import config
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

MIGRATIONS_DIR = config.BACKEND_DIR / "migrations"
MIGRATION_LOCK_ID = 727_001  # any fixed number, the same for every copy of this script


async def run() -> int:
    """Applies every migration that has not been applied yet. Returns the number applied."""
    if not config.DATABASE_URL:
        logger.critical("DATABASE_URL is not set: nothing to migrate")
        raise RuntimeError("DATABASE_URL is not set. Copy .env.example to .env and fill it in.")

    try:
        conn = await asyncpg.connect(config.DATABASE_URL, timeout=config.DB_ACQUIRE_TIMEOUT_SECONDS)
    except Exception as e:
        logger.critical("Could not connect to the database (%s)", type(e).__name__)
        raise RuntimeError(f"Could not connect to the database ({type(e).__name__}).") from None

    applied_now = 0
    try:
        await conn.execute("SELECT pg_advisory_lock($1)", MIGRATION_LOCK_ID)
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                filename   text PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        already_applied = {row["filename"] for row in await conn.fetch("SELECT filename FROM schema_migrations")}

        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if path.name in already_applied:
                logger.info("Migration %s: already applied", path.name)
                continue
            try:
                async with conn.transaction():
                    await conn.execute(path.read_text(encoding="utf-8"))
                    await conn.execute("INSERT INTO schema_migrations (filename) VALUES ($1)", path.name)
            except Exception as e:
                logger.error("Migration %s failed and was rolled back (%s)", path.name, type(e).__name__)
                raise
            applied_now += 1
            logger.info("Migration %s: applied", path.name)
    finally:
        await conn.execute("SELECT pg_advisory_unlock($1)", MIGRATION_LOCK_ID)
        await conn.close()

    logger.info("Migrations finished (%d applied now)", applied_now)
    return applied_now


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except Exception:
        sys.exit(1)
