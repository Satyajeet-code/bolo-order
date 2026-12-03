"""
Auth Service Module

Registration, login, logout and "who is this browser?" (route -> AuthController -> AuthService -> repositories).

- Anyone can register a new distribution; the person who registers becomes its admin.
- A login makes a random session token. The browser gets the token (in an HttpOnly cookie, set by the route);
  the database keeps only its hash.
- A wrong email, a wrong password and a switched-off account all give the same answer, and take the same time.

Logging rule: log ids and counts, never emails, names or passwords. Errors are logged once, with safe_exc_info().
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import asyncpg

import config
from repository.auth_session_repository import AuthSessionRepository
from repository.distributor_repository import DistributorRepository
from repository.user_repository import UserRepository
from schemas.auth import UserResponse
from utils.errors import EmailAlreadyRegistered, InvalidCredentials
from utils.helpers import safe_exc_info
from utils.logger import AppLogger
from utils.security import hash_password, hash_token, new_session_token, verify_password

logger = AppLogger.get_logger(__file__)


class AuthService:
    """
    Service for accounts and login.

    Attributes:
        request_id: Unique identifier for tracking the request across route, controller and service logs
        conn: asyncpg connection of the request
    """

    def __init__(self, request_id: str, conn: asyncpg.Connection):
        """
        Initialize the Auth Service.

        Args:
            request_id: Unique request identifier
            conn: asyncpg connection
        """
        self.request_id = request_id
        self.conn = conn

        # Initialize repositories
        self.distributor_repo = DistributorRepository(request_id=request_id, conn=conn)
        self.user_repo = UserRepository(request_id=request_id, conn=conn)
        self.session_repo = AuthSessionRepository(request_id=request_id, conn=conn)

        logger.debug("request_id: '%s' AuthService initialized", self.request_id)

    async def register(self, distribution_name: str, email: str, password: str) -> tuple[UserResponse, str]:
        """
        Creates a distribution and its admin, and logs the admin in.

        Returns:
            The new admin and the session token for the cookie.

        Raises:
            EmailAlreadyRegistered: If an account with this email exists
            Exception: If the database fails (logged once here)
        """
        password_hash = await hash_password(password)  # before the transaction: it is slow and needs no database
        try:
            async with self.conn.transaction():
                distributor_id = await self.distributor_repo.create(distribution_name)
                user = await self.user_repo.create(distributor_id, email, password_hash, "admin")
                token = await self._start_session(user["id"])
        except asyncpg.UniqueViolationError:
            logger.info("request_id: '%s' Registration refused: the email is already registered", self.request_id)
            raise EmailAlreadyRegistered from None
        except Exception as e:
            logger.error(
                "request_id: '%s' Could not register a distribution", self.request_id, exc_info=safe_exc_info(e)
            )
            raise

        logger.info(
            "request_id: '%s' Distribution registered (distributor_id: %s, admin user_id: %s)",
            self.request_id,
            distributor_id,
            user["id"],
        )
        return (
            UserResponse(
                id=user["id"],
                email=user["email"],
                role=user["role"],
                distributor_id=distributor_id,
                distributor_name=distribution_name,
            ),
            token,
        )

    async def login(self, email: str, password: str) -> tuple[UserResponse, str]:
        """
        Checks the password and starts a login session.

        Returns:
            The user and the session token for the cookie.

        Raises:
            InvalidCredentials: If the email or password is wrong, or the account is switched off
            Exception: If the database fails (logged once here)
        """
        try:
            row = await self.user_repo.get_for_login(email)
            # Always verify (against a dummy hash when there is no such user), so the time does not give the email away.
            password_ok = await verify_password(password, row["password_hash"] if row else None)
            if row is None or not password_ok or not row["active"]:
                logger.info("request_id: '%s' Login refused", self.request_id)
                raise InvalidCredentials
            async with self.conn.transaction():
                await self.session_repo.delete_expired_for_user(row["id"])
                token = await self._start_session(row["id"])
        except InvalidCredentials:
            raise
        except Exception as e:
            logger.error("request_id: '%s' Login failed", self.request_id, exc_info=safe_exc_info(e))
            raise

        logger.info("request_id: '%s' Login succeeded (user_id: %s, role: %s)", self.request_id, row["id"], row["role"])
        return (
            UserResponse(
                id=row["id"],
                email=row["email"],
                role=row["role"],
                distributor_id=row["distributor_id"],
                distributor_name=row["distributor_name"],
            ),
            token,
        )

    async def logout(self, token: str) -> None:
        """Ends the login session of this token. A token that does not exist is not an error."""
        try:
            await self.session_repo.delete_by_token_hash(hash_token(token))
        except Exception as e:
            logger.error("request_id: '%s' Logout failed", self.request_id, exc_info=safe_exc_info(e))
            raise
        logger.info("request_id: '%s' Logged out", self.request_id)

    async def user_for_token(self, token: str) -> UserResponse | None:
        """The active user of a session token, or None when the token is unknown, expired or switched off."""
        try:
            row = await self.user_repo.get_by_session_hash(hash_token(token))
        except Exception as e:
            logger.error(
                "request_id: '%s' Could not look up the login session", self.request_id, exc_info=safe_exc_info(e)
            )
            raise
        if row is None:
            return None
        return UserResponse(
            id=row["id"],
            email=row["email"],
            role=row["role"],
            distributor_id=row["distributor_id"],
            distributor_name=row["distributor_name"],
        )

    async def _start_session(self, user_id: UUID) -> str:
        """Stores a new session for the user and returns its token. The caller holds the transaction."""
        token = new_session_token()
        expires_at = datetime.now(UTC) + timedelta(days=config.SESSION_DAYS)
        await self.session_repo.create(user_id, hash_token(token), expires_at)
        return token
