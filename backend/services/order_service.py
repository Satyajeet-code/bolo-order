"""
Order Service

Builds the order of a voice call. start() checks that the shop is a real customer in Tally, looks for a possible
duplicate, and saves the draft; set_line() puts a product on it at Tally's selling price; remove_line() takes one
off; read_back() builds the sentence that reads it to the salesman. Everything about shops, products and prices is read
live from Tally (nothing is copied into our database).

The rules:
- One draft per voice call. Starting again in the same call returns the same draft; naming another shop moves the
  draft to that shop (a salesman who corrects himself keeps one order), but only while it has no items: they were
  priced and checked for the first shop.
- A line SETS the packets of a product (it never adds to them). The price is the product's Standard Selling Price in
  Tally on today's date, and a product without one cannot be added: a price is never guessed. Line and order totals
  are computed here, to the paisa. An order has at most MAX_LINES different products.
- The draft is locked (SELECT ... FOR UPDATE) while its items change, so two changes at once cannot mix.
- A possible duplicate is a warning, never a refusal: the salesman decides. It is raised when the shop already has an
  order dated today in Tally, or another voice call started an order for it in the last DUPLICATE_WINDOW_MINUTES.
- Tally is read first and the database connection is borrowed only afterwards: a connection is never held while
  Tally is called.

Shop names are order contents: never logged. The logs carry ids and counts.
"""

from datetime import date
from uuid import UUID

import asyncpg

from database import Database, db
from integrations.tally import TallyIntegration
from repository.order_line_repository import OrderLineRepository
from repository.order_repository import OrderRepository
from schemas.order import ReadBackLine, ReadBackResult, RemoveLineResult, SetLineResult, StartOrderResult
from services.catalog_service import CatalogService
from utils.errors import (
    EmptyOrder,
    LineNotOnOrder,
    NoOrderStarted,
    NoPrice,
    OrderHasItems,
    OrderNotSaved,
    TallyResponseError,
    TallyUnavailableError,
    TooManyLines,
    UnknownProduct,
    UnknownShop,
)
from utils.helpers import safe_exc_info
from utils.ids import uuid7
from utils.logger import AppLogger
from utils.readback import build_readback

logger = AppLogger.get_logger(__file__)


