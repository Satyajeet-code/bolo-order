"""
Catalog Service

Finds the Tally shop or product that the salesman means. The names are read live from Tally on every call (nothing is
copied into our database), so a shop or an item added in Tally is found at once.

Nicknames (name_aliases) are the one thing we store: pg_trgm finds the nicknames that resemble what was said, then
utils/matching.py scores them together with the Tally names (RapidFuzz). A database that does not answer only means no
nicknames for this call: the Tally names still match.

Matching rules are in utils/matching.py. Spoken text and Tally names are personal data: never logged. The logs
carry the decision, the number of candidates and the best score.
"""

from uuid import UUID

import asyncpg

from database import Database, db
from integrations.tally import TallyIntegration
from repository.alias_repository import AliasRepository
from schemas.catalog import MatchResult
from utils.errors import TallyResponseError, TallyUnavailableError
from utils.helpers import safe_exc_info
from utils.logger import AppLogger
from utils.matching import match_name, normalise

logger = AppLogger.get_logger(__file__)


class CatalogService:
    """
    Service for finding shops and products (tool -> CatalogService -> TallyIntegration).

    Attributes:
        request_id: Unique identifier for tracking the call across log lines
        tally: The Tally integration used for the reads
        database: The database that holds the nicknames
    """

    # How many nicknames pg_trgm hands to RapidFuzz for one name that was said.
    ALIAS_CANDIDATES = 10

    # The Tally group of customers. Other ledgers (Cash, Sales Account, banks) are never offered as a shop.
    CUSTOMER_GROUP = "Sundry Debtors"

    def __init__(self, request_id: str, tally: TallyIntegration | None = None, database: Database | None = None):
        """
        Args:
            request_id: Unique request identifier
            tally: A Tally integration (tests pass one with a fake transport)
            database: The database of the nicknames (tests pass their own)
        """
        self.request_id = request_id
        self.tally = tally or TallyIntegration(request_id=request_id)
        self.database = database or db

    async def shop_names(self) -> list[tuple[str, str | None]]:
        """Every customer in Tally (name, None). Raises TallyUnavailableError or TallyResponseError."""
        try:
            ledgers = await self.tally.get_ledger_balances()
        except (TallyUnavailableError, TallyResponseError) as e:
            logger.error("request_id: '%s' Shop look-up failed", self.request_id, exc_info=safe_exc_info(e))
            raise
        return [(ledger.name, None) for ledger in ledgers if ledger.group == self.CUSTOMER_GROUP]

    async def product_names(self) -> list[tuple[str, str | None]]:
        """Every stock item in Tally (name, unit). Raises TallyUnavailableError or TallyResponseError."""
        try:
            items = await self.tally.get_stock_items()
        except (TallyUnavailableError, TallyResponseError) as e:
            logger.error("request_id: '%s' Product look-up failed", self.request_id, exc_info=safe_exc_info(e))
            raise
        return [(item.name, item.unit) for item in items]

    async def find_shop(self, spoken_name: str, distributor_id: UUID | None = None) -> MatchResult:
        """
        Match a spoken shop name against the customers in Tally (and the distribution's nicknames for shops).

        Raises:
            TallyUnavailableError: Tally did not answer (or its breaker is open)
            TallyResponseError: Tally's answer could not be read
        """
        names = await self.shop_names()
        aliases = await self._aliases("shop", spoken_name, distributor_id)
        return self._decide("shop", spoken_name, names, aliases)

    async def find_product(self, spoken_name: str, distributor_id: UUID | None = None) -> MatchResult:
        """
        Match a spoken product name against the stock items in Tally (and the nicknames for products). Each candidate
        carries Tally's unit.

        Raises:
            TallyUnavailableError: Tally did not answer (or its breaker is open)
            TallyResponseError: Tally's answer could not be read
        """
        names = await self.product_names()
        aliases = await self._aliases("product", spoken_name, distributor_id)
        return self._decide("product", spoken_name, names, aliases)

    async def _aliases(self, kind: str, spoken_name: str, distributor_id: UUID | None) -> list[tuple[str, str]]:
        """The (nickname, Tally name) pairs that resemble what was said. Empty when there is none, or no database."""
        key = normalise(spoken_name)
        if distributor_id is None or not key:
            return []
        try:
            async with self.database.acquire() as conn:
                rows = await AliasRepository(self.request_id, conn).similar(
                    distributor_id, kind, key, self.ALIAS_CANDIDATES
                )
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.warning(
                "request_id: '%s' Nicknames not read, matching on Tally names only",
                self.request_id,
                exc_info=safe_exc_info(e),
            )
            return []
        return [(row["alias"], row["target"]) for row in rows]

    def _decide(
        self,
        kind: str,
        spoken_name: str,
        names: list[tuple[str, str | None]],
        aliases: list[tuple[str, str]] | None = None,
    ) -> MatchResult:
        result = match_name(spoken_name, names, aliases)
        logger.info(
            "request_id: '%s' Matched a %s (decision: %s, candidates: %d, best score: %s, names in Tally: %d, "
            "nicknames tried: %d)",
            self.request_id,
            kind,
            result.decision,
            len(result.candidates),
            result.candidates[0].score if result.candidates else None,
            len(names),
            len(aliases or []),
        )
        return result
