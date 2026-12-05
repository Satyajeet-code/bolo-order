"""
Cancel Order Service

Cancels an order that was posted to Tally (cancel_order), in two steps:
- ask(): finds the salesman's order (the one he names, or his most recent posted one) and builds the question that
  names it (number, shop, total). The question's signature is saved with the order, tied to this voice call. Nothing
  is cancelled.
- cancel(): cancels the order in Tally only when the question of this call, for this order, was asked: the order that
  goes is the one he heard named. Then the order is 'reversed' and one reversal record is written.

The rules:
- A salesman can cancel only his own orders. Another salesman's order, or one that does not exist, is the same answer.
- Tally is asked to cancel and the cancel is confirmed by reading the order back (TallyIntegration.cancel_order). The
  order becomes 'reversed' only after Tally confirms; until then it stays 'posted', so a cancel that failed can be
  tried again. Nothing is deleted: Tally blanks a cancelled order, so our database keeps the whole order and its lines.
- Safe to repeat: an order already reversed answers "already cancelled" and sends nothing; two cancels at once both
  end with one reversal record (the order's row is locked while it is finished).
- The database connection is never held while Tally is called.
- Not checked: whether the order was already invoiced. This app does not read invoices, so a Sales Order that was
  turned into an invoice in Tally is not detected here.

Shop names and the reason are order contents: never logged. The logs carry ids, order numbers and counts.
"""

from uuid import UUID

import asyncpg

from database import Database, db
from integrations.tally import TallyIntegration
from repository.order_line_repository import OrderLineRepository
from repository.order_repository import OrderRepository
from repository.order_reversal_repository import OrderReversalRepository
from schemas.order import CancelOrderResult, CancelQuestionResult
from utils.errors import (
    CancelNotConfirmed,
    OrderAlreadyCancelled,
    OrderNotSaved,
    OrderToCancelNotFound,
    TallyCancelFailed,
    TallyResponseError,
    TallyUnavailableError,
)
from utils.helpers import safe_exc_info
from utils.logger import AppLogger
from utils.readback import build_cancel_question, cancel_signature

logger = AppLogger.get_logger(__file__)


