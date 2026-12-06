from datetime import datetime

from pydantic import BaseModel


class StateMismatch(BaseModel):
    """An order whose state in our database and in Tally do not agree."""

    number: str
    ours: str  # the status in our database: posted, reversed, failed
    tally: str  # what Tally holds: live, cancelled, missing


class ReconciliationReport(BaseModel):
    """
    What one comparison of our orders with Tally found. Only order numbers and states: never a shop or a product.

    duplicate_commits: the number of EXTRA vouchers Tally holds for numbers of ours (a number held twice counts 1).
    It is the figure that must be 0. ok is true only when every list is empty.
    """

    ok: bool
    duplicate_commits: int
    duplicate_numbers: list[str]
    missing_in_tally: list[str]  # posted or reversed in our database, not in Tally
    not_in_our_db: list[str]  # a BO- order in Tally that none of our orders has the number of
    state_mismatches: list[StateMismatch]
    stuck_posting: list[str]  # in Tally, but our database never marked it posted: posting it again finishes it
    tally_orders: int
    our_orders: int
    checked_at: datetime | None = None


class ReconciliationStatus(BaseModel):
    """What the dashboard shows: the latest comparison and how the earlier ones went."""

    last_run: ReconciliationReport | None
    runs_total: int
    runs_with_duplicates: int
