"""
Dead Letter Routes

GET  /ops/dead-letters                        the parked outbox jobs of the signed-in admin's distribution
POST /ops/dead-letters/{outbox_id}/retry      put one back in the queue

Admin only. The ops page calls these, so each request carries the X-Request-ID header the web app sends.

A mounts this router in main.py (`app.include_router(dead_letter_router)`) and connects the retry to Cloud Tasks by
overriding `get_enqueue` (`app.dependency_overrides[get_enqueue] = ...`): until then a retry answers 503.
"""

from collections.abc import Awaitable, Callable
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status

from controllers.dead_letter_controller import DeadLetterController
from dependencies import get_db, require_admin
from schemas.auth import UserResponse
from schemas.dead_letter import DeadLetterResponse, RetryResponse
from services.dead_letter_service import DeadLetterNotFound, DeadLetterNotRetryable, OutboxNotConnected
from utils.helpers import request_id_from_header
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

router = APIRouter(prefix="/ops", tags=["Dead letters"])


async def get_enqueue() -> Callable[[UUID], Awaitable[None]]:
    """
    The function that schedules an outbox job (A's Cloud Tasks enqueue). A overrides this dependency in main.py.
    Until then there is nothing to schedule with, so a retry answers 503.
    """
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Retrying is not connected to the outbox yet.",
    )


@router.get("/dead-letters", response_model=list[DeadLetterResponse])
async def list_dead_letters(
    limit: int = Query(default=100, ge=1, le=500),
    user: UserResponse = Depends(require_admin),
    conn: asyncpg.Connection = Depends(get_db),
    x_request_id: str | None = Header(default=None),
):
    """The outbox jobs that failed for good, newest first."""
    request_id = request_id_from_header(x_request_id)
    try:
        logger.debug("request_id: '%s' GET /ops/dead-letters", request_id)
        controller = DeadLetterController(request_id=request_id, conn=conn)
        return await controller.list_dead_letters(distributor_id=user.distributor_id, limit=limit)
    except HTTPException:
        raise
    except Exception as e:
        # The service has already logged the cause with its stack; the route only logs the HTTP outcome.
        logger.warning("request_id: '%s' GET /ops/dead-letters answered 500 (%s)", request_id, type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="The dead letters could not be listed."
        ) from None


@router.post("/dead-letters/{outbox_id}/retry", response_model=RetryResponse)
async def retry_dead_letter(
    outbox_id: UUID,
    user: UserResponse = Depends(require_admin),
    conn: asyncpg.Connection = Depends(get_db),
    enqueue: Callable[[UUID], Awaitable[None]] = Depends(get_enqueue),
    x_request_id: str | None = Header(default=None),
):
    """Puts a failed outbox job back in the queue."""
    request_id = request_id_from_header(x_request_id)
    try:
        logger.debug("request_id: '%s' POST /ops/dead-letters/%s/retry", request_id, outbox_id)
        controller = DeadLetterController(request_id=request_id, conn=conn)
        return await controller.retry_dead_letter(
            outbox_id, actor_id=user.id, enqueue=enqueue, distributor_id=user.distributor_id
        )
    except DeadLetterNotFound:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such dead letter.") from None
    except DeadLetterNotRetryable:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="This job is not waiting as failed any more."
        ) from None
    except OutboxNotConnected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Retrying is not connected to the outbox yet."
        ) from None
    except HTTPException:
        raise
    except Exception as e:
        # The service has already logged the cause with its stack; the route only logs the HTTP outcome.
        logger.warning("request_id: '%s' The retry of %s answered 500 (%s)", request_id, outbox_id, type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="The job could not be retried. Try again."
        ) from None
