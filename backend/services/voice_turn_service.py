"""
Voice Turn Service

Writes one row to the record of how fast the agent started to answer (voice_turns). It only watches: a failed write is
logged and swallowed, so it can never make a call fail. Only ids, milliseconds and two flags are kept, never what was
said.
"""

from uuid import UUID

import asyncpg

from database import Database, db
from repository.voice_turn_repository import VoiceTurnRepository
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class VoiceTurnService:
    """
    Service for the turn timings (VoiceTurnTimer -> VoiceTurnService -> VoiceTurnRepository).

    Attributes:
        request_id: Unique identifier for tracking the call across log lines
        database: Where the connection is borrowed from (tests pass their own)
    """

    def __init__(self, request_id: str, database: Database | None = None):
        """
        Args:
            request_id: Unique request identifier
            database: The database (tests pass one connected to a test database)
        """
        self.request_id = request_id
        self.database = database or db

    async def record(
        self,
        distributor_id: UUID,
        salesman_id: UUID,
        session_id: UUID,
        ttft_ms: int,
        anchor: str,
        had_tools: bool,
        late_transcript: bool,
    ) -> bool:
        """
        Saves one turn. Returns True when it was saved and False when it was not (the database did not answer, or
        refused the values); it never raises.
        """
        try:
            async with self.database.acquire() as conn:
                await VoiceTurnRepository(self.request_id, conn).create(
                    distributor_id, salesman_id, session_id, ttft_ms, anchor, had_tools, late_transcript
                )
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' A voice turn was not saved", self.request_id, exc_info=safe_exc_info(e))
            return False
        logger.debug("request_id: '%s' Voice turn saved (ttft_ms: %d, anchor: %s)", self.request_id, ttft_ms, anchor)
        return True
