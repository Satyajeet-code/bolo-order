"""
Health check.

Tells whether the database answers and whether it is ready for Bolo Order (the pg_trgm extension, which the shop
and product name matching needs, is installed).

The routes call HealthService (route -> HealthController -> HealthService -> HealthRepository). The queries live
in HealthRepository; this service decides what the answers mean and logs.

Logging rule: the health check is polled all the time, so a healthy answer is logged at DEBUG only. A failure or
a missing extension is a warning or an error. Errors are logged with utils.helpers.safe_exc_info().
"""

import asyncpg

from repository.health_repository import HealthRepository
from schemas.health import HealthResponse
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class HealthService:
    """
    Service for the health check (route -> HealthController -> HealthService).

    Attributes:
        request_id: Unique identifier for tracking the request across route, controller and service logs
        conn: asyncpg connection of the request
        health_repo: Health repository sharing the same request_id and connection
    """

    def __init__(self, request_id: str, conn: asyncpg.Connection):
        """
        Initialize the Health Service.

        Args:
            request_id: Unique request identifier
            conn: asyncpg connection
        """
        self.request_id = request_id
        self.conn = conn

        # Initialize repositories
        self.health_repo = HealthRepository(request_id=request_id, conn=conn)

        logger.debug("request_id: '%s' HealthService initialized", self.request_id)

    async def check(self) -> HealthResponse:
        """
        Ask the database whether it is up and ready.

        Returns:
            HealthResponse. A database that does not answer is reported as status "error" (not raised), so the
            route can answer 503 with the same body.
        """
        try:
            await self.health_repo.ping()
            version = await self.health_repo.server_version()
            trgm_installed = await self.health_repo.extension_installed("pg_trgm")
        except Exception as e:
            logger.error(
                "request_id: '%s' Health check: the database query failed",
                self.request_id,
                exc_info=safe_exc_info(e),
            )
            return HealthResponse(status="error", database="disconnected", pg_trgm=False)

        if not trgm_installed:
            logger.warning(
                "request_id: '%s' Health check: the pg_trgm extension is missing (run scripts/migrate.py)",
                self.request_id,
            )
            return HealthResponse(status="degraded", database="connected", pg_trgm=False, server_version=version)

        logger.debug("request_id: '%s' Health check passed", self.request_id)
        return HealthResponse(status="ok", database="connected", pg_trgm=True, server_version=version)
