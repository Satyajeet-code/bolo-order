"""
Salesman Service Module

The admin adds salesmen and lists them (route -> SalesmanController -> SalesmanService -> repositories).

The server makes the salesman's password, stores only its hash, and returns the plain password once so the admin
can hand it over. The distribution always comes from the signed-in admin, never from the request.

Logging rule: log ids, never emails or passwords. Errors are logged once, with safe_exc_info().
"""

import asyncpg

from repository.user_repository import UserRepository
from schemas.auth import SalesmanCreatedResponse, SalesmanResponse, UserResponse
from utils.errors import EmailAlreadyRegistered
from utils.helpers import safe_exc_info
from utils.logger import AppLogger
from utils.security import generate_password, hash_password

logger = AppLogger.get_logger(__file__)


class SalesmanService:
    """
    Service for the salesmen of one distribution.

    Attributes:
        request_id: Unique identifier for tracking the request across route, controller and service logs
        conn: asyncpg connection of the request
        user_repo: User repository sharing the same request_id and connection
    """

    def __init__(self, request_id: str, conn: asyncpg.Connection):
        """
        Initialize the Salesman Service.

        Args:
            request_id: Unique request identifier
            conn: asyncpg connection
        """
        self.request_id = request_id
        self.conn = conn

        # Initialize repositories
        self.user_repo = UserRepository(request_id=request_id, conn=conn)

        logger.debug("request_id: '%s' SalesmanService initialized", self.request_id)

    async def add_salesman(self, admin: UserResponse, email: str) -> SalesmanCreatedResponse:
        """
        Adds a salesman to the admin's distribution with a generated password.

        Raises:
            EmailAlreadyRegistered: If an account with this email exists
            Exception: If the database fails (logged once here)
        """
        password = generate_password()
        password_hash = await hash_password(password)
        try:
            async with self.conn.transaction():
                row = await self.user_repo.create(admin.distributor_id, email, password_hash, "salesman")
        except asyncpg.UniqueViolationError:
            logger.info("request_id: '%s' Salesman not added: the email is already registered", self.request_id)
            raise EmailAlreadyRegistered from None
        except Exception as e:
            logger.error("request_id: '%s' Could not add a salesman", self.request_id, exc_info=safe_exc_info(e))
            raise

        logger.info(
            "request_id: '%s' Salesman added (user_id: %s, distributor_id: %s, by admin user_id: %s)",
            self.request_id,
            row["id"],
            admin.distributor_id,
            admin.id,
        )
        return SalesmanCreatedResponse(
            id=row["id"], email=row["email"], active=row["active"], created_at=row["created_at"], password=password
        )

    async def list_salesmen(self, admin: UserResponse) -> list[SalesmanResponse]:
        """The salesmen of the admin's distribution, newest first."""
        try:
            rows = await self.user_repo.list_salesmen(admin.distributor_id)
        except Exception as e:
            logger.error("request_id: '%s' Could not list the salesmen", self.request_id, exc_info=safe_exc_info(e))
            raise
        logger.debug("request_id: '%s' Listed %d salesmen", self.request_id, len(rows))
        return [
            SalesmanResponse(id=row["id"], email=row["email"], active=row["active"], created_at=row["created_at"])
            for row in rows
        ]
