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

    async def read_open_draft(
        self, distributor_id: UUID, salesman_id: UUID, session_id: UUID, for_update: bool = False
    ) -> asyncpg.Record | None:
        """
        This call's draft (id and shop_name), or None when the call has none. FOR SHARE: a change of the draft's items
        that is under way finishes first, so what is read afterwards in the same transaction is one consistent order.
        With for_update the draft is locked for writing instead (the read-back saves its signature on it).
        """
        lock = "FOR UPDATE" if for_update else "FOR SHARE"  # one of two fixed words, never request data
        return await self.fetch_one(
            f"""
            SELECT id, shop_name FROM orders
            WHERE session_id = $1 AND distributor_id = $2 AND salesman_id = $3 AND status = 'draft'
            {lock}
            """,
            session_id,
            distributor_id,
            salesman_id,
        )

    async def set_readback_signature(self, order_id: UUID, signature: str) -> None:
        """Remembers which read-back sentence the salesman last heard for this draft (the caller holds its lock)."""
        await self.execute("UPDATE orders SET readback_signature = $2 WHERE id = $1", order_id, signature)

    async def lock_order_to_post(
        self, distributor_id: UUID, salesman_id: UUID, session_id: UUID
    ) -> asyncpg.Record | None:
        """
        The call's latest order that is open or was posted (draft, pending_approval, approved, posting, posted), locked
        until the transaction ends, or None when the call has none. A second post_order for the same order waits here
        and then finds it already posting or posted. The distribution and the salesman are part of the match.
        """
        return await self.fetch_one(
            """
            SELECT id, shop_name, status, number, readback_signature FROM orders
            WHERE session_id = $1 AND distributor_id = $2 AND salesman_id = $3
              AND status IN ('draft', 'pending_approval', 'approved', 'posting', 'posted')
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            FOR UPDATE
            """,
            session_id,
            distributor_id,
            salesman_id,
        )

    async def lock_order_by_id(self, distributor_id: UUID, order_id: UUID) -> asyncpg.Record | None:
        """An order of this distribution found by its id (the owner's page knows ids, not calls), locked; or None."""
        return await self.fetch_one(
            """
            SELECT id, shop_name, status, number, readback_signature FROM orders
            WHERE id = $1 AND distributor_id = $2
            FOR UPDATE
            """,
            order_id,
            distributor_id,
        )

    async def has_order_pending_approval(self, distributor_id: UUID, salesman_id: UUID, session_id: UUID) -> bool:
        """Whether this call has an order held for the owner's decision (it must not start another meanwhile)."""
        return bool(
            await self.fetch_value(
                """
                SELECT 1 FROM orders
                WHERE session_id = $1 AND distributor_id = $2 AND salesman_id = $3 AND status = 'pending_approval'
                """,
                session_id,
                distributor_id,
                salesman_id,
            )
        )

    async def move_status(self, order_id: UUID, from_status: str, to_status: str) -> bool:
        """
        Moves an order from one status to the next one, only if it is in `from_status` now (the caller holds its lock).
        The pairs used: draft -> pending_approval (held), pending_approval -> approved or draft (decided or expired).
        """
        moved = await self.fetch_value(
            "UPDATE orders SET status = $3 WHERE id = $1 AND status = $2 RETURNING id", order_id, from_status, to_status
        )
        return moved is not None

    async def start_posting(self, order_id: UUID, number: str) -> str | None:
        """
        Moves a draft or approved order to 'posting', giving it `number` when it has none yet (an order that already
        has one keeps it). Returns the order's number, or None when the order is no longer a draft or approved one.
        """
        return await self.fetch_value(
            """
            UPDATE orders SET status = 'posting', number = COALESCE(number, $2)
            WHERE id = $1 AND status IN ('draft', 'approved')
            RETURNING number
            """,
            order_id,
            number,
        )

    async def replace_number(self, order_id: UUID, number: str) -> None:
        """Gives a posting order another number, because Tally already holds the first one for another order."""
        await self.execute("UPDATE orders SET number = $2 WHERE id = $1 AND status = 'posting'", order_id, number)

    async def mark_posted(self, order_id: UUID, master_id: str | None) -> bool:
        """The order is in Tally. False when it was not 'posting' (nothing is changed then)."""
        status = await self.fetch_value(
            """
            UPDATE orders SET status = 'posted', posted_at = now(), tally_master_id = $2
            WHERE id = $1 AND status = 'posting'
            RETURNING status
            """,
            order_id,
            master_id,
        )
        return status is not None

    async def mark_failed(self, order_id: UUID) -> None:
        """Tally refused the order for good (it said why): the order is closed and nothing was created."""
        await self.execute("UPDATE orders SET status = 'failed' WHERE id = $1 AND status = 'posting'", order_id)

    async def find_order_to_cancel(
        self, distributor_id: UUID, salesman_id: UUID, number: str | None, for_update: bool = False
    ) -> asyncpg.Record | None:
        """
        The salesman's own order that a cancel is about, or None. With a number: his order with that number, posted or
        already reversed. Without one: his most recent posted order. Another salesman's order, or another
        distribution's, is never found: it is the same answer as an order that does not exist.
        """
        lock = "FOR UPDATE" if for_update else ""  # one of two fixed words, never request data
        return await self.fetch_one(
            f"""
            SELECT id, shop_name, status, number, cancel_signature FROM orders
            WHERE distributor_id = $1 AND salesman_id = $2
              AND (($3::text IS NOT NULL AND number = $3 AND status IN ('posted', 'reversed'))
                   OR ($3::text IS NULL AND status = 'posted'))
            ORDER BY posted_at DESC NULLS LAST, id DESC
            LIMIT 1
            {lock}
            """,
            distributor_id,
            salesman_id,
            number,
        )

    async def lock_order_to_finish_cancel(self, distributor_id: UUID, order_id: UUID) -> asyncpg.Record | None:
        """An order of this distribution found by its id and locked, for the moment Tally has cancelled it; or None."""
        return await self.fetch_one(
            "SELECT id, status, number FROM orders WHERE id = $1 AND distributor_id = $2 FOR UPDATE",
            order_id,
            distributor_id,
        )

    async def set_cancel_signature(self, order_id: UUID, signature: str) -> None:
        """Remembers which cancel question this order was last asked in (see utils/readback.cancel_signature)."""
        await self.execute("UPDATE orders SET cancel_signature = $2 WHERE id = $1", order_id, signature)

    async def mark_reversed(self, order_id: UUID) -> bool:
        """Tally cancelled the order: it is reversed. False when it was not 'posted' (nothing is changed then)."""
        status = await self.fetch_value(
            "UPDATE orders SET status = 'reversed' WHERE id = $1 AND status = 'posted' RETURNING status", order_id
        )
        return status is not None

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
