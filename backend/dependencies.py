"""
FastAPI dependencies shared by the routes.
"""

import uuid
from collections.abc import AsyncIterator

import asyncpg
from fastapi import Header, HTTPException, status

from database import db
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


def get_request_id(x_request_id: str | None = Header(default=None)) -> str:
    """
    The request id of a route, passed down route -> controller -> service -> repository.

    The frontend sends X-Request-ID and that value is used (cut to 32 characters). When it is missing (a call
    from another service, or a test) a new id is generated.
    """
    supplied = (x_request_id or "").strip()[:32]
    return supplied or str(uuid.uuid4())


async def get_db() -> AsyncIterator[asyncpg.Connection]:
    """
    One database connection per request, returned to the pool when the request ends.

    If no connection can be had (the database is down, or the pool is exhausted for longer than
    DB_ACQUIRE_TIMEOUT_SECONDS) the request is answered with 503 right away.
    """
    try:
        connection_cm = db.acquire()
        conn = await connection_cm.__aenter__()
    except Exception as e:
        logger.error("Could not get a database connection (%s)", type(e).__name__, exc_info=safe_exc_info(e))
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The database is not available. Please try again shortly.",
        ) from None

    try:
        yield conn
    finally:
        await connection_cm.__aexit__(None, None, None)
