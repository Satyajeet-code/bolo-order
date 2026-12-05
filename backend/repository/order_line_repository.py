"""
Order Line Repository Module

Database queries for the order_lines table. SQL only: no transactions, no logging.
"""

from uuid import UUID

import asyncpg

from repository.base_repository import BaseRepository


class OrderLineRepository(BaseRepository):
    """Queries for the items of an order."""

    table = "order_lines"

    async def set_line(
        self, order_id: UUID, item_name: str, unit: str, packets: int, unit_price: float, line_total: float
    ) -> asyncpg.Record:
        """
        Puts the product on the order, or changes it when it is already there (the case of the name does not matter).
        Returns packets, unit_price, line_total and previous_packets (None when the line is new). The caller holds the
        order's lock (OrderRepository.lock_open_draft), so previous_packets is the value this statement replaces.
        """
        return await self.fetch_one(
            """
            WITH previous AS (
                SELECT packets FROM order_lines WHERE order_id = $1 AND lower(item_name) = lower($2)
            )
            INSERT INTO order_lines (order_id, item_name, unit, packets, unit_price, line_total)
            VALUES ($1, $2, $3, $4, $5, $6)
            ON CONFLICT (order_id, lower(item_name))
            DO UPDATE SET item_name = EXCLUDED.item_name, unit = EXCLUDED.unit, packets = EXCLUDED.packets,
                          unit_price = EXCLUDED.unit_price, line_total = EXCLUDED.line_total
            RETURNING packets, unit_price, line_total, (SELECT packets FROM previous) AS previous_packets
            """,
            order_id,
            item_name,
            unit,
            packets,
            unit_price,
            line_total,
        )

    async def remove_line(self, order_id: UUID, item_name: str) -> asyncpg.Record | None:
        """
        Takes the product off the order (the case of the name does not matter). Returns the removed line's item_name,
        unit and packets, or None when the product was not on the order. Only a draft has lines that change: the caller
        holds the draft's lock (OrderRepository.lock_open_draft).
        """
        return await self.fetch_one(
            """
            DELETE FROM order_lines
            WHERE order_id = $1 AND lower(item_name) = lower($2)
            RETURNING item_name, unit, packets
            """,
            order_id,
            item_name,
        )

    async def count_lines(self, order_id: UUID) -> int:
        """How many products are on the order."""
        return await self.fetch_value("SELECT count(*) FROM order_lines WHERE order_id = $1", order_id)

    async def has_line(self, order_id: UUID, item_name: str) -> bool:
        """Whether the product is already on the order (the case of the name does not matter)."""
        return bool(
            await self.fetch_value(
                "SELECT 1 FROM order_lines WHERE order_id = $1 AND lower(item_name) = lower($2)", order_id, item_name
            )
        )

    async def list_lines(self, order_id: UUID) -> list[asyncpg.Record]:
        """The products of the order (name, unit, packets, unit_price, line_total), in the order they were added."""
        return await self.fetch_all(
            """
            SELECT item_name, unit, packets, unit_price, line_total FROM order_lines
            WHERE order_id = $1 ORDER BY created_at, id
            """,
            order_id,
        )

    async def line_totals(self, order_id: UUID) -> list[float]:
        """The total of every line, to be added up by the caller (to the paisa, in Python, not in SQL floats)."""
        rows = await self.fetch_all("SELECT line_total FROM order_lines WHERE order_id = $1", order_id)
        return [row["line_total"] for row in rows]
