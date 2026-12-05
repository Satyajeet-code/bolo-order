"""
Order Repository Module

Database queries for the orders table. SQL only: no transactions, no logging.
"""

from uuid import UUID

import asyncpg

from repository.base_repository import BaseRepository

# An order in any of these states is alive: it is, or is on its way to be, a real order.
ALIVE_STATUSES = ("draft", "validated", "pending_approval", "approved", "posting", "posted")


class OrderRepository(BaseRepository):
    """Queries for orders."""

    table = "orders"

    async def start_draft(
        self, distributor_id: UUID, salesman_id: UUID, session_id: UUID, shop_name: str, idempotency_key: UUID
    ) -> asyncpg.Record | None:
        """
        The draft of this voice call, created if the call has none yet. Returns id, shop_name, idempotency_key and
        `created` (False when the call already had a draft: it is returned, and its shop is set to this one, so a
        salesman who corrects the shop keeps one draft). One statement, so two calls at once cannot make two drafts.

        Returns None when the call's draft has items and this is another shop: the items were priced and checked for
        the first shop, so the draft is left as it is and the caller must say so.
        """
        return await self.fetch_one(
            """
            INSERT INTO orders (distributor_id, salesman_id, session_id, shop_name, idempotency_key)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (session_id) WHERE status = 'draft'
            DO UPDATE SET shop_name = EXCLUDED.shop_name
            WHERE orders.shop_name = EXCLUDED.shop_name
               OR NOT EXISTS (SELECT 1 FROM order_lines WHERE order_lines.order_id = orders.id)
            RETURNING id, shop_name, idempotency_key, (xmax = 0) AS created
            """,
            distributor_id,
            salesman_id,
            session_id,
            shop_name,
            idempotency_key,
        )

    async def lock_open_draft(self, distributor_id: UUID, salesman_id: UUID, session_id: UUID) -> UUID | None:
        """
        The id of this call's draft, locked until the transaction ends (so a change of its items or its shop waits for
        this one), or None when the call has no draft. The distribution and the salesman are part of the match: a call
        can only ever reach its own draft.
        """
        return await self.fetch_value(
            """
            SELECT id FROM orders
            WHERE session_id = $1 AND distributor_id = $2 AND salesman_id = $3 AND status = 'draft'
            FOR UPDATE
            """,
            session_id,
            distributor_id,
            salesman_id,
        )

    async def read_open_draft(self, distributor_id: UUID, salesman_id: UUID, session_id: UUID) -> asyncpg.Record | None:
        """
        This call's draft (id and shop_name), or None when the call has none. FOR SHARE: a change of the draft's items
        that is under way finishes first, so what is read afterwards in the same transaction is one consistent order.
        """
        return await self.fetch_one(
            """
            SELECT id, shop_name FROM orders
            WHERE session_id = $1 AND distributor_id = $2 AND salesman_id = $3 AND status = 'draft'
            FOR SHARE
            """,
            session_id,
            distributor_id,
            salesman_id,
        )

    async def count_other_alive_orders(
        self, distributor_id: UUID, shop_name: str, session_id: UUID, within_minutes: int
    ) -> int:
        """How many orders of this shop, from other voice calls, are alive and were started in the last minutes."""
        return await self.fetch_value(
            """
            SELECT count(*) FROM orders
            WHERE distributor_id = $1
              AND lower(shop_name) = lower($2)
              AND session_id <> $3
              AND status = ANY($4::text[])
              AND created_at > now() - make_interval(mins => $5)
            """,
            distributor_id,
            shop_name,
            session_id,
            list(ALIVE_STATUSES),
            within_minutes,
        )
