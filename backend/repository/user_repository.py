"""
User Repository Module

Database queries for the users table (admins and salesmen). SQL only: no transactions, no logging.
"""

from uuid import UUID

import asyncpg

from repository.base_repository import BaseRepository


class UserRepository(BaseRepository):
    """Queries for users."""

    table = "users"

    async def create(self, distributor_id: UUID, email: str, password_hash: str, role: str) -> asyncpg.Record:
        """
        Adds a user.

        Raises:
            asyncpg.UniqueViolationError: If the email is already taken (the service turns it into an answer)
        """
        return await self.fetch_one(
            """
            INSERT INTO users (distributor_id, email, password_hash, role)
            VALUES ($1, $2, $3, $4)
            RETURNING id, distributor_id, email, role, active, created_at
            """,
            distributor_id,
            email,
            password_hash,
            role,
        )

    async def get_for_login(self, email: str) -> asyncpg.Record | None:
        """The user with this (lower-case) email, with the password hash and the distribution's name, or None."""
        return await self.fetch_one(
            """
            SELECT u.id, u.email, u.role, u.active, u.password_hash, u.distributor_id, d.name AS distributor_name
            FROM users u
            JOIN distributors d ON d.id = u.distributor_id
            WHERE u.email = $1
            """,
            email,
        )

    async def get_by_session_hash(self, token_hash: str) -> asyncpg.Record | None:
        """The active user whose login session has this token hash and has not expired, or None."""
        return await self.fetch_one(
            """
            SELECT u.id, u.email, u.role, u.distributor_id, d.name AS distributor_name
            FROM auth_sessions s
            JOIN users u ON u.id = s.user_id
            JOIN distributors d ON d.id = u.distributor_id
            WHERE s.token_hash = $1 AND s.expires_at > now() AND u.active
            """,
            token_hash,
        )

    async def list_salesmen(self, distributor_id: UUID) -> list[asyncpg.Record]:
        """The salesmen of a distribution, newest first."""
        return await self.fetch_all(
            """
            SELECT id, email, active, created_at
            FROM users
            WHERE distributor_id = $1 AND role = 'salesman'
            ORDER BY created_at DESC
            """,
            distributor_id,
        )
