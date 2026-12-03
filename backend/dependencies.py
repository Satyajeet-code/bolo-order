"""
FastAPI dependencies shared by the routes.
"""

from collections.abc import AsyncIterator

import asyncpg
from fastapi import Depends, Header, HTTPException, Request, status

import config
from controllers.auth_controller import AuthController
from database import db
from schemas.auth import UserResponse
from utils.helpers import request_id_from_header, safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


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


async def get_current_user(
    request: Request,
    conn: asyncpg.Connection = Depends(get_db),
    x_request_id: str | None = Header(default=None),
) -> UserResponse:
    """The signed-in user, found from the session cookie. Answers 401 when there is no valid login."""
    request_id = request_id_from_header(x_request_id)
    user = await AuthController(request_id=request_id, conn=conn).me(request.cookies.get(config.SESSION_COOKIE_NAME))
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Please log in.")
    return user


async def require_admin(user: UserResponse = Depends(get_current_user)) -> UserResponse:
    """The signed-in user, who must be an admin. Answers 403 for anyone else."""
    if user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only the admin can do this.")
    return user
