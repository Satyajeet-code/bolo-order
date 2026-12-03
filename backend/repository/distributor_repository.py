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
