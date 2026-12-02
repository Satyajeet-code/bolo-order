"""
Health Controller Module

This module orchestrates the health check workflow (route -> HealthController -> HealthService).
Handles:
- GET /health and GET /api/health
"""

import asyncpg

from schemas.health import HealthResponse
from services.health_service import HealthService
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class HealthController:
    """
    Controller for the health check.

    Orchestrates the workflow:
    1. Receives the request from the route
    2. Calls HealthService
    3. Returns the service result unchanged

    Attributes:
        request_id: Unique identifier for tracking requests
        conn: asyncpg connection of the request
        health_service: Service instance sharing the same request_id
    """

    def __init__(self, request_id: str, conn: asyncpg.Connection):
        """
        Initialize the Health Controller.

        Args:
            request_id: Unique request identifier
            conn: asyncpg connection
        """
        self.request_id = request_id
        self.conn = conn

        # Initialize services
        self.health_service = HealthService(request_id=request_id, conn=conn)

        logger.debug("request_id: '%s' HealthController initialized", self.request_id)

    async def get_health(self) -> HealthResponse:
        """
        Run the health check.

        Raises:
            Exception: If the check itself fails unexpectedly (a database that does not answer is not an
                exception: it comes back as status "error")
        """
        logger.debug("request_id: '%s' Processing health check request", self.request_id)
        result = await self.health_service.check()
        logger.debug("request_id: '%s' Health check request completed (status: %s)", self.request_id, result.status)
        return result