class OrderService:
    """
    Service for the orders of voice calls (tool -> OrderService -> OrderRepository and TallyIntegration).

    Attributes:
        request_id: Unique identifier for tracking the call across log lines
        tally: The Tally integration used for the reads
        database: Where the connection is borrowed from (tests pass their own)
    """

    DUPLICATE_WINDOW_MINUTES = 30
    MAX_LINES = 50  # the most different products on one order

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

    async def start(
        self, distributor_id: UUID, salesman_id: UUID, session_id: UUID, shop_name: str
    ) -> StartOrderResult:
        """
        Starts (or finds) the draft order of this voice call for this shop.

        Args:
            distributor_id: The salesman's distribution (from the login, never from the model)
            salesman_id: The salesman (from the login)
            session_id: The voice call
            shop_name: The shop's name as Tally has it (the case does not matter)

        Raises:
            UnknownShop: Tally has no customer with this name
            TallyUnavailableError: Tally did not answer (or its breaker is open)
            TallyResponseError: Tally's answer could not be read
            OrderHasItems: the call's draft has items for another shop, so it cannot be moved to this one
            OrderNotSaved: the draft could not be saved (the database did not answer)
        """
        try:
            ledgers = await self.tally.get_ledger_balances()
            orders = await self.tally.list_orders()
        except (TallyUnavailableError, TallyResponseError) as e:
            logger.error("request_id: '%s' Start order failed at Tally", self.request_id, exc_info=safe_exc_info(e))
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
            logger.info("request_id: '%s' Start order: the shop is not in Tally", self.request_id)
            raise UnknownShop("No customer with this name")

        today = date.today()
        in_tally_today = sum(
            1
            for order in orders
            if not order.is_cancelled
            and order.order_date == today
            and order.party_name.casefold() == shop.name.casefold()
        )

        try:
            async with self.database.acquire() as conn, conn.transaction():
                repository = OrderRepository(self.request_id, conn)
                draft = await repository.start_draft(distributor_id, salesman_id, session_id, shop.name, uuid7())
                other_open = await repository.count_other_alive_orders(
                    distributor_id, shop.name, session_id, self.DUPLICATE_WINDOW_MINUTES
                )
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' The draft order was not saved", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The draft could not be saved") from None

        if draft is None:
            logger.info("request_id: '%s' Start order: the draft has items, so it stays with its shop", self.request_id)
            raise OrderHasItems("The draft has items for another shop")

        result = StartOrderResult(
            order_id=draft["id"],
            shop_name=draft["shop_name"],
            already_started=not draft["created"],
            possible_duplicate=in_tally_today > 0 or other_open > 0,
            orders_today_in_tally=in_tally_today,
            other_open_orders=other_open,
        )
        logger.info(
            "request_id: '%s' Order started (order_id: %s, already started: %s, possible duplicate: %s)",
            self.request_id,
            result.order_id,
            result.already_started,
            result.possible_duplicate,
        )
        return result

    async def set_line(
        self, distributor_id: UUID, salesman_id: UUID, session_id: UUID, item_name: str, packets: int
    ) -> SetLineResult:
        """
        Sets how many packets of a product the call's draft has: adds the line, or changes it when the product is
        already there. The price is Tally's Standard Selling Price on today's date; the line total and the order total
        are computed here, to the paisa.

        Args:
            distributor_id: The salesman's distribution (from the login, never from the model)
            salesman_id: The salesman (from the login)
            session_id: The voice call
            item_name: The product's name as Tally has it (the case does not matter)
            packets: How many packets the order should have of it in all; at least 1

        Raises:
            NoOrderStarted: the call has no draft (start_order was not called)
            UnknownProduct: Tally has no stock item with this name
            NoPrice: the product has no selling price in Tally on today's date
            TooManyLines: the draft already has MAX_LINES other products
            TallyUnavailableError: Tally did not answer (or its breaker is open)
            TallyResponseError: Tally's answer could not be read
            OrderNotSaved: the line could not be saved (the database did not answer)
        """
        try:
            items = await self.tally.get_stock_items()
        except (TallyUnavailableError, TallyResponseError) as e:
            logger.error("request_id: '%s' Set line failed at Tally", self.request_id, exc_info=safe_exc_info(e))
            raise

        wanted = item_name.strip().casefold()
        item = next((candidate for candidate in items if candidate.name.casefold() == wanted), None)
        if item is None:
            logger.info("request_id: '%s' Set line: the product is not in Tally", self.request_id)
            raise UnknownProduct("No stock item with this name")
        rate = item.selling_rate_on(date.today())
        if rate is None:
            logger.info("request_id: '%s' Set line: the product has no selling price today", self.request_id)
            raise NoPrice("No selling price in Tally")
        line_total = round(packets * rate, 2)

        try:
            async with self.database.acquire() as conn, conn.transaction():
                orders = OrderRepository(self.request_id, conn)
                lines = OrderLineRepository(self.request_id, conn)
                order_id = await orders.lock_open_draft(distributor_id, salesman_id, session_id)
                if order_id is None:
                    raise NoOrderStarted("This call has no draft order")
                is_new = not await lines.has_line(order_id, item.name)
                if is_new and await lines.count_lines(order_id) >= self.MAX_LINES:
                    raise TooManyLines("The order has the most products it may have")
                line = await lines.set_line(order_id, item.name, item.unit, packets, rate, line_total)
                totals = await lines.line_totals(order_id)
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' The line was not saved", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The line could not be saved") from None

        result = SetLineResult(
            item_name=item.name,
            unit=item.unit,
            packets=line["packets"],
            previous_packets=line["previous_packets"],
            unit_price=line["unit_price"],
            line_total=line["line_total"],
            order_total=round(sum(totals), 2),
            line_count=len(totals),
        )
        logger.info(
            "request_id: '%s' Line set (order_id: %s, new line: %s, lines: %d)",
            self.request_id,
            order_id,
            is_new,
            result.line_count,
        )
        return result

    async def read_back(self, distributor_id: UUID, salesman_id: UUID, session_id: UUID) -> ReadBackResult:
        """
        The sentence that reads the call's draft back to the salesman, built from what is saved (utils/readback.py).
        Tally is not called: the prices were fixed when each line was set.

        Args:
            distributor_id: The salesman's distribution (from the login, never from the model)
            salesman_id: The salesman (from the login)
            session_id: The voice call

        Raises:
            NoOrderStarted: the call has no draft (start_order was not called)
            EmptyOrder: the draft has no items
            OrderNotSaved: the draft could not be read (the database did not answer)
        """
        try:
            async with self.database.acquire() as conn, conn.transaction():
                draft = await OrderRepository(self.request_id, conn).read_open_draft(
                    distributor_id, salesman_id, session_id
                )
                if draft is None:
                    raise NoOrderStarted("This call has no draft order")
                rows = await OrderLineRepository(self.request_id, conn).list_lines(draft["id"])
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' The draft was not read", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The draft could not be read") from None

        if not rows:
            logger.info("request_id: '%s' Read back: the draft has no items", self.request_id)
            raise EmptyOrder("The draft has no items")
        order_total = round(sum(row["line_total"] for row in rows), 2)
        lines = [ReadBackLine(item_name=row["item_name"], unit=row["unit"], packets=row["packets"]) for row in rows]
        result = ReadBackResult(
            readback_text=build_readback(draft["shop_name"], lines, order_total),
            order_total=order_total,
            line_count=len(lines),
        )
        logger.info(
            "request_id: '%s' Order read back (order_id: %s, lines: %d)",
            self.request_id,
            draft["id"],
            result.line_count,
        )
        return result

    async def remove_line(
        self, distributor_id: UUID, salesman_id: UUID, session_id: UUID, item_name: str
    ) -> RemoveLineResult:
        """
        Takes a product off the call's draft. The name is matched against the draft's own items, so Tally is not
        called: removing works while Tally is down.

        Args:
            distributor_id: The salesman's distribution (from the login, never from the model)
            salesman_id: The salesman (from the login)
            session_id: The voice call
            item_name: The product's name as the draft has it (the case does not matter)

        Raises:
            NoOrderStarted: the call has no draft (start_order was not called)
            LineNotOnOrder: the product is not on the draft
            OrderNotSaved: the change could not be saved (the database did not answer)
        """
        try:
            async with self.database.acquire() as conn, conn.transaction():
                orders = OrderRepository(self.request_id, conn)
                lines = OrderLineRepository(self.request_id, conn)
                order_id = await orders.lock_open_draft(distributor_id, salesman_id, session_id)
                if order_id is None:
                    raise NoOrderStarted("This call has no draft order")
                removed = await lines.remove_line(order_id, item_name.strip())
                if removed is None:
                    raise LineNotOnOrder("That product is not on the order")
                totals = await lines.line_totals(order_id)
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' The line was not removed", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The line could not be removed") from None

        result = RemoveLineResult(
            item_name=removed["item_name"],
            unit=removed["unit"],
            removed_packets=removed["packets"],
            order_total=round(sum(totals), 2),
            line_count=len(totals),
        )
        logger.info(
            "request_id: '%s' Line removed (order_id: %s, lines left: %d)", self.request_id, order_id, result.line_count
        )
        return result
