"""
Auth Controller Module

This module orchestrates the account workflows (route -> AuthController -> AuthService).
Handles:
- POST /api/auth/register, POST /api/auth/login, POST /api/auth/logout, GET /api/auth/me
"""

import asyncpg

from schemas.auth import LoginRequest, RegisterRequest, UserResponse
from services.auth_service import AuthService
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class AuthController:
    """
    Controller for registration and login.

    Orchestrates the workflow:
    1. Receives the request from the route
    2. Calls AuthService
    3. Returns the user and, for register and login, the new session token (the route puts it in the cookie)

    Attributes:
        request_id: Unique identifier for tracking requests
        conn: asyncpg connection of the request
        auth_service: Service instance sharing the same request_id
    """

    def __init__(self, request_id: str, conn: asyncpg.Connection):
        """
        Initialize the Auth Controller.

        Args:
            request_id: Unique request identifier
            conn: asyncpg connection
        """
        self.request_id = request_id
        self.conn = conn

        # Initialize services
        self.auth_service = AuthService(request_id=request_id, conn=conn)

        logger.debug("request_id: '%s' AuthController initialized", self.request_id)

    async def register(self, body: RegisterRequest) -> tuple[UserResponse, str]:
        """
        Register a distribution and its admin.

        Raises:
            EmailAlreadyRegistered: If the email is taken
            Exception: If the database fails
        """
        logger.info("request_id: '%s' Processing register request", self.request_id)
        result = await self.auth_service.register(body.distribution_name, body.email, body.password)
        logger.info("request_id: '%s' Register request completed", self.request_id)
        return result

    async def login(self, body: LoginRequest) -> tuple[UserResponse, str]:
        """
        Log a person in.

        Raises:
            InvalidCredentials: If the email or password is wrong
            Exception: If the database fails
        """
        logger.info("request_id: '%s' Processing login request", self.request_id)
        result = await self.auth_service.login(body.email, body.password)
        logger.info("request_id: '%s' Login request completed", self.request_id)
        return result

    async def logout(self, token: str | None) -> None:
        """Log the browser out. No token means nothing to do."""
        logger.info("request_id: '%s' Processing logout request", self.request_id)
        if token:
            await self.auth_service.logout(token)

    async def me(self, token: str | None) -> UserResponse | None:
        """The signed-in user, or None when there is no valid login."""
        if not token:
            return None
        return await self.auth_service.user_for_token(token)
