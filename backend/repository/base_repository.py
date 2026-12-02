"""
Base Repository Module

The database layer (route -> controller -> service -> repository). A repository is the only place that holds
the SQL of its table. It returns asyncpg Records; the service applies the business rules and formats the result.

Rules for every repository:
- It never opens or commits a transaction. It runs on the connection the service gives it, and the service wraps
  everything that must be saved together in `async with conn.transaction():`.
- It holds no business rules.
- It does not log: it raises the error, and the service logs it (one log line per error, with safe_exc_info()).
- Every value goes into the query as a parameter ($1, $2, ...). Never build SQL from request data.
"""

import re
from typing import Any
from uuid import UUID

import asyncpg

_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")


class BaseRepository:
    """
    The methods that are the same for every table. Each child repository sets `table` and adds its own queries
    (lookups by a human-readable number, search, filters).

    Attributes:
        request_id: Unique identifier of the request (the same one as the service that created this repository)
        conn: asyncpg connection of the request (a transaction may be open on it, opened by the service)
        table: Name of the table this repository reads and writes (set by each child class)
    """

    table: str = ""

    def __init__(self, request_id: str, conn: asyncpg.Connection):
        """
        Initialize the repository.

        Args:
            request_id: Unique request identifier
            conn: asyncpg connection
        """
        self.request_id = request_id
        self.conn = conn

    async def fetch_one(self, query: str, *args: Any) -> asyncpg.Record | None:
        """The first row of the query, or None."""
        return await self.conn.fetchrow(query, *args)

    async def fetch_all(self, query: str, *args: Any) -> list[asyncpg.Record]:
        """Every row of the query."""
        return list(await self.conn.fetch(query, *args))

    async def fetch_value(self, query: str, *args: Any) -> Any:
        """The first column of the first row, or None."""
        return await self.conn.fetchval(query, *args)

    async def execute(self, query: str, *args: Any) -> str:
        """Runs a statement that returns no rows. Returns the command tag, e.g. 'UPDATE 1'."""
        return await self.conn.execute(query, *args)

    def _table(self) -> str:
        """The table name, checked once more: it is put into the SQL text, so it must be a plain identifier."""
        if not _IDENTIFIER.match(self.table):
            raise ValueError(f"{type(self).__name__}.table must be a plain lower-case identifier")
        return self.table

    async def get_by_id(self, id: UUID | str) -> asyncpg.Record | None:
        """The row whose primary key `id` is exactly this value, or None."""
        return await self.fetch_one(f"SELECT * FROM {self._table()} WHERE id = $1", id)

    async def list_all(self) -> list[asyncpg.Record]:
        """Every row, in no particular order."""
        return await self.fetch_all(f"SELECT * FROM {self._table()}")
