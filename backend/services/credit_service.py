"""
Credit Service

How much credit does a shop have left? The rule (docs/PLAN.md section 3):

    used      = the shop's balance in Tally + the value of its live Sales Orders
    room_left = credit limit - used

Tally does not add a Sales Order to the ledger balance, so our code does. Cancelled orders do not count. The limit is
the ledger's credit limit in Tally; a shop with no limit is never blocked. Everything is read live from Tally.

When the call has a draft order for the same shop, its total is read from our database and the answer also says whether
the order fits (order_fits): code decides that, the model only reports it. Without a draft for this shop, or with no
items on it, the order fields are None and nothing is said about an order.

This is advice for the conversation, and also the check the posting of an order repeats with the order's value
(CreditCheckResult.fits). Shop names and amounts are order contents: never logged.
"""

from uuid import UUID

import asyncpg

from database import Database, db
from integrations.tally import TallyIntegration
from repository.order_line_repository import OrderLineRepository
from repository.order_repository import OrderRepository
from schemas.credit import CreditCheckResult
from utils.errors import TallyResponseError, TallyUnavailableError, UnknownShop
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

# The Tally group of customers (the same as in CatalogService). Cash, banks and sales accounts are not shops.
CUSTOMER_GROUP = "Sundry Debtors"


class CreditService:
    """
    Service for credit checks (tool -> CreditService -> TallyIntegration).

    Attributes:
        request_id: Unique identifier for tracking the call across log lines
        tally: The Tally integration used for the reads
        database: Where the draft order is read from (tests pass their own)
    """

    def __init__(self, request_id: str, tally: TallyIntegration | None = None, database: Database | None = None):
        """
        Args:
            request_id: Unique request identifier
            tally: A Tally integration (tests pass one with a fake transport)
            database: The database (tests pass one connected to a test database)
        """
        self.request_id = request_id
        self.tally = tally or TallyIntegration(request_id=request_id)
        self.database = database or db

    async def check(
        self,
        shop_name: str,
        distributor_id: UUID | None = None,
        salesman_id: UUID | None = None,
        session_id: UUID | None = None,
    ) -> CreditCheckResult:
        """
        The shop's credit position right now, and whether the call's draft order fits in it.

        Args:
            shop_name: The shop's name as Tally has it (the case does not matter)
            distributor_id: The salesman's distribution (from the login). With salesman_id and session_id it names the
                call whose draft order is looked at; leave all three out to ask about the shop alone
            salesman_id: The salesman (from the login)
            session_id: The voice call

        Raises:
            UnknownShop: Tally has no customer with this name
            TallyUnavailableError: Tally did not answer (or its breaker is open)
            TallyResponseError: Tally's answer could not be read
        """
        try:
            ledgers = await self.tally.get_ledger_balances()
            pending = await self.tally.pending_amounts()
        except (TallyUnavailableError, TallyResponseError) as e:
            logger.error("request_id: '%s' Credit check failed", self.request_id, exc_info=safe_exc_info(e))
            raise

        wanted = shop_name.strip().casefold()
        shop = next(
            (ledger for ledger in ledgers if ledger.group == CUSTOMER_GROUP and ledger.name.casefold() == wanted),
            None,
        )
        if shop is None:
            logger.info("request_id: '%s' Credit check: the shop is not in Tally", self.request_id)
            raise UnknownShop("No customer with this name")

        pending_value = sum(value for name, value in pending.items() if name.casefold() == shop.name.casefold())
        used = round(shop.balance_due + pending_value, 2)
        limit = shop.credit_limit
        result = CreditCheckResult(
            shop_name=shop.name,
            credit_limit=limit,
            balance_due=shop.balance_due,
            pending_orders_value=round(pending_value, 2),
            used=used,
            room_left=None if limit is None else max(0.0, round(limit - used, 2)),
            over_limit=limit is not None and used > limit,
        )

        order_total = None
        if distributor_id is not None and salesman_id is not None and session_id is not None:
            order_total = await self._draft_total(shop.name, distributor_id, salesman_id, session_id)
        if order_total is not None:
            result = result.model_copy(
                update={
                    "order_total": order_total,
                    "order_fits": result.fits(order_total),
                    "room_after_order": None if limit is None else max(0.0, round(limit - used - order_total, 2)),
                }
            )
        logger.info(
            "request_id: '%s' Credit checked (has limit: %s, over limit: %s, anything pending: %s, order fits: %s)",
            self.request_id,
            limit is not None,
            result.over_limit,
            pending_value > 0,
            result.order_fits,
        )
        return result

    async def _draft_total(
        self, shop_name: str, distributor_id: UUID, salesman_id: UUID, session_id: UUID
    ) -> float | None:
        """
        The total of the call's draft order, or None when the call has no draft for this shop, the draft has no items,
        or the database did not answer (the shop's credit is still worth saying, so this is logged and not raised: the
        order fields then say nothing about an order, never a guess).
        """
        try:
            async with self.database.acquire() as conn, conn.transaction():
                draft = await OrderRepository(self.request_id, conn).read_open_draft(
                    distributor_id, salesman_id, session_id
                )
                if draft is None or draft["shop_name"].casefold() != shop_name.casefold():
                    return None
                totals = await OrderLineRepository(self.request_id, conn).line_totals(draft["id"])
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error(
                "request_id: '%s' The draft order total could not be read", self.request_id, exc_info=safe_exc_info(e)
            )
            return None
        return round(sum(totals), 2) if totals else None
