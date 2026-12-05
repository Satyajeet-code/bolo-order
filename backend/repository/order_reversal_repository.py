"""
Order Reversal Repository Module

Database queries for the order_reversals table: the record that a posted order was cancelled. SQL only: no
transactions, no logging. A record is never changed or deleted.
"""

from uuid import UUID

from repository.base_repository import BaseRepository


class OrderReversalRepository(BaseRepository):
    """Queries for order_reversals."""

    table = "order_reversals"

    async def create(self, distributor_id: UUID, order_id: UUID, cancelled_by: UUID, number: str, reason: str) -> bool:
        """
        Writes the reversal of an order. An order has one: when it already has its record nothing is written and False
        comes back (a second cancel of the same order, or a retry after the first one was only half finished).
        """
        written = await self.fetch_value(
            """
            INSERT INTO order_reversals (distributor_id, order_id, cancelled_by, number, reason)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (order_id) DO NOTHING
            RETURNING id
            """,
            distributor_id,
            order_id,
            cancelled_by,
            number,
            reason,
        )
        return written is not None
