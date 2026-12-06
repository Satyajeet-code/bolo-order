"""
Reconciliation Repository Module

Database queries for the comparison of our orders with Tally. SQL only: no transactions, no logging.
"""

from typing import Any
from uuid import UUID

import asyncpg

from repository.base_repository import BaseRepository


class ReconciliationRepository(BaseRepository):
    """Queries for reconciliation_runs and the numbered orders it compares."""

    table = "reconciliation_runs"

    async def numbered_orders(self, distributor_id: UUID) -> list[asyncpg.Record]:
        """The orders of one distribution that have a number: their number and status."""
        return await self.fetch_all(
            "SELECT number, status FROM orders WHERE distributor_id = $1 AND number IS NOT NULL ORDER BY number",
            distributor_id,
        )

    async def all_numbers(self) -> list[str]:
        """Every order number we ever gave, of every distribution: a Tally order with none of them is not ours."""
        records = await self.fetch_all("SELECT number FROM orders WHERE number IS NOT NULL")
        return [record["number"] for record in records]

    async def save_run(
        self,
        distributor_id: UUID,
        ok: bool,
        duplicate_commits: int,
        tally_orders: int,
        our_orders: int,
        report: dict[str, Any],
    ) -> asyncpg.Record:
        """Writes one run and returns its id and time."""
        return await self.fetch_one(
            """
            INSERT INTO reconciliation_runs (distributor_id, ok, duplicate_commits, tally_orders, our_orders, report)
            VALUES ($1, $2, $3, $4, $5, $6::jsonb)
            RETURNING id, checked_at
            """,
            distributor_id,
            ok,
            duplicate_commits,
            tally_orders,
            our_orders,
            report,  # a dict: the pool's jsonb codec encodes it (json.dumps here would store a string)
        )

    async def latest_run(self, distributor_id: UUID) -> asyncpg.Record | None:
        """The newest run of the distribution (its report and time), or None."""
        return await self.fetch_one(
            """
            SELECT report, checked_at FROM reconciliation_runs
            WHERE distributor_id = $1 ORDER BY checked_at DESC LIMIT 1
            """,
            distributor_id,
        )

    async def run_counts(self, distributor_id: UUID) -> asyncpg.Record:
        """How many runs there were, and how many of them found a duplicate."""
        return await self.fetch_one(
            """
            SELECT count(*)::int AS runs_total,
                   count(*) FILTER (WHERE duplicate_commits > 0)::int AS runs_with_duplicates
            FROM reconciliation_runs WHERE distributor_id = $1
            """,
            distributor_id,
        )
