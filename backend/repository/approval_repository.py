"""
Approval Repository Module

Database queries for the approvals table. SQL only: no transactions, no logging.
"""

from uuid import UUID

import asyncpg

from repository.base_repository import BaseRepository


class ApprovalRepository(BaseRepository):
    """Queries for approvals."""

    table = "approvals"

    async def create(
        self,
        distributor_id: UUID,
        order_id: UUID,
        requested_by: UUID,
        credit_limit: float,
        credit_used: float,
        order_total: float,
        wait_seconds: int,
    ) -> asyncpg.Record:
        """Opens an approval for the order, valid for `wait_seconds`. Returns its id and expires_at."""
        return await self.fetch_one(
            """
            INSERT INTO approvals (distributor_id, order_id, requested_by, reason, credit_limit, credit_used,
                                   order_total, expires_at)
            VALUES ($1, $2, $3, 'credit_limit', $4, $5, $6, now() + make_interval(secs => $7))
            RETURNING id, expires_at
            """,
            distributor_id,
            order_id,
            requested_by,
            credit_limit,
            credit_used,
            order_total,
            wait_seconds,
        )

    async def find_pending_for_order(self, order_id: UUID) -> asyncpg.Record | None:
        """The order's open approval (id and expires_at), or None."""
        return await self.fetch_one(
            "SELECT id, expires_at FROM approvals WHERE order_id = $1 AND status = 'pending'", order_id
        )

    async def lock(self, distributor_id: UUID, approval_id: UUID) -> asyncpg.Record | None:
        """
        The approval of this distribution (so the owner of one distribution can never reach another's), locked until
        the transaction ends: two decisions at once wait for each other. `is_expired` is the database's own clock.
        """
        return await self.fetch_one(
            """
            SELECT id, order_id, status, requested_by, (expires_at <= now()) AS is_expired FROM approvals
            WHERE id = $1 AND distributor_id = $2
            FOR UPDATE
            """,
            approval_id,
            distributor_id,
        )

    async def decide(self, approval_id: UUID, status: str, decided_by: UUID) -> bool:
        """Records the owner's decision ('approved' or 'rejected') on an open approval. False if it was not open."""
        decided = await self.fetch_value(
            """
            UPDATE approvals SET status = $2, decided_by = $3, decided_at = now()
            WHERE id = $1 AND status = 'pending'
            RETURNING id
            """,
            approval_id,
            status,
            decided_by,
        )
        return decided is not None

    async def expire(self, approval_id: UUID) -> bool:
        """Closes an open approval that nobody decided in time. False if it was not open."""
        expired = await self.fetch_value(
            "UPDATE approvals SET status = 'expired' WHERE id = $1 AND status = 'pending' RETURNING id", approval_id
        )
        return expired is not None

    async def expire_stale(self, distributor_id: UUID) -> list[UUID]:
        """Closes every open approval of the distribution that is past its time. Returns the ids of their orders."""
        rows = await self.fetch_all(
            """
            UPDATE approvals SET status = 'expired'
            WHERE distributor_id = $1 AND status = 'pending' AND expires_at <= now()
            RETURNING order_id
            """,
            distributor_id,
        )
        return [row["order_id"] for row in rows]

    async def list_pending(self, distributor_id: UUID) -> list[asyncpg.Record]:
        """
        What still needs the owner, oldest first, with the shop and the salesman who asked: the open approvals, and the
        approved ones whose order is not in Tally yet (Tally did not answer, or the order could not be sent as it was),
        so that he can press Approve again.
        """
        return await self.fetch_all(
            """
            SELECT a.id, a.order_id, a.status, o.shop_name, u.email AS salesman_email, a.order_total, a.credit_limit,
                   a.credit_used, a.created_at, a.expires_at
            FROM approvals a
            JOIN orders o ON o.id = a.order_id
            JOIN users u ON u.id = a.requested_by
            WHERE a.distributor_id = $1
              AND (a.status = 'pending' OR (a.status = 'approved' AND o.status IN ('approved', 'posting')))
            ORDER BY a.created_at, a.id
            """,
            distributor_id,
        )

    async def read_state(self, distributor_id: UUID, approval_id: UUID) -> asyncpg.Record | None:
        """
        Where an approval is now, for the call that is waiting: its status, whether its time is up, and its order's
        status and number. Nothing is locked: it is only looked at.
        """
        return await self.fetch_one(
            """
            SELECT a.status, (a.expires_at <= now()) AS is_expired, o.status AS order_status, o.number AS order_number
            FROM approvals a JOIN orders o ON o.id = a.order_id
            WHERE a.id = $1 AND a.distributor_id = $2
            """,
            approval_id,
            distributor_id,
        )
