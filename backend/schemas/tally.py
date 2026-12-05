"""
Tally Schemas

What the Tally integration takes in and gives back. Verified behaviour of Tally is in docs/TALLY-FINDINGS.md.

Money and quantities are floats (rupees and paise, never rounded to whole rupees). Tally stores amounts to the paisa.
"""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class TallyOrderLine(BaseModel):
    """One item of an order to send to Tally. The item name and the unit must match the Tally stock item exactly."""

    item_name: str = Field(min_length=1)
    quantity: float = Field(gt=0)
    unit: str = Field(min_length=1)  # Tally's base unit of the item, e.g. "pkt"
    # How many decimal places the unit allows. Whole numbers unless the caller knows better: on a real TallyPrime,
    # 2.5 pkt was silently stored as 3 pkt (the amount stayed at 2.5 x rate), so the order and its pending value
    # disagreed. Better to refuse than to let Tally round.
    unit_decimals: int = Field(default=0, ge=0, le=4)
    rate: float = Field(ge=0)

    @model_validator(mode="after")
    def _quantity_fits_the_unit(self) -> "TallyOrderLine":
        # normalize() so that 1.0 counts as a whole number
        decimals = max(0, -Decimal(str(self.quantity)).normalize().as_tuple().exponent)
        if decimals > self.unit_decimals:
            raise ValueError(
                f"quantity {self.quantity} has more decimal places than the unit allows ({self.unit_decimals})"
            )
        return self


class TallyOrderDraft(BaseModel):
    """A Sales Order to create in Tally."""

    # Our own order number. It goes in Tally's voucher number, where Tally enforces uniqueness. A number is single use:
    # Tally refuses it again even after the order is cancelled.
    voucher_number: str = Field(min_length=1)
    order_date: date
    due_date: date | None = None  # defaults to the order date
    party_name: str = Field(min_length=1)  # the Tally customer ledger, exact name
    lines: list[TallyOrderLine] = Field(min_length=1)

    @field_validator("voucher_number", "party_name")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class TallyOrderedItem(BaseModel):
    """One item line of an order as Tally stores it."""

    item_name: str
    quantity: float
    unit: str
    rate: float | None = None
    amount: float | None = None


class TallyOrder(BaseModel):
    """A Sales Order as read back from Tally. A cancelled order keeps only its number, date and GUID (Tally blanks the
    rest), so party_name is empty and lines is empty."""

    voucher_number: str
    order_date: date | None = None
    party_name: str = ""
    is_cancelled: bool = False
    guid: str | None = None
    master_id: str | None = None
    lines: list[TallyOrderedItem] = []


class TallyStockItem(BaseModel):
    """A stock item's closing stock. Pending orders are NOT subtracted: Tally does not do that, our code does."""

    name: str
    unit: str
    quantity: float


class TallyLedgerBalance(BaseModel):
    """A ledger's closing balance. balance_due is positive when the customer owes money (a debit); Tally itself writes
    debits as negative numbers."""

    name: str
    group: str
    balance_due: float


class TallyCommitResult(BaseModel):
    """The result of sending an order to Tally.

    created         the order is now in Tally
    already_exists  a live order with this number is already in Tally (a retry, or a repeat): nothing was sent
    number_used     the number belongs to a cancelled order: Tally never accepts it again, use a new number
    rejected        Tally refused the order and said why (unknown shop or item): see error_message
    failed          Tally refused it without a reason, or did not create it
    """

    outcome: Literal["created", "already_exists", "number_used", "rejected", "failed"]
    voucher_number: str
    master_id: str | None = None
    # Tally's own words. They contain shop and item names: show them to the salesman if needed, never log them.
    error_message: str | None = None


class TallyCancelResult(BaseModel):
    """The result of cancelling an order in Tally (confirmed by reading the order back, not by Tally's counters)."""

    outcome: Literal["cancelled", "not_found", "already_cancelled", "failed"]
    voucher_number: str
