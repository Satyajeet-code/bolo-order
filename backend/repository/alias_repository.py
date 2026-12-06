"""
Alias Repository Module

Database queries for the nicknames of shops and products. SQL only: no transactions, no logging.
"""

from uuid import UUID

import asyncpg

from repository.base_repository import BaseRepository


class AliasRepository(BaseRepository):
    """Queries for name_aliases."""

    table = "name_aliases"

    async def list_for(self, distributor_id: UUID) -> list[asyncpg.Record]:
        """Every nickname of one distribution, shops first, then by nickname."""
        return await self.fetch_all(
            "SELECT id, kind, alias, target FROM name_aliases WHERE distributor_id = $1 ORDER BY kind DESC, alias_key",
            distributor_id,
        )

    async def add(
        self, distributor_id: UUID, kind: str, alias: str, alias_key: str, target: str
    ) -> asyncpg.Record | None:
        """Adds a nickname. Returns the row, or None when the distribution already has this nickname for this kind."""
        return await self.fetch_one(
            """
            INSERT INTO name_aliases (distributor_id, kind, alias, alias_key, target)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (distributor_id, kind, alias_key) DO NOTHING
            RETURNING id, kind, alias, target
            """,
            distributor_id,
            kind,
            alias,
            alias_key,
            target,
        )

    async def delete(self, distributor_id: UUID, alias_id: UUID) -> bool:
        """Removes a nickname of this distribution. False when there is none (or it belongs to another)."""
        tag = await self.execute(
            "DELETE FROM name_aliases WHERE id = $1 AND distributor_id = $2", alias_id, distributor_id
        )
        return tag == "DELETE 1"

    async def similar(self, distributor_id: UUID, kind: str, query_key: str, limit: int) -> list[asyncpg.Record]:
        """
        The nicknames that resemble what was said (pg_trgm), most similar first. Three ways, because people say a
        nickname alone, inside a sentence, or only a part of it: the whole texts are alike, the nickname is a word of
        what was said, or what was said is a word of the nickname. RapidFuzz re-ranks the answer afterwards.
        """
        return await self.fetch_all(
            """
            SELECT alias, target FROM name_aliases
            WHERE distributor_id = $1 AND kind = $2
              AND (alias_key % $3 OR alias_key <% $3 OR $3 <% alias_key)
            ORDER BY greatest(similarity(alias_key, $3), word_similarity(alias_key, $3)) DESC
            LIMIT $4
            """,
            distributor_id,
            kind,
            query_key,
            limit,
        )
