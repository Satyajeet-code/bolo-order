"""
Distributor Repository Module

Database queries for the distributors table. SQL only: no transactions, no logging.
"""

from uuid import UUID

from repository.base_repository import BaseRepository


class DistributorRepository(BaseRepository):
    """Queries for distributors."""

    table = "distributors"

    async def create(self, name: str) -> UUID:
        """Adds a distribution and returns its id."""
        return await self.fetch_value("INSERT INTO distributors (name) VALUES ($1) RETURNING id", name)

    async def next_order_number(self, distributor_id: UUID) -> str:
        """
        The next order number of the distribution ("BO-1001", then "BO-1002"). The counter row is locked until the
        transaction ends, so two orders can never get the same number; a number given in a transaction that is rolled
        back is simply not used (a gap is harmless, a repeat is not).
        """
        sequence = await self.fetch_value(
            "UPDATE distributors SET order_seq = order_seq + 1 WHERE id = $1 RETURNING order_seq", distributor_id
        )
        return f"BO-{sequence}"