class CancelOrderService:
    """
    Service for cancelling an order (tool -> CancelOrderService -> OrderRepository and TallyIntegration).

    Attributes:
        request_id: Unique identifier for tracking the call across log lines
        tally: The Tally integration used for the cancel
        database: Where the connection is borrowed from (tests pass their own)
    """

    MAX_REASON_LENGTH = 200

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

    async def ask(
        self, distributor_id: UUID, salesman_id: UUID, session_id: UUID, order_number: str | None
    ) -> CancelQuestionResult:
        """
        Builds the question for the order and remembers that this call asked it. Nothing is cancelled.

        Args:
            distributor_id: The salesman's distribution (from the login, never from the model)
            salesman_id: The salesman (from the login)
            session_id: The voice call
            order_number: The order's number (BO-1001), or None for his most recent posted order

        Raises:
            OrderToCancelNotFound: he has no posted order (with this number)
            OrderAlreadyCancelled: the order named was cancelled before
            OrderNotSaved: the order could not be read or the question saved (the database did not answer)
        """
        try:
            async with self.database.acquire() as conn, conn.transaction():
                orders = OrderRepository(self.request_id, conn)
                order = await orders.find_order_to_cancel(distributor_id, salesman_id, order_number, for_update=True)
                if order is None:
                    logger.info("request_id: '%s' Cancel: there is no such posted order", self.request_id)
                    raise OrderToCancelNotFound("No posted order to cancel")
                if order["status"] == "reversed":
                    logger.info("request_id: '%s' Cancel: the order was already cancelled", self.request_id)
                    raise OrderAlreadyCancelled("The order was cancelled before")
                total = await self._total_of(conn, order["id"])
                question = build_cancel_question(order["number"], order["shop_name"], total)
                await orders.set_cancel_signature(order["id"], cancel_signature(session_id, question))
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error(
                "request_id: '%s' The cancel question was not saved", self.request_id, exc_info=safe_exc_info(e)
            )
            raise OrderNotSaved("The order could not be read") from None

        logger.info(
            "request_id: '%s' Cancel asked (order_id: %s, number: %s)", self.request_id, order["id"], order["number"]
        )
        return CancelQuestionResult(
            order_number=order["number"], shop_name=order["shop_name"], order_total=total, cancel_text=question
        )

    async def cancel(
        self, distributor_id: UUID, salesman_id: UUID, session_id: UUID, order_number: str, reason: str
    ) -> CancelOrderResult:
        """
        Cancels the order in Tally and marks it reversed. The question for this order must have been asked in this call.

        Args:
            distributor_id: The salesman's distribution (from the login, never from the model)
            salesman_id: The salesman (from the login)
            session_id: The voice call
            order_number: The order's number, as the question named it
            reason: Why, in his words (kept with the reversal record, cut to MAX_REASON_LENGTH characters)

        Raises:
            OrderToCancelNotFound: he has no order with this number that was posted
            CancelNotConfirmed: this call did not ask the question for this order
            TallyCancelFailed: Tally does not have the order, or it is still live after the cancel (ours stays posted)
            TallyUnavailableError: Tally did not answer; nothing changed here, so cancelling again is safe
            TallyResponseError: Tally's answer could not be read
            OrderNotSaved: the database did not answer; if Tally already cancelled, cancelling again finishes it
        """
        try:
            async with self.database.acquire() as conn, conn.transaction():
                order = await OrderRepository(self.request_id, conn).find_order_to_cancel(
                    distributor_id, salesman_id, order_number
                )
                if order is None:
                    logger.info("request_id: '%s' Cancel: there is no such posted order", self.request_id)
                    raise OrderToCancelNotFound("No posted order to cancel")
                total = await self._total_of(conn, order["id"])
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error(
                "request_id: '%s' The order to cancel was not read", self.request_id, exc_info=safe_exc_info(e)
            )
            raise OrderNotSaved("The order could not be read") from None

        question = build_cancel_question(order["number"], order["shop_name"], total)
        if order["cancel_signature"] != cancel_signature(session_id, question):
            logger.info("request_id: '%s' Cancel refused: this call did not ask for this order", self.request_id)
            raise CancelNotConfirmed("The question for this order was not asked in this call")
        if order["status"] == "reversed":
            return CancelOrderResult(order_number=order["number"], order_total=total, already_cancelled=True)

        try:
            outcome = (await self.tally.cancel_order(order["number"])).outcome
        except (TallyUnavailableError, TallyResponseError) as e:
            logger.error("request_id: '%s' Cancel failed at Tally", self.request_id, exc_info=safe_exc_info(e))
            raise
        if outcome not in ("cancelled", "already_cancelled"):
            logger.error("request_id: '%s' Tally did not cancel the order (outcome: %s)", self.request_id, outcome)
            raise TallyCancelFailed("Tally did not cancel the order")

        await self._finish(distributor_id, salesman_id, order, reason.strip()[: self.MAX_REASON_LENGTH])
        logger.info(
            "request_id: '%s' Order cancelled (order_id: %s, number: %s)", self.request_id, order["id"], order["number"]
        )
        return CancelOrderResult(
            order_number=order["number"], order_total=total, already_cancelled=outcome == "already_cancelled"
        )

    async def _finish(self, distributor_id: UUID, salesman_id: UUID, order, reason: str) -> None:
        """Tally has cancelled the order: write it down (the order's status and its reversal record, together)."""
        try:
            async with self.database.acquire() as conn, conn.transaction():
                locked = await OrderRepository(self.request_id, conn).lock_order_to_finish_cancel(
                    distributor_id, order["id"]
                )
                if locked is not None and locked["status"] == "posted":
                    await OrderRepository(self.request_id, conn).mark_reversed(order["id"])
                if locked is not None and locked["status"] in ("posted", "reversed"):
                    await OrderReversalRepository(self.request_id, conn).create(
                        distributor_id, order["id"], salesman_id, order["number"], reason
                    )
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error(
                "request_id: '%s' The order is cancelled in Tally (number: %s) but was not marked reversed",
                self.request_id,
                order["number"],
                exc_info=safe_exc_info(e),
            )
            raise OrderNotSaved("The order is cancelled in Tally but could not be marked reversed") from None

    async def _total_of(self, conn, order_id: UUID) -> float:
        rows = await OrderLineRepository(self.request_id, conn).list_lines(order_id)
        return round(sum(row["line_total"] for row in rows), 2)
