"""
Outbox Repository Module

Database queries for the outbox table: the jobs that follow a saved order. SQL only: no transactions, no logging.
The moves of a job are  pending -> in_progress -> done | pending (a retry, later) | dead,  and  dead -> pending  when
an admin retries it. Every move is one UPDATE that names the state it starts from, so two workers can never both
take the same attempt.
"""

from typing import Any
from uuid import UUID

import asyncpg

from repository.base_repository import BaseRepository

_COLUMNS = (
    "id, distributor_id, order_id, target, action, payload, status, attempts, max_attempts, "
    "created_at, last_error, external_id"
)


class OutboxRepository(BaseRepository):
    """Queries for outbox."""

    table = "outbox"

    async def create(
        self, distributor_id: UUID, order_id: UUID, target: str, action: str, payload: dict[str, Any]
    ) -> UUID | None:
        """
        Writes a job. An order has one job of each target and action: when it exists already nothing is written and
        None comes back (the order was finished a second time).
        """
        return await self.fetch_value(
            """
            INSERT INTO outbox (distributor_id, order_id, target, action, payload)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (order_id, target, action) DO NOTHING
            RETURNING id
            """,
            distributor_id,
            order_id,
            target,
            action,
            payload,  # the pool's jsonb codec (database.py) turns the dict into JSON
        )

    async def claim(self, outbox_id: UUID, lease_seconds: float) -> asyncpg.Record | None:
        """
        Takes the next attempt of a job: it becomes 'in_progress' and its attempts go up by one. Only a pending job
        can be taken, or one whose last attempt began more than `lease_seconds` ago and never ended (the process
        died). Returns the job, or None when somebody else has it or it is finished.
        """
        return await self.fetch_one(
            f"""
            UPDATE outbox
            SET status = 'in_progress', attempts = attempts + 1, claimed_at = now()
            WHERE id = $1
              AND (status = 'pending'
                   OR (status = 'in_progress' AND claimed_at < now() - make_interval(secs => $2)))
            RETURNING {_COLUMNS}
            """,
            outbox_id,
            float(lease_seconds),
        )

    async def mark_done(self, outbox_id: UUID, external_id: str | None) -> bool:
        """The job succeeded. True when this attempt was still the one in progress."""
        return (
            await self.fetch_value(
                """
                UPDATE outbox SET status = 'done', external_id = $2, last_error = NULL, claimed_at = NULL
                WHERE id = $1 AND status = 'in_progress'
                RETURNING true
                """,
                outbox_id,
                external_id,
            )
            is True
        )

    async def mark_retry(self, outbox_id: UUID, error: str, delay_seconds: float) -> bool:
        """The attempt failed but may work later: pending again, not before `delay_seconds` from now."""
        return (
            await self.fetch_value(
                """
                UPDATE outbox
                SET status = 'pending', last_error = $2, claimed_at = NULL,
                    next_attempt_at = now() + make_interval(secs => $3)
                WHERE id = $1 AND status = 'in_progress'
                RETURNING true
                """,
                outbox_id,
                error,
                float(delay_seconds),
            )
            is True
        )

    async def mark_dead(self, outbox_id: UUID, error: str) -> bool:
        """The job failed for good. (The dead-letter queue records it in the same transaction.)"""
        return (
            await self.fetch_value(
                """
                UPDATE outbox SET status = 'dead', last_error = $2, claimed_at = NULL
                WHERE id = $1 AND status = 'in_progress'
                RETURNING true
                """,
                outbox_id,
                error,
            )
            is True
        )

    async def reset_for_retry(self, outbox_id: UUID) -> bool:
        """
        Puts a dead job back in the queue with 0 attempts, due now (the dead-letter queue's retry calls this).
        False when the job is not dead (it does not exist, or it already runs).
        """
        return (
            await self.fetch_value(
                """
                UPDATE outbox
                SET status = 'pending', attempts = 0, next_attempt_at = now(), claimed_at = NULL
                WHERE id = $1 AND status = 'dead'
                RETURNING true
                """,
                outbox_id,
            )
            is True
        )

    async def list_due(self, lease_seconds: float, limit: int) -> list[UUID]:
        """
        The ids of the jobs to run now, oldest due first: pending ones whose time has come, and in-progress ones whose
        attempt began more than `lease_seconds` ago (the process that took it died).
        """
        rows = await self.fetch_all(
            """
            SELECT id FROM outbox
            WHERE (status = 'pending' AND next_attempt_at <= now())
               OR (status = 'in_progress' AND claimed_at < now() - make_interval(secs => $1))
            ORDER BY next_attempt_at
            LIMIT $2
            """,
            float(lease_seconds),
            limit,
        )
        return [row["id"] for row in rows]
