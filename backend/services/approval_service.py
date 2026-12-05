"""
Approval Service

An order that does not fit the shop's credit limit cannot be posted by the salesman's call. It is held, and only the
owner (the distribution's admin), on his own page, can let it through. There is no approve tool: the voice agent can
ask, and wait, and say what the owner decided; it can never decide.

The rules:
- request() holds a draft order for the owner. It needs a draft that was read back exactly as it is now, and that really
  does not fit the credit limit (the code checks, not the model). The order is then 'pending_approval': its items cannot
  change and the call cannot start another order. Asking again returns the same approval.
- The owner has APPROVAL_WAIT_SECONDS. Past that the approval is 'expired' and the order goes back to 'draft'. Nothing
  runs in the background: an approval is closed by whoever looks at it first (the waiting call, or the owner's list).
- decide() records the owner's decision. Approve: the order becomes 'approved' and is posted to Tally right away by
  the server (OrderService.post_approved), so it does not depend on the call still being open. Reject: the order goes
  back to 'draft' so the salesman can change it. A decision is final, except that pressing Approve again on an approved
  order that Tally has not taken yet tries to post it again (posting is safe to repeat).
- wait() is what the call does while the owner decides: it looks at the approval every APPROVAL_POLL_SECONDS and borrows
  a database connection only for each look, never while it sleeps.
- The distribution always comes from the login. An owner can only reach the approvals of his own distribution.

The owner's note is not kept or passed on: free text from a person must never reach the model. Shop names are order
contents: never logged. The logs carry ids and counts.
"""

import asyncio
from uuid import UUID

import asyncpg

import config
from database import Database, db
from integrations.tally import TallyIntegration
from repository.approval_repository import ApprovalRepository
from repository.order_line_repository import OrderLineRepository
from repository.order_repository import OrderRepository
from schemas.approval import (
    ApprovalLine,
    ApprovalOutcome,
    ApprovalRequested,
    DecisionResponse,
    PendingApproval,
)
from services.credit_service import CreditService
from services.order_service import OrderService
from utils.errors import (
    ApprovalAlreadyDecided,
    ApprovalNotFound,
    ApprovalNotNeeded,
    EmptyOrder,
    NoOrderStarted,
    NotEnoughStock,
    NotReadBack,
    OrderNotSaved,
    TallyRejected,
    TallyResponseError,
    TallyUnavailableError,
    UnknownProduct,
    UnknownShop,
)
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

DATABASE_ERRORS = (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError)  # RuntimeError: the pool is not open


