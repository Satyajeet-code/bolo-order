"""
Dead Letter Repository Module

Database queries of the dead_letters table (route -> DeadLetterController -> DeadLetterService -> DeadLetterRepository).
It never touches the outbox table: A's dispatcher marks the outbox row 'dead' itself.
"""

from uuid import UUID

import asyncpg

from repository.base_repository import BaseRepository
from services.outbox.types import OutboxRow

_COLUMNS = (
    "id, outbox_id, distributor_id, order_id, target, action, attempts, final_error, "
    "moved_at, alerted_at, retried_at, retried_by"
)


class DeadLetterRepository(BaseRepository):
    """Queries for the dead_letters table."""

    table = "dead_letters"

    async def record(self, row: OutboxRow, final_error: str) -> bool:
        """
        Parks a failed outbox job. True when a new dead letter was written (the caller then raises the alert),
        False when this job already has an open one: calling it twice for the same job leaves one row.

        A job that an admin has retried and that then failed again counts as a new failure: its row is reset
        (retried_at / retried_by cleared, attempts and error replaced) and True is returned, so the alert fires
        again. Without that, the second death of a retried job would be silent.
        """
        written = await self.fetch_value(
            """
            INSERT INTO dead_letters
                (outbox_id, distributor_id, order_id, target, action, attempts, final_error, alerted_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, now())
            ON CONFLICT (outbox_id) DO UPDATE SET
                distributor_id = EXCLUDED.distributor_id,
                order_id       = EXCLUDED.order_id,
                target         = EXCLUDED.target,
                action         = EXCLUDED.action,
                attempts       = EXCLUDED.attempts,
                final_error    = EXCLUDED.final_error,
                moved_at       = now(),
                alerted_at     = now(),
                retried_at     = NULL,
                retried_by     = NULL
            WHERE dead_letters.retried_at IS NOT NULL
            RETURNING id
            """,
            row.id,
            row.distributor_id,
            row.order_id,
            row.target,
            row.action,
            row.attempts,
            final_error,
        )
        return written is not None

    async def list_recent(self, distributor_id: UUID | None, limit: int) -> list[asyncpg.Record]:
        """The newest dead letters first. `distributor_id` None means every distribution."""
        return await self.fetch_all(
            f"""
            SELECT {_COLUMNS}
            FROM dead_letters
            WHERE ($1::uuid IS NULL OR distributor_id = $1)
            ORDER BY moved_at DESC
            LIMIT $2
            """,
            distributor_id,
            limit,
        )

    async def mark_retried(self, outbox_id: UUID, actor_id: UUID, distributor_id: UUID | None) -> bool:
        """
        Records who retried the job and when. False when there is no such dead letter (or, when `distributor_id`
        is given, none that belongs to that distribution).
        """
        retried = await self.fetch_value(
            """
            UPDATE dead_letters
            SET retried_at = now(), retried_by = $2
            WHERE outbox_id = $1 AND ($3::uuid IS NULL OR distributor_id = $3)
            RETURNING id
            """,
            outbox_id,
            actor_id,
            distributor_id,
        )
        return retried is not None
