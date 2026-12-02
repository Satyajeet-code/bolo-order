"""
Health Repository Module

Database queries for the health check (route -> HealthController -> HealthService -> HealthRepository).
It reads PostgreSQL itself, not one of our tables. Nothing here changes data.
"""

from repository.base_repository import BaseRepository


class HealthRepository(BaseRepository):
    """Queries that tell whether the database is up and ready for Bolo Order."""

    async def ping(self) -> bool:
        """True when the database answers a trivial query."""
        return await self.fetch_value("SELECT 1") == 1

    async def server_version(self) -> str:
        """The PostgreSQL version, e.g. '16.4'."""
        return str(await self.fetch_value("SHOW server_version"))

    async def extension_installed(self, name: str) -> bool:
        """True when the extension (e.g. pg_trgm, which the shop and product matching needs) is installed."""
        return bool(await self.fetch_value("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = $1)", name))