class ApprovalService:
    """
    Service for the owner's approvals (tool or route -> ApprovalService -> repositories, TallyIntegration).

    Attributes:
        request_id: Unique identifier for tracking the call across log lines
        tally: The Tally integration (the credit check and the posting use it)
        database: Where the connection is borrowed from (tests pass their own)
        orders: The order service that posts an approved order
    """

    POSTING_GRACE_SECONDS = 60  # how long the call keeps waiting for an approved order to reach Tally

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
        self.orders = OrderService(request_id, tally=self.tally, database=self.database)

    # ------------------------------------------------------------ the call asks and waits

    async def request(self, distributor_id: UUID, salesman_id: UUID, session_id: UUID) -> ApprovalRequested:
        """
        Holds the call's order for the owner's decision (or returns the approval it already has).

        Raises:
            NoOrderStarted: the call has no order
            EmptyOrder: the order has no items
            NotReadBack: the order as it is now was not read back to the salesman
            ApprovalNotNeeded: the order fits the credit limit (or is no longer a draft): nothing to approve
            UnknownShop: the shop is no longer in Tally
            TallyUnavailableError / TallyResponseError: the credit could not be checked
            OrderNotSaved: the database did not answer
        """
        order, rows = await self._read_call_order(distributor_id, salesman_id, session_id)
        if order["status"] == "pending_approval":
            return await self._existing(order["id"])
        if order["status"] != "draft":
            raise ApprovalNotNeeded("The order is not a draft")
        if not rows:
            raise EmptyOrder("The order has no items")
        self.orders.require_read_back(order, rows)

        total = round(sum(row["line_total"] for row in rows), 2)
        credit = await CreditService(self.request_id, tally=self.tally, database=self.database).check(
            order["shop_name"]
        )
        if credit.credit_limit is None or credit.fits(total):
            logger.info("request_id: '%s' Approval not needed: the order fits the credit limit", self.request_id)
            raise ApprovalNotNeeded("The order fits the credit limit")

        try:
            async with self.database.acquire() as conn, conn.transaction():
                orders = OrderRepository(self.request_id, conn)
                locked = await orders.lock_order_to_post(distributor_id, salesman_id, session_id)
                if locked is None:
                    raise NoOrderStarted("This call has no order")
                if locked["status"] == "pending_approval":  # another request held it while Tally was read
                    return await self._existing_in(conn, locked)
                if locked["id"] != order["id"] or locked["status"] != "draft":
                    raise ApprovalNotNeeded("The order is not a draft")
                current = await OrderLineRepository(self.request_id, conn).list_lines(locked["id"])
                self.orders.require_read_back(dict(locked), current)  # changed since the check: refused here
                if not await orders.move_status(locked["id"], "draft", "pending_approval"):
                    raise OrderNotSaved("The order could not be held")
                opened = await ApprovalRepository(self.request_id, conn).create(
                    distributor_id,
                    locked["id"],
                    salesman_id,
                    credit.credit_limit,
                    credit.used,
                    round(sum(row["line_total"] for row in current), 2),
                    config.APPROVAL_WAIT_SECONDS,
                )
        except DATABASE_ERRORS as e:
            logger.error("request_id: '%s' The order was not held", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The order could not be held") from None

        logger.info(
            "request_id: '%s' Order held for approval (order_id: %s, approval_id: %s)",
            self.request_id,
            order["id"],
            opened["id"],
        )
        return ApprovalRequested(approval_id=opened["id"], already_requested=False, expires_at=opened["expires_at"])

    async def wait(self, distributor_id: UUID, approval_id: UUID) -> ApprovalOutcome:
        """
        Waits until the owner has decided (and, if he approved, the order is in Tally), or his time is up. Looks every
        APPROVAL_POLL_SECONDS. If the call ends, the task is cancelled and the approval simply stays open for the owner.

        Raises:
            OrderNotSaved: the database did not answer, or the approval is not there
        """
        approved_since: float | None = None
        while True:
            state = await self._read_state(distributor_id, approval_id)
            status = state["status"]
            if status == "rejected":
                return ApprovalOutcome(decision="rejected", order_number=None, posted=False)
            if status == "expired":
                return ApprovalOutcome(decision="expired", order_number=None, posted=False)
            if status == "approved":
                if state["order_status"] == "posted":
                    return ApprovalOutcome(decision="approved", order_number=state["order_number"], posted=True)
                now = asyncio.get_running_loop().time()
                approved_since = now if approved_since is None else approved_since
                if state["order_status"] == "failed" or now - approved_since >= self.POSTING_GRACE_SECONDS:
                    return ApprovalOutcome(decision="approved", order_number=None, posted=False)
            elif state["is_expired"] and await self._expire(distributor_id, approval_id):
                logger.info("request_id: '%s' Approval expired (approval_id: %s)", self.request_id, approval_id)
                return ApprovalOutcome(decision="expired", order_number=None, posted=False)
            await asyncio.sleep(config.APPROVAL_POLL_SECONDS)

    # ------------------------------------------------------------ the owner looks and decides

    async def list_pending(self, distributor_id: UUID) -> list[PendingApproval]:
        """The distribution's orders waiting for the owner, oldest first. Approvals past their time are closed first."""
        try:
            async with self.database.acquire() as conn, conn.transaction():
                approvals = ApprovalRepository(self.request_id, conn)
                orders = OrderRepository(self.request_id, conn)
                for order_id in await approvals.expire_stale(distributor_id):
                    await orders.move_status(order_id, "pending_approval", "draft")
                rows = await approvals.list_pending(distributor_id)
                lines = OrderLineRepository(self.request_id, conn)
                pending = []
                for row in rows:
                    items = await lines.list_lines(row["order_id"])
                    pending.append(
                        PendingApproval(
                            id=row["id"],
                            status=row["status"],
                            shop_name=row["shop_name"],
                            salesman_email=row["salesman_email"],
                            order_total=row["order_total"],
                            credit_limit=row["credit_limit"],
                            credit_used=row["credit_used"],
                            over_by=round(row["credit_used"] + row["order_total"] - row["credit_limit"], 2),
                            created_at=row["created_at"],
                            expires_at=row["expires_at"],
                            lines=[
                                ApprovalLine(
                                    item_name=item["item_name"],
                                    unit=item["unit"],
                                    packets=item["packets"],
                                    line_total=item["line_total"],
                                )
                                for item in items
                            ],
                        )
                    )
        except DATABASE_ERRORS as e:
            logger.error("request_id: '%s' The approvals were not read", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The approvals could not be read") from None
        logger.info("request_id: '%s' Approvals listed (count: %d)", self.request_id, len(pending))
        return pending

    async def decide(self, distributor_id: UUID, owner_id: UUID, approval_id: UUID, approve: bool) -> DecisionResponse:
        """
        Records the owner's decision and, on approve, posts the order to Tally.

        Raises:
            ApprovalNotFound: no approval with this id in this distribution
            ApprovalAlreadyDecided: it was rejected or expired already (or its time is up now)
            OrderNotSaved: the database did not answer
        """
        order_id = await self._record_decision(distributor_id, owner_id, approval_id, approve)
        if not approve:
            return DecisionResponse(
                decision="rejected",
                posting="not_needed",
                order_number=None,
                message="Rejected. The order was not sent.",
            )
        try:
            posted = await self.orders.post_approved(distributor_id, order_id)
        except (TallyUnavailableError, TallyResponseError, OrderNotSaved):  # the services have already logged it
            return DecisionResponse(
                decision="approved",
                posting="pending",
                order_number=None,
                message="Approved, but the order is not in Tally yet. Press Approve again to send it.",
            )
        except (NotEnoughStock, TallyRejected, UnknownShop, UnknownProduct, NotReadBack, EmptyOrder, NoOrderStarted):
            return DecisionResponse(
                decision="approved",
                posting="refused",
                order_number=None,
                message="Approved, but the order cannot be sent as it is (stock or Tally changed). Ask the salesman.",
            )
        return DecisionResponse(
            decision="approved",
            posting="posted",
            order_number=posted.order_number,
            message=f"Approved. The order is in Tally as {posted.order_number}.",
        )

    # ------------------------------------------------------------ inside

    async def _read_call_order(self, distributor_id: UUID, salesman_id: UUID, session_id: UUID):
        """The call's latest order and its lines (looked at, then released)."""
        try:
            async with self.database.acquire() as conn, conn.transaction():
                row = await OrderRepository(self.request_id, conn).lock_order_to_post(
                    distributor_id, salesman_id, session_id
                )
                if row is None:
                    raise NoOrderStarted("This call has no order")
                return dict(row), await OrderLineRepository(self.request_id, conn).list_lines(row["id"])
        except DATABASE_ERRORS as e:
            logger.error("request_id: '%s' The order was not read", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The order could not be read") from None

    async def _existing(self, order_id: UUID) -> ApprovalRequested:
        try:
            async with self.database.acquire() as conn:
                return await self._existing_in(conn, {"id": order_id})
        except DATABASE_ERRORS as e:
            logger.error("request_id: '%s' The approval was not read", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The approval could not be read") from None

    async def _existing_in(self, conn, order) -> ApprovalRequested:
        """The open approval of an order that is already held (asking twice gives the same approval)."""
        found = await ApprovalRepository(self.request_id, conn).find_pending_for_order(order["id"])
        if found is None:
            raise OrderNotSaved("The held order has no open approval")
        return ApprovalRequested(approval_id=found["id"], already_requested=True, expires_at=found["expires_at"])

    async def _read_state(self, distributor_id: UUID, approval_id: UUID):
        try:
            async with self.database.acquire() as conn:
                state = await ApprovalRepository(self.request_id, conn).read_state(distributor_id, approval_id)
        except DATABASE_ERRORS as e:
            logger.error("request_id: '%s' The approval was not read", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The approval could not be read") from None
        if state is None:
            raise OrderNotSaved("The approval is not there")
        return state

    async def _expire(self, distributor_id: UUID, approval_id: UUID) -> bool:
        """Closes an open approval that is past its time, and gives the order back as a draft. False if decided."""
        try:
            async with self.database.acquire() as conn, conn.transaction():
                approvals = ApprovalRepository(self.request_id, conn)
                row = await approvals.lock(distributor_id, approval_id)
                if row is None or row["status"] != "pending" or not row["is_expired"]:
                    return False
                await approvals.expire(approval_id)
                await OrderRepository(self.request_id, conn).move_status(row["order_id"], "pending_approval", "draft")
                return True
        except DATABASE_ERRORS as e:
            logger.error("request_id: '%s' The approval was not closed", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The approval could not be closed") from None

    async def _record_decision(self, distributor_id: UUID, owner_id: UUID, approval_id: UUID, approve: bool) -> UUID:
        """Saves the decision (one transaction) and returns the order's id."""
        try:
            async with self.database.acquire() as conn, conn.transaction():
                approvals = ApprovalRepository(self.request_id, conn)
                orders = OrderRepository(self.request_id, conn)
                row = await approvals.lock(distributor_id, approval_id)
                if row is None:
                    raise ApprovalNotFound("There is no such approval")
                order_id = row["order_id"]
                if row["status"] == "pending" and row["is_expired"]:
                    await approvals.expire(approval_id)
                    await orders.move_status(order_id, "pending_approval", "draft")
                    decided = None  # closed by this request: the transaction must still commit before it is refused
                elif row["status"] == "pending":
                    decided = "approved" if approve else "rejected"
                    await approvals.decide(approval_id, decided, owner_id)
                    await orders.move_status(order_id, "pending_approval", "approved" if approve else "draft")
                elif row["status"] == "approved" and approve:
                    decided = "approved"  # pressed again: the order may not have reached Tally the first time
                else:
                    raise ApprovalAlreadyDecided("The approval was already decided or expired")
        except DATABASE_ERRORS as e:
            logger.error("request_id: '%s' The decision was not saved", self.request_id, exc_info=safe_exc_info(e))
            raise OrderNotSaved("The decision could not be saved") from None

        if decided is None:
            raise ApprovalAlreadyDecided("The approval expired")
        logger.info(
            "request_id: '%s' Approval decided (approval_id: %s, decision: %s)", self.request_id, approval_id, decided
        )
        return order_id
