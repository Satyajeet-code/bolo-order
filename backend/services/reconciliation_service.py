"""
Reconciliation Service

Proves that no order was committed to Tally twice. It reads the Sales Orders that Tally really holds (live, through the
connector), reads the orders our database numbered, compares them and records the result of every run.

The comparison (`reconcile`) is a plain function with no database and no Tally, so every rule can be tested alone:
- duplicate: Tally holds more than one voucher under a number of ours. This is the figure that must be 0.
- missing: our database says posted (or reversed), Tally does not hold the order.
- state mismatch: posted in our database but cancelled in Tally, reversed but still live, or failed but live in Tally.
- stuck posting: Tally holds the order, our database never marked it posted. Posting it again finishes it.
- not ours: a BO- order in Tally that no order of ours has the number of.

Only order numbers and states are written down and logged: never a shop, a product or an amount.
Tally holds one company, so "not ours" is judged against the numbers of every distribution.
"""

import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

import asyncpg

from database import Database, db
from integrations.tally import TallyIntegration
from repository.reconciliation_repository import ReconciliationRepository
from schemas.reconciliation import ReconciliationReport, ReconciliationStatus, StateMismatch
from schemas.tally import TallyOrder
from utils.errors import ReconciliationUnavailable, TallyResponseError, TallyUnavailableError
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

OUR_PREFIX = "BO-"  # the numbers we give (DistributorRepository.next_order_number); other Tally orders are not ours


@dataclass(frozen=True)
class OurOrder:
    """An order of ours that has a number, as far as the comparison needs it."""

    number: str
    status: str


def reconcile(
    ours: Iterable[OurOrder], known_numbers: Iterable[str], tally_orders: Iterable[TallyOrder]
) -> ReconciliationReport:
    """
    Compares our orders with the Sales Orders of Tally.

    Args:
        ours: The orders of one distribution that have a number
        known_numbers: Every number ever given, by any distribution (to tell an order that is not ours)
        tally_orders: Every Sales Order read from Tally (the ones without our prefix are left out)

    Returns:
        The report. Numbers are compared without regard to case, as Tally does.
    """
    by_number: dict[str, list[TallyOrder]] = defaultdict(list)
    for order in tally_orders:
        if order.voucher_number.strip().upper().startswith(OUR_PREFIX):
            by_number[order.voucher_number.strip().upper()].append(order)

    duplicate_numbers = sorted(number for number, vouchers in by_number.items() if len(vouchers) > 1)
    duplicate_commits = sum(len(vouchers) - 1 for vouchers in by_number.values())

    missing: list[str] = []
    mismatches: list[StateMismatch] = []
    stuck: list[str] = []
    our_orders = list(ours)
    for order in sorted(our_orders, key=lambda o: o.number):
        number = order.number.strip().upper()
        vouchers = by_number.get(number, [])
        live = [voucher for voucher in vouchers if not voucher.is_cancelled]
        tally_state = "missing" if not vouchers else ("live" if live else "cancelled")
        if order.status == "posted":
            if not vouchers:
                missing.append(number)
            elif not live:
                mismatches.append(StateMismatch(number=number, ours="posted", tally="cancelled"))
        elif order.status == "reversed":
            if not vouchers:
                missing.append(number)
            elif live:
                mismatches.append(StateMismatch(number=number, ours="reversed", tally="live"))
        elif order.status == "posting":
            if live:
                stuck.append(number)
        elif order.status == "failed" and live:
            mismatches.append(StateMismatch(number=number, ours="failed", tally=tally_state))

    known = {number.strip().upper() for number in known_numbers}
    not_ours = sorted(number for number in by_number if number not in known)

    return ReconciliationReport(
        ok=not (duplicate_commits or missing or mismatches or stuck or not_ours),
        duplicate_commits=duplicate_commits,
        duplicate_numbers=duplicate_numbers,
        missing_in_tally=sorted(missing),
        not_in_our_db=not_ours,
        state_mismatches=mismatches,
        stuck_posting=sorted(stuck),
        tally_orders=sum(len(vouchers) for vouchers in by_number.values()),
        our_orders=len(our_orders),
    )


class ReconciliationService:
    """
    Service for the comparison with Tally (route -> ReconciliationController -> ReconciliationService).

    Attributes:
        request_id: Unique identifier for tracking the request across log lines
        database: Where the connection is borrowed from (tests pass their own)
        tally: The Tally integration (tests pass one with a fake transport)
    """

    def __init__(self, request_id: str, database: Database | None = None, tally: TallyIntegration | None = None):
        self.request_id = request_id
        self.database = database or db
        self.tally = tally or TallyIntegration(request_id=request_id)

    async def run(self, distributor_id: UUID) -> ReconciliationReport:
        """
        Reads Tally and our orders, compares them and records the run.

        Raises:
            TallyUnavailableError: Tally did not answer (nothing is recorded: nothing was compared)
            TallyResponseError: Tally's answer cannot be read
            ReconciliationUnavailable: the database did not answer
        """
        # Tally is read first and no connection is held while it answers (it can take seconds).
        try:
            tally_orders = await self.tally.list_orders()
        except (TallyUnavailableError, TallyResponseError) as e:
            logger.error(
                "request_id: '%s' Reconciliation could not read Tally", self.request_id, exc_info=safe_exc_info(e)
            )
            raise

        try:
            async with self.database.acquire() as conn:
                repository = ReconciliationRepository(self.request_id, conn)
                ours = [OurOrder(r["number"], r["status"]) for r in await repository.numbered_orders(distributor_id)]
                known = await repository.all_numbers()
                report = reconcile(ours, known, tally_orders)
                saved = await repository.save_run(
                    distributor_id,
                    report.ok,
                    report.duplicate_commits,
                    report.tally_orders,
                    report.our_orders,
                    report.model_dump(mode="json", exclude={"checked_at"}),
                )
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' The comparison was not saved", self.request_id, exc_info=safe_exc_info(e))
            raise ReconciliationUnavailable("The comparison could not be saved") from None

        report.checked_at = saved["checked_at"]
        logger.info(
            "request_id: '%s' Reconciliation done (ok: %s, duplicates: %d, missing: %d, mismatches: %d, stuck: %d, "
            "not ours: %d, tally orders: %d, our orders: %d)",
            self.request_id,
            report.ok,
            report.duplicate_commits,
            len(report.missing_in_tally),
            len(report.state_mismatches),
            len(report.stuck_posting),
            len(report.not_in_our_db),
            report.tally_orders,
            report.our_orders,
        )
        return report

    async def status(self, distributor_id: UUID) -> ReconciliationStatus:
        """
        The latest run and the counts of all runs.

        Raises:
            ReconciliationUnavailable: the database did not answer
        """
        try:
            async with self.database.acquire() as conn:
                repository = ReconciliationRepository(self.request_id, conn)
                latest = await repository.latest_run(distributor_id)
                counts = await repository.run_counts(distributor_id)
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' The comparisons were not read", self.request_id, exc_info=safe_exc_info(e))
            raise ReconciliationUnavailable("The comparisons could not be read") from None

        last = None
        if latest is not None:
            report = latest["report"]
            if isinstance(report, str):  # the jsonb codec of the pool gives a dict; a plain connection gives text
                report = json.loads(report)
            last = ReconciliationReport(**report, checked_at=latest["checked_at"])
        return ReconciliationStatus(
            last_run=last, runs_total=counts["runs_total"], runs_with_duplicates=counts["runs_with_duplicates"]
        )
