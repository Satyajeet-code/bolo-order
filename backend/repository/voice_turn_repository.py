"""
Voice Turn Repository Module

Database queries for the voice_turns table: how long the agent took to start answering, per turn. SQL only: no
transactions, no logging. A row is written once and never changed.
"""

from uuid import UUID

from repository.base_repository import BaseRepository


class VoiceTurnRepository(BaseRepository):
    """Queries for voice_turns."""

    table = "voice_turns"

    async def create(
        self,
        distributor_id: UUID,
        salesman_id: UUID,
        session_id: UUID,
        ttft_ms: int,
        anchor: str,
        had_tools: bool,
        late_transcript: bool,
    ) -> None:
        """Writes one turn. What was said is never part of it."""
        await self.execute(
            """
            INSERT INTO voice_turns
                (distributor_id, salesman_id, session_id, ttft_ms, anchor, had_tools, late_transcript)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            """,
            distributor_id,
            salesman_id,
            session_id,
            ttft_ms,
            anchor,
            had_tools,
            late_transcript,
        )
