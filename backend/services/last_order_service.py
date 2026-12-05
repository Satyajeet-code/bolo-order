"""
Last Order Service

"Pichla wala": the salesman wants what this shop took last time. The last order is read live from Tally (the source of
truth: it also holds orders that were not made through this app), so nothing is copied into our database.

The rules:
- The last order is the shop's live Sales Order with the latest date (a cancelled order is blank in Tally and never
  counts). When two have the same date, the one Tally lists later wins.
- A product that appears twice in the order is one line with the packets added up (the new order SETS packets per
  product).
- Only whole packets can be copied (an order holds whole packets). A line with another quantity is counted in
  skipped_lines and left out, never rounded.
- The old prices and the old order number are not given: the new order is priced at today's selling price when each
  line is set, and only post_order gives an order number.

Shop and product names are order contents: never logged. The logs carry counts.
"""

from integrations.tally import TallyIntegration
from schemas.order import LastOrderLine, LastOrderResult
from services.catalog_service import CatalogService
from utils.errors import NoPreviousOrder, TallyResponseError, TallyUnavailableError, UnknownShop
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class LastOrderService:
    """
    Service for the last order of a shop (tool -> LastOrderService -> TallyIntegration).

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

    async def get(self, shop_name: str) -> LastOrderResult:
        """
        The shop's last live order, ready to be copied into a new one.

        Args:
            shop_name: The shop's name as Tally has it (the case does not matter)

        Raises:
            UnknownShop: Tally has no customer with this name
            NoPreviousOrder: the shop has no live order with items in Tally
            TallyUnavailableError: Tally did not answer (or its breaker is open)
            TallyResponseError: Tally's answer could not be read
        """
        try:
            ledgers = await self.tally.get_ledger_balances()
            orders = await self.tally.list_orders()
        except (TallyUnavailableError, TallyResponseError) as e:
            logger.error("request_id: '%s' Last order failed at Tally", self.request_id, exc_info=safe_exc_info(e))
            raise

        wanted = shop_name.strip().casefold()
        shop = next(
            (
                ledger
                for ledger in ledgers
                if ledger.group == CatalogService.CUSTOMER_GROUP and ledger.name.casefold() == wanted
            ),
            None,
        )
        if shop is None:
            logger.info("request_id: '%s' Last order: the shop is not in Tally", self.request_id)
            raise UnknownShop("No customer with this name")

        # (date, position in Tally's list, order): the latest date wins, and on the same date the later one
        candidates = [
            (order.order_date, position, order)
            for position, order in enumerate(orders)
            if not order.is_cancelled
            and order.order_date is not None
            and order.lines
            and order.party_name.casefold() == shop.name.casefold()
        ]
        if not candidates:
            logger.info("request_id: '%s' Last order: the shop has no earlier order", self.request_id)
            raise NoPreviousOrder("The shop has no earlier order")
        order_date, _, last = max(candidates, key=lambda candidate: (candidate[0], candidate[1]))

        packets: dict[str, int] = {}
        names: dict[str, LastOrderLine] = {}
        skipped = 0
        for line in last.lines:
            if line.quantity <= 0 or line.quantity != int(line.quantity):
                skipped += 1
                continue
            key = line.item_name.strip().casefold()
            packets[key] = packets.get(key, 0) + int(line.quantity)
            names.setdefault(key, LastOrderLine(item_name=line.item_name, packets=0, unit=line.unit))
        lines = [names[key].model_copy(update={"packets": count}) for key, count in packets.items()]

        result = LastOrderResult(order_date=order_date, lines=lines, skipped_lines=skipped)
        logger.info("request_id: '%s' Last order read (lines: %d, skipped: %d)", self.request_id, len(lines), skipped)
        return result
