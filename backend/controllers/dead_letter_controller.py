"""
Dead Letter Controller Module

This module orchestrates the dead-letter workflows (route -> DeadLetterController -> DeadLetterService).
Handles:
- GET /ops/dead-letters
- POST /ops/dead-letters/{outbox_id}/retry

A's dispatcher does not use this controller: it calls DeadLetterService.dead_letter() on its own connection.
"""

from collections.abc import Awaitable, Callable
from uuid import UUID

import asyncpg

from schemas.dead_letter import DeadLetterResponse, RetryResponse
from services.dead_letter_service import DeadLetterService
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class DeadLetterController:
    """
    Controller for the dead-letter queue.

    Attributes:
        request_id: Unique identifier for tracking requests
        conn: asyncpg connection of the request
        dead_letter_service: Service instance sharing the same request_id
    """

    def __init__(self, request_id: str, conn: asyncpg.Connection):
        """
        Initialize the Dead Letter Controller.

        Args:
            request_id: Unique request identifier
            conn: asyncpg connection
        """
        self.request_id = request_id
        self.conn = conn

        # Initialize services
        self.dead_letter_service = DeadLetterService(request_id=request_id, conn=conn)

        logger.debug("request_id: '%s' DeadLetterController initialized", self.request_id)

    async def list_dead_letters(self, distributor_id: UUID | None, limit: int) -> list[DeadLetterResponse]:
        """The parked jobs of one distribution (or of all, with None), newest first."""
        logger.debug("request_id: '%s' Processing the dead-letter list request", self.request_id)
        rows = await self.dead_letter_service.list_dead_letters(distributor_id=distributor_id, limit=limit)
        return [DeadLetterResponse(**row) for row in rows]

    async def retry_dead_letter(
        self,
        outbox_id: UUID,
        actor_id: UUID,
        enqueue: Callable[[UUID], Awaitable[None]],
        distributor_id: UUID | None,
    ) -> RetryResponse:
        """
        Sends one parked job again.

        Raises:
            DeadLetterNotFound, DeadLetterNotRetryable, OutboxNotConnected: from the service, for the route to map
        """
        logger.debug("request_id: '%s' Processing the dead-letter retry request", self.request_id)
        await self.dead_letter_service.retry_dead_letter(outbox_id, actor_id, enqueue, distributor_id=distributor_id)
        return RetryResponse(outbox_id=outbox_id)
