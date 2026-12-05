"""
Credit Schemas

The answer to "how much credit does this shop have left?". All numbers are computed by code, never by the model.
"""

from pydantic import BaseModel


class CreditCheckResult(BaseModel):
    """
    used       = the shop's balance in Tally (what it owes) + the value of its live Sales Orders. Tally keeps pending
                 orders out of the ledger balance, so without adding them the same credit would be given twice.
    room_left  = credit_limit - used, never below zero; None when the shop has no limit in Tally.
    over_limit = used is already above the limit (False when there is no limit).

    The three order_* fields are about the call's draft order, and are None unless the call has a draft for THIS shop
    with at least one item (so they never describe another shop's order):
    order_total      the draft's total, computed by code
    order_fits       used + order_total is within the limit (True when there is no limit)
    room_after_order credit_limit - used - order_total, never below zero (None when there is no limit)

    Amounts are rupees and paise.
    """

    shop_name: str  # exactly as Tally has it
    credit_limit: float | None  # None: no limit set in Tally, so nothing blocks the order
    balance_due: float
    pending_orders_value: float
    used: float
    room_left: float | None
    over_limit: bool
    order_total: float | None = None
    order_fits: bool | None = None
    room_after_order: float | None = None

    def fits(self, order_amount: float) -> bool:
        """True when an order of this value keeps the shop within its limit (always true with no limit)."""
        return self.credit_limit is None or round(self.used + order_amount, 2) <= self.credit_limit
