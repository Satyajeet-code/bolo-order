"""
Salesman Controller Module

This module orchestrates the admin's salesman workflows (route -> SalesmanController -> SalesmanService).
Handles:
- POST /api/salesmen and GET /api/salesmen
"""

import asyncpg

from schemas.auth import CreateSalesmanRequest, SalesmanCreatedResponse, SalesmanResponse, UserResponse
from services.salesman_service import SalesmanService
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class SalesmanController:
    """
    Controller for adding and listing salesmen. The route has already checked that the caller is an admin.

    Attributes:
        request_id: Unique identifier for tracking requests
        conn: asyncpg connection of the request
        salesman_service: Service instance sharing the same request_id
    """

    def __init__(self, request_id: str, conn: asyncpg.Connection):
        """
        Initialize the Salesman Controller.

        Args:
            request_id: Unique request identifier
            conn: asyncpg connection
        """
        self.request_id = request_id
        self.conn = conn

        # Initialize services
        self.salesman_service = SalesmanService(request_id=request_id, conn=conn)

        logger.debug("request_id: '%s' SalesmanController initialized", self.request_id)

    async def add_salesman(self, admin: UserResponse, body: CreateSalesmanRequest) -> SalesmanCreatedResponse:
        """
        Add a salesman to the admin's distribution.

        Raises:
            EmailAlreadyRegistered: If the email is taken
            Exception: If the database fails
        """
        logger.info("request_id: '%s' Processing add salesman request (admin user_id: %s)", self.request_id, admin.id)
        result = await self.salesman_service.add_salesman(admin, body.email)
        logger.info("request_id: '%s' Add salesman request completed", self.request_id)
        return result

    async def list_salesmen(self, admin: UserResponse) -> list[SalesmanResponse]:
        """List the salesmen of the admin's distribution."""
        logger.debug("request_id: '%s' Processing list salesmen request", self.request_id)
        return await self.salesman_service.list_salesmen(admin)
