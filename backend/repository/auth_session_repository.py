"""
Auth Session Repository Module

Database queries for auth_sessions (the logged-in browsers). SQL only: no transactions, no logging.
"""

from datetime import datetime
from uuid import UUID

from repository.base_repository import BaseRepository


class AuthSessionRepository(BaseRepository):
    """Queries for login sessions. Only the hash of the token is ever stored."""

    table = "auth_sessions"

    async def create(self, user_id: UUID, token_hash: str, expires_at: datetime) -> None:
        """Stores a new login session."""
        await self.execute(
            "INSERT INTO auth_sessions (user_id, token_hash, expires_at) VALUES ($1, $2, $3)",
            user_id,
            token_hash,
            expires_at,
        )

    async def delete_by_token_hash(self, token_hash: str) -> None:
        """Logs a browser out."""
        await self.execute("DELETE FROM auth_sessions WHERE token_hash = $1", token_hash)

    async def delete_expired_for_user(self, user_id: UUID) -> None:
        """Clears this user's old sessions, so the table does not fill with dead rows."""
        await self.execute("DELETE FROM auth_sessions WHERE user_id = $1 AND expires_at <= now()", user_id)
