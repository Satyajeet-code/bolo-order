"""
Order Schemas

What the order tools give back. Decisions are made by code; the model only says what is here.
"""

from datetime import date
from uuid import UUID

from pydantic import BaseModel


class SetLineResult(BaseModel):
    """
    The line as it is now. All money is computed by code from Tally's price: the model only says it.

    packets           how many packets of the product the order now has (this call SET it, it did not add to it)
    previous_packets  what the order had before (None when the product was not on it yet)
    unit_price        Tally's Standard Selling Price per packet on the order date
    line_total        packets x unit_price, to the paisa
    order_total       the total of every line of the order
    line_count        how many different products are on the order
    """

    item_name: str  # exactly as Tally has it
    unit: str
    packets: int
    previous_packets: int | None
    unit_price: float
    line_total: float
    order_total: float
    line_count: int


class RemoveLineResult(BaseModel):
    """
    The order after a product was taken off it.

    removed_packets  how many packets the removed line had
    order_total      the total of the lines that are left (0 when none is)
    line_count       how many different products are left
    """

    item_name: str  # exactly as the order had it (Tally's name)
    unit: str
    removed_packets: int
    order_total: float
    line_count: int


class ReadBackLine(BaseModel):
    """One product of the draft, as the read-back says it."""

    item_name: str  # Tally's name
    unit: str
    packets: int


class ReadBackResult(BaseModel):
    """
    The order to read back to the salesman.

    readback_text  the sentence the model must say word for word. Built by code from the saved draft: the model never
                   words the items, the quantities or the total itself
    order_total    the total in the sentence (rupees and paise)
    line_count     how many different products are in the sentence
    """

    readback_text: str
    order_total: float
    line_count: int


class LastOrderLine(BaseModel):
    """One product of the shop's last order, as it can be put on a new one."""

    item_name: str  # exactly as Tally has it: check_stock and set_line take it as it is
    packets: int
    unit: str


class LastOrderResult(BaseModel):
    """
    The shop's last live order in Tally, to copy into the new one.

    order_date     the day the last order was made (YYYY-MM-DD)
    lines          its products with their packets (one line per product)
    skipped_lines  lines that cannot be copied because their quantity is not a whole number of packets

    Prices and amounts are left out on purpose: the new order is priced at Tally's selling price today (set_line).
    The old order's number is left out too: the only order number the agent may say is the one post_order gives.
    """

    order_date: date
    lines: list[LastOrderLine]
    skipped_lines: int


class PostOrderResult(BaseModel):
    """
    The order that is now in Tally.

    order_number     Tally's voucher number, made by code (for example BO-1001): the only number the model may say
    order_total      the total of the order, to the paisa
    line_count       how many different products the order has
    already_posted   True when this call had already posted this order (the same number comes back; nothing was sent)
    """

    order_number: str
    order_total: float
    line_count: int
    already_posted: bool


class StartOrderResult(BaseModel):
    """
    The draft that was started.

    order_id             the draft's id: the next tools take it
    shop_name            the Tally customer, exactly as Tally has it
    already_started      True when this call already had a draft (it is the same one; its shop is now this shop)
    possible_duplicate   True when this shop already has an order today in Tally, or another call started one in the
                         last minutes. It is a warning for the salesman to decide on; the draft is made either way
    orders_today_in_tally / other_open_orders   the two numbers behind the warning
    """

    order_id: UUID
    shop_name: str
    already_started: bool
    possible_duplicate: bool
    orders_today_in_tally: int
    other_open_orders: int


class CancelQuestionResult(BaseModel):
    """
    The question that asks the salesman whether this order goes (cancel_order without confirmed). Nothing is cancelled.

    order_number   the order it is about (the one to pass again to confirm)
    shop_name      the order's shop
    order_total    the order's total, to the paisa
    cancel_text    the sentence to say, built by code
    """

    order_number: str
    shop_name: str
    order_total: float
    cancel_text: str


class CancelOrderResult(BaseModel):
    """
    The order is cancelled in Tally.

    order_number       the order that was cancelled
    order_total        what it was worth, to the paisa
    already_cancelled  True when it had been cancelled before (nothing was sent to Tally now)
    """

    order_number: str
    order_total: float
    already_cancelled: bool
