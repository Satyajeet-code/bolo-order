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
- post() sends the draft to Tally as a Sales Order, once. The order must have been read back exactly as it is now
  (the read-back saves the sentence's signature), must fit the shop's credit unless the owner approved it, and every
  product must still be in stock. The order gets its number (BO-1001, ...) when it first goes to 'posting'; that
  number is kept for every retry, and before every create Tally is asked for it (TallyIntegration.create_order), so
  a retry after a timeout, or two calls at once, still leave one order in Tally. Only after Tally confirms is the
  order 'posted'. An order that stays 'posting' (Tally did not answer) is finished by calling post() again.

Shop names are order contents: never logged. The logs carry ids and counts.
"""

import math
from datetime import date
from typing import Any
from uuid import UUID

import asyncpg

import config
from database import Database, db
from integrations.tally import TallyIntegration
from repository.distributor_repository import DistributorRepository
from repository.order_line_repository import OrderLineRepository
from repository.order_repository import OrderRepository
from repository.outbox_repository import OutboxRepository
from schemas.order import (
    PostOrderResult,
    ReadBackLine,
    ReadBackResult,
    RemoveLineResult,
    SetLineResult,
    StartOrderResult,
)
from schemas.tally import TallyOrder, TallyOrderDraft, TallyOrderLine
from services.catalog_service import CatalogService
from services.credit_service import CreditService
from services.outbox_enqueuer import outbox_enqueuer
from utils.confirmation import build_confirmation_payload
from utils.errors import (
    ApprovalPending,
    EmptyOrder,
    LineNotOnOrder,
    NeedsApproval,
    NoOrderStarted,
    NoPrice,
    NotEnoughStock,
    NotReadBack,
    OrderHasItems,
    OrderNotSaved,
    TallyRejected,
    TallyResponseError,
    TallyUnavailableError,
    TooManyLines,
    UnknownProduct,
    UnknownShop,
)
from utils.helpers import safe_exc_info
from utils.ids import uuid7
from utils.logger import AppLogger
from utils.readback import build_readback, readback_signature

logger = AppLogger.get_logger(__file__)


def voucher_date() -> date:
    """
    The date an order carries in Tally: today, or TALLY_VOUCHER_DATE when it is set (TallyPrime EDU refuses every day
    except the 1st, 2nd and last of a month). The price in force and the "already an order today" check use it too, so
    all three agree with the date that is posted.
    """
    fixed = config.TALLY_VOUCHER_DATE
    if fixed:
        try:
            return date.fromisoformat(fixed)
        except ValueError:
            logger.error("TALLY_VOUCHER_DATE is not a date written as YYYY-MM-DD: today is used")
    return date.today()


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
            ApprovalPending: the call's order is held for the owner's decision, so no other order is started now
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

        today = voucher_date()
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
                if await repository.has_order_pending_approval(distributor_id, salesman_id, session_id):
                    raise ApprovalPending("The call's order is held for the owner's decision")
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
        rate = item.selling_rate_on(voucher_date())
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
                orders = OrderRepository(self.request_id, conn)
                draft = await orders.read_open_draft(distributor_id, salesman_id, session_id, for_update=True)
                if draft is None:
                    raise NoOrderStarted("This call has no draft order")
                rows = await OrderLineRepository(self.request_id, conn).list_lines(draft["id"])
                if not rows:
                    logger.info("request_id: '%s' Read back: the draft has no items", self.request_id)
                    raise EmptyOrder("The draft has no items")
                result = self._read_back_of(draft["shop_name"], rows)
                # The sentence is saved with the draft: post_order sends only an order whose sentence is this one.
                await orders.set_readback_signature(draft["id"], readback_signature(result.readback_text))
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' The draft was not read", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The draft could not be read") from None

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

    # ---------------------------------------------------------------- posting

    MAX_NUMBER_TRIES = 3  # numbers tried when Tally says it already holds the one we sent for another order

    async def post(self, distributor_id: UUID, salesman_id: UUID, session_id: UUID) -> PostOrderResult:
        """
        Sends the call's order to Tally as a Sales Order and returns its number. Safe to call again: an order already
        posted answers with its number and sends nothing; one that was left 'posting' is finished.

        Args:
            distributor_id: The salesman's distribution (from the login, never from the model)
            salesman_id: The salesman (from the login)
            session_id: The voice call

        Raises:
            NoOrderStarted: the call has no order to post
            EmptyOrder: the order has no items
            NotReadBack: the order as it is now was not read back to the salesman
            NeedsApproval: the order does not fit the shop's credit limit and the owner has not approved it
            NotEnoughStock: a product has fewer packets available than the order has
            TallyRejected: Tally refused the order and said why (the order is then closed as 'failed')
            UnknownShop / UnknownProduct: the shop or a product is no longer in Tally
            TallyUnavailableError: Tally did not answer; the order stays 'posting', call again
            TallyResponseError: Tally's answer could not be read, or it did not create the order and gave no reason
            OrderNotSaved: the database did not answer; if the order is already in Tally, call again to finish it
            ApprovalPending: the order is held for the owner's decision
        """

        async def locate(conn):
            return await self._lock_order_to_post(conn, distributor_id, salesman_id, session_id, self.request_id)

        return await self._post(locate, distributor_id, approved_only=False)

    async def post_approved(self, distributor_id: UUID, order_id: UUID) -> PostOrderResult:
        """
        Posts an order the owner approved, found by its id (the owner's click does not come from the call, which may
        be over). Same rules and same safety as post(); an order that is not approved is refused.

        Raises:
            NoOrderStarted: there is no approved order with this id in this distribution
            (and everything post() raises, except NeedsApproval: the owner's approval is the answer to it)
        """

        async def locate(conn):
            row = await OrderRepository(self.request_id, conn).lock_order_by_id(distributor_id, order_id)
            if row is None:
                raise NoOrderStarted("There is no such order")
            return dict(row), await OrderLineRepository(self.request_id, conn).list_lines(row["id"])

        return await self._post(locate, distributor_id, approved_only=True)

    async def _post(self, locate, distributor_id: UUID, approved_only: bool) -> PostOrderResult:
        """The posting of the order that `locate` finds (a coroutine that locks it inside a transaction)."""
        order, rows = await self._load_order_to_post(locate)
        total = round(sum(row["line_total"] for row in rows), 2)
        if order["status"] == "pending_approval":
            raise ApprovalPending("The order is held for the owner's decision")
        if approved_only and order["status"] not in ("approved", "posting", "posted"):
            raise NoOrderStarted("The order is not approved")
        if order["status"] == "posted":
            return self._posted(order, rows, already_posted=True)
        if not rows:
            logger.info("request_id: '%s' Post: the order has no items", self.request_id)
            raise EmptyOrder("The order has no items")

        if order["status"] != "posting":  # a posting order was checked before it was numbered: only finish it
            self.require_read_back(order, rows)
            await self._require_allowed(order, rows, total)
            order, rows = await self._begin_posting(locate, distributor_id)
            if order["status"] == "posted":  # another request got there while this one was checking
                return self._posted(order, rows, already_posted=True)

        number, master_id = await self._send_to_tally(order, rows, distributor_id)
        await self._finish_posting(order, rows, total, number, master_id, distributor_id)
        logger.info(
            "request_id: '%s' Order posted (order_id: %s, number: %s, lines: %d)",
            self.request_id,
            order["id"],
            number,
            len(rows),
        )
        return PostOrderResult(order_number=number, order_total=total, line_count=len(rows), already_posted=False)

    @staticmethod
    def _read_back_of(shop_name: str, rows: list[Any]) -> ReadBackResult:
        """The read-back of an order from its saved lines (what get_readback says, and what post_order checks)."""
        order_total = round(sum(row["line_total"] for row in rows), 2)
        lines = [ReadBackLine(item_name=row["item_name"], unit=row["unit"], packets=row["packets"]) for row in rows]
        return ReadBackResult(
            readback_text=build_readback(shop_name, lines, order_total), order_total=order_total, line_count=len(lines)
        )

    @staticmethod
    def _posted(order: dict[str, Any], rows: list[Any], already_posted: bool) -> PostOrderResult:
        return PostOrderResult(
            order_number=order["number"],
            order_total=round(sum(row["line_total"] for row in rows), 2),
            line_count=len(rows),
            already_posted=already_posted,
        )

    @staticmethod
    async def _lock_order_to_post(conn, distributor_id: UUID, salesman_id: UUID, session_id: UUID, request_id: str):
        """The call's latest order (locked) and its lines. Raises NoOrderStarted when the call has none."""
        row = await OrderRepository(request_id, conn).lock_order_to_post(distributor_id, salesman_id, session_id)
        if row is None:
            raise NoOrderStarted("This call has no order")
        rows = await OrderLineRepository(request_id, conn).list_lines(row["id"])
        return dict(row), rows

    async def _load_order_to_post(self, locate):
        try:
            async with self.database.acquire() as conn, conn.transaction():
                return await locate(conn)
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' The order was not read", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The order could not be read") from None

    def require_read_back(self, order: dict[str, Any], rows: list[Any]) -> None:
        """The order as it is now must be the one whose sentence was last read back to the salesman."""
        sentence = self._read_back_of(order["shop_name"], rows).readback_text
        if order["readback_signature"] != readback_signature(sentence):
            logger.info("request_id: '%s' Post refused: the order was not read back as it is", self.request_id)
            raise NotReadBack("The order was not read back as it is now")

    async def _require_allowed(self, order: dict[str, Any], rows: list[Any], total: float) -> None:
        """
        Stock and credit are checked again now, at the moment of posting (what was true when each line was set may
        not be any more). An order the owner approved skips the credit rule: that is what the approval is for.
        """
        try:
            items = await self.tally.get_stock_items()
            pending = await self.tally.pending_quantities()
        except (TallyUnavailableError, TallyResponseError) as e:
            logger.error("request_id: '%s' Post failed at Tally", self.request_id, exc_info=safe_exc_info(e))
            raise
        for row in rows:
            wanted = row["item_name"].casefold()
            item = next((candidate for candidate in items if candidate.name.casefold() == wanted), None)
            if item is None:
                logger.info("request_id: '%s' Post: a product is not in Tally any more", self.request_id)
                raise UnknownProduct("No stock item with this name")
            pending_quantity = sum(quantity for name, quantity in pending.items() if name.casefold() == wanted)
            if row["packets"] > max(0, math.floor(item.quantity - pending_quantity)):
                logger.info("request_id: '%s' Post refused: not enough stock for a product", self.request_id)
                raise NotEnoughStock("A product has fewer packets available than the order has")

        if order["status"] == "draft":
            credit = await CreditService(self.request_id, tally=self.tally, database=self.database).check(
                order["shop_name"]
            )
            if not credit.fits(total):
                logger.info("request_id: '%s' Post refused: the order is over the credit limit", self.request_id)
                raise NeedsApproval("The order does not fit the credit limit")

    async def _begin_posting(self, locate, distributor_id: UUID):
        """
        Locks the order again, checks it has not changed since it was read back, gives it its number and moves it to
        'posting'. Returns the order and its lines. If another request already moved it on, that order is returned
        as it is.
        """
        try:
            async with self.database.acquire() as conn, conn.transaction():
                order, rows = await locate(conn)
                if order["status"] in ("posting", "posted"):
                    return order, rows
                if order["status"] == "pending_approval":
                    raise ApprovalPending("The order is held for the owner's decision")
                if not rows:
                    raise EmptyOrder("The order has no items")
                self.require_read_back(order, rows)  # a change between the check and the lock is refused here
                number = await DistributorRepository(self.request_id, conn).next_order_number(distributor_id)
                number = await OrderRepository(self.request_id, conn).start_posting(order["id"], number)
                if number is None:
                    raise OrderNotSaved("The order could not be moved to posting")
                return {**order, "status": "posting", "number": number}, rows
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' The order was not numbered", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The order could not be numbered") from None

    async def _send_to_tally(
        self, order: dict[str, Any], rows: list[Any], distributor_id: UUID
    ) -> tuple[str, str | None]:
        """
        Creates the order in Tally and returns its number and Tally's master id. create_order looks the number up
        first, so an order that is already there is never sent twice. A number Tally holds for another order is
        replaced by the next one (a few tries); a refusal with a reason closes the order.
        """
        number = order["number"]
        for _ in range(self.MAX_NUMBER_TRIES):
            draft = TallyOrderDraft(
                voucher_number=number,
                order_date=voucher_date(),
                party_name=order["shop_name"],
                lines=[
                    TallyOrderLine(
                        item_name=row["item_name"], quantity=row["packets"], unit=row["unit"], rate=row["unit_price"]
                    )
                    for row in rows
                ],
            )
            try:
                result = await self.tally.create_order(draft)
                held = await self.tally.find_order(number) if result.outcome == "already_exists" else None
            except (TallyUnavailableError, TallyResponseError) as e:
                logger.error("request_id: '%s' Post failed at Tally", self.request_id, exc_info=safe_exc_info(e))
                raise

            if result.outcome == "created":
                return number, result.master_id
            if result.outcome == "already_exists" and held is not None and self._is_this_order(held, order, rows):
                return number, held.master_id  # an earlier try of this same order got there first
            if result.outcome == "rejected":
                await self._close_as_failed(order["id"])
                raise TallyRejected("Tally refused the order")
            if result.outcome == "failed":
                logger.error("request_id: '%s' Tally did not create the order and gave no reason", self.request_id)
                raise TallyResponseError("Tally did not create the order")
            # number_used, or already_exists for another order: Tally holds this number, so take the next one
            logger.warning(
                "request_id: '%s' Tally already holds the number %s: taking the next", self.request_id, number
            )
            number = await self._take_new_number(order["id"], distributor_id)
        raise TallyResponseError("Tally holds every number tried")

    @staticmethod
    def _is_this_order(held: TallyOrder, order: dict[str, Any], rows: list[Any]) -> bool:
        """Whether the order Tally holds under our number is ours: the same shop and the same products and packets."""
        ours = sorted((row["item_name"].strip().casefold(), float(row["packets"])) for row in rows)
        theirs = sorted((line.item_name.strip().casefold(), line.quantity) for line in held.lines)
        same_shop = held.party_name.strip().casefold() == order["shop_name"].strip().casefold()
        return not held.is_cancelled and same_shop and ours == theirs

    async def _take_new_number(self, order_id: UUID, distributor_id: UUID) -> str:
        try:
            async with self.database.acquire() as conn, conn.transaction():
                number = await DistributorRepository(self.request_id, conn).next_order_number(distributor_id)
                await OrderRepository(self.request_id, conn).replace_number(order_id, number)
                return number
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' A new number was not saved", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The new number could not be saved") from None

    async def _close_as_failed(self, order_id: UUID) -> None:
        try:
            async with self.database.acquire() as conn, conn.transaction():
                await OrderRepository(self.request_id, conn).mark_failed(order_id)
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' The order was not closed", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The order could not be closed") from None

    async def _finish_posting(
        self,
        order: dict[str, Any],
        rows: list[Any],
        total: float,
        number: str,
        master_id: str | None,
        distributor_id: UUID,
    ) -> None:
        """
        Tally has the order: write it down, and in the same transaction the WhatsApp confirmation job (the outbox), so
        a posted order always has its job and the job never exists for an order that was not saved. If this fails the
        order stays 'posting' and post() finishes it later.
        """
        order_id = order["id"]
        payload = build_confirmation_payload(order["shop_name"], number, rows, total)
        try:
            async with self.database.acquire() as conn, conn.transaction():
                job: UUID | None = None
                posted_now = await OrderRepository(self.request_id, conn).mark_posted(order_id, master_id)
                if posted_now and payload is not None:
                    job = await OutboxRepository(self.request_id, conn).create(
                        distributor_id, order_id, "whatsapp", "confirm", payload
                    )
            if job is not None:
                await outbox_enqueuer.enqueue(job)  # after the commit: the queue (or the worker) starts it at once
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error(
                "request_id: '%s' The order is in Tally (number: %s) but was not marked posted",
                self.request_id,
                number,
                exc_info=safe_exc_info(e),
            )
            raise OrderNotSaved("The order is in Tally but could not be marked posted") from None
