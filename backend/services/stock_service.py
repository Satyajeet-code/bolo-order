"""
Stock Service

Is this much of a product available? The rule (docs/PLAN.md section 3):

    available = Tally's closing stock - the quantity still pending in live Sales Orders

Tally does not subtract a Sales Order from its stock, so our code does. Cancelled orders do not count (Tally's own
pending screen leaves them out too). Both numbers are read live from Tally on every call.

This is advice for the conversation. It is not a reservation: another order can be placed a moment later, so the posting
of an order checks again. Product names and quantities are order contents: never logged.
"""

import math

from integrations.tally import TallyIntegration
from schemas.stock import StockCheckResult
from utils.errors import TallyResponseError, TallyUnavailableError, UnknownProduct
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class StockService:
    """
    Service for stock checks (tool -> StockService -> TallyIntegration).

    Attributes:
        request_id: Unique identifier for tracking the call across log lines
        tally: The Tally integration used for the reads
    """

    def __init__(self, request_id: str, tally: TallyIntegration | None = None):
        """
        Args:
            request_id: Unique request identifier
            tally: A Tally integration (tests pass one with a fake transport)
        """
        self.request_id = request_id
        self.tally = tally or TallyIntegration(request_id=request_id)

    async def check(self, item_name: str, packets: int) -> StockCheckResult:
        """
        Is `packets` of this product available?

        Args:
            item_name: The product's name as Tally has it (the case does not matter)
            packets: How many packets (units of the item) are wanted; at least 1

        Raises:
            UnknownProduct: Tally has no stock item with this name
            TallyUnavailableError: Tally did not answer (or its breaker is open)
            TallyResponseError: Tally's answer could not be read
        """
        try:
            items = await self.tally.get_stock_items()
            pending = await self.tally.pending_quantities()
        except (TallyUnavailableError, TallyResponseError) as e:
            logger.error("request_id: '%s' Stock check failed", self.request_id, exc_info=safe_exc_info(e))
            raise

        wanted = item_name.strip().casefold()
        item = next((candidate for candidate in items if candidate.name.casefold() == wanted), None)
        if item is None:
            logger.info("request_id: '%s' Stock check: the product is not in Tally", self.request_id)
            raise UnknownProduct("No stock item with this name")

        pending_quantity = sum(
            quantity for name, quantity in pending.items() if name.casefold() == item.name.casefold()
        )
        # Whole packets, rounded down: half a packet that is left cannot be sold as a packet.
        available = max(0, math.floor(item.quantity - pending_quantity))
        enough = packets <= available
        result = StockCheckResult(
            item_name=item.name,
            unit=item.unit,
            requested=packets,
            available=available,
            enough=enough,
            shortfall=0 if enough else packets - available,
        )
        logger.info(
            "request_id: '%s' Stock checked (enough: %s, anything pending: %s)",
            self.request_id,
            result.enough,
            pending_quantity > 0,
        )
        return result
