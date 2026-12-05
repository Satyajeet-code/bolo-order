"""
Catalog Service

Finds the Tally shop or product that the salesman means. The names are read live from Tally on every call (nothing is
copied into our database), so a shop or an item added in Tally is found at once.

Matching rules are in utils/matching.py. Spoken text and Tally names are personal data: never logged. The logs
carry the decision, the number of candidates and the best score.
"""

from integrations.tally import TallyIntegration
from schemas.catalog import MatchResult
from utils.errors import TallyResponseError, TallyUnavailableError
from utils.helpers import safe_exc_info
from utils.logger import AppLogger
from utils.matching import match_name

logger = AppLogger.get_logger(__file__)


class CatalogService:
    """
    Service for finding shops and products (tool -> CatalogService -> TallyIntegration).

    Attributes:
        request_id: Unique identifier for tracking the call across log lines
        tally: The Tally integration used for the reads
    """

    # The Tally group of customers. Other ledgers (Cash, Sales Account, banks) are never offered as a shop.
    CUSTOMER_GROUP = "Sundry Debtors"

    def __init__(self, request_id: str, tally: TallyIntegration | None = None):
        """
        Args:
            request_id: Unique request identifier
            tally: A Tally integration (tests pass one with a fake transport)
        """
        self.request_id = request_id
        self.tally = tally or TallyIntegration(request_id=request_id)

    async def find_shop(self, spoken_name: str) -> MatchResult:
        """
        Match a spoken shop name against the customers in Tally.

        Raises:
            TallyUnavailableError: Tally did not answer (or its breaker is open)
            TallyResponseError: Tally's answer could not be read
        """
        try:
            ledgers = await self.tally.get_ledger_balances()
        except (TallyUnavailableError, TallyResponseError) as e:
            logger.error("request_id: '%s' Shop look-up failed", self.request_id, exc_info=safe_exc_info(e))
            raise
        names = [(ledger.name, None) for ledger in ledgers if ledger.group == self.CUSTOMER_GROUP]
        return self._decide("shop", spoken_name, names)

    async def find_product(self, spoken_name: str) -> MatchResult:
        """
        Match a spoken product name against the stock items in Tally. Each candidate carries Tally's unit.

        Raises:
            TallyUnavailableError: Tally did not answer (or its breaker is open)
            TallyResponseError: Tally's answer could not be read
        """
        try:
            items = await self.tally.get_stock_items()
        except (TallyUnavailableError, TallyResponseError) as e:
            logger.error("request_id: '%s' Product look-up failed", self.request_id, exc_info=safe_exc_info(e))
            raise
        return self._decide("product", spoken_name, [(item.name, item.unit) for item in items])

    def _decide(self, kind: str, spoken_name: str, names: list[tuple[str, str | None]]) -> MatchResult:
        result = match_name(spoken_name, names)
        logger.info(
            "request_id: '%s' Matched a %s (decision: %s, candidates: %d, best score: %s, names in Tally: %d)",
            self.request_id,
            kind,
            result.decision,
            len(result.candidates),
            result.candidates[0].score if result.candidates else None,
            len(names),
        )
        return result
