"""
Approval Schemas

An order that does not fit the shop's credit limit waits for the owner. What the voice agent is told (the outcome of
the wait) and what the owner's page shows and sends. Money is rupees and paise, computed by code.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class ApprovalRequested(BaseModel):
    """An order held for the owner's decision. already_requested: the call had already asked, this is the same one."""

    approval_id: UUID
    already_requested: bool
    expires_at: datetime


class ApprovalOutcome(BaseModel):
    """
    How the wait for the owner ended, for the voice agent.

    decision      approved: the owner let the order through; rejected: he did not; expired: nobody decided in time
    order_number  the order's number once it is in Tally (None otherwise)
    posted        True when the order is in Tally. An approved order that is not posted yet is still being sent
    """

    decision: Literal["approved", "rejected", "expired"]
    order_number: str | None
    posted: bool


class ApprovalLine(BaseModel):
    """One product of an order waiting for the owner."""

    item_name: str
    unit: str
    packets: int
    line_total: float


class PendingApproval(BaseModel):
    """
    An order waiting for the owner, as his page shows it. The credit numbers are the ones from when the order was held.

    status   pending: not decided yet; approved: he approved it but it is not in Tally yet (he can press Approve again)
    over_by  how far past the limit the shop would be with this order: credit_used + order_total - credit_limit
    """

    id: UUID
    status: Literal["pending", "approved"]
    shop_name: str
    salesman_email: str
    order_total: float
    credit_limit: float
    credit_used: float
    over_by: float
    created_at: datetime
    expires_at: datetime
    lines: list[ApprovalLine]


class DecideRequest(BaseModel):
    """The owner's decision."""

    decision: Literal["approve", "reject"]


class DecisionResponse(BaseModel):
    """
    What happened to the order after the owner decided.

    posting  posted: the order is in Tally (order_number); pending: approved, Tally did not answer, press Approve again;
             refused: approved, but the order cannot be sent as it is (the message says why); not_needed: rejected
    """

    decision: Literal["approved", "rejected"]
    posting: Literal["posted", "pending", "refused", "not_needed"]
    order_number: str | None
    message: str
