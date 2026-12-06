"""
Cost Schemas

The cost math on the owner's dashboard: what Gemini cost (tokens x Google's price), what that is per order, how long
the capture of an order took, and what it saves against typing the order in by hand. Only counts, tokens, money and
seconds: never what was said.
"""

from pydantic import BaseModel


class CostLine(BaseModel):
    """One row of the working: tokens of one kind, the price per million, and the cost they make."""

    label: str  # "Audio the salesman spoke (input)"
    tokens: int
    usd_per_million: float
    usd: float


class CaptureTime(BaseModel):
    """
    How long the capture of one order took: the length of a call divided by the orders posted in it, over the calls
    that posted at least one order. It includes the salesman's own pauses. None when no call posted an order.
    """

    calls: int
    p50_seconds: float | None
    p90_seconds: float | None


class ManualBaseline(BaseModel):
    """The deck's model of typing an order into Tally by hand: minutes per order at a staff rate."""

    minutes_per_order: float
    inr_per_hour: float
    inr_per_order: float


class CostReport(BaseModel):
    """
    The cost math of the last `window_days` days.

    calls                  voice calls in the window
    calls_with_usage       of them, the calls for which Gemini reported usage at least once (cost is a lower bound for
                           the others)
    orders                 orders posted from those calls (an order cancelled later was posted, so it counts)
    lines                  the working: tokens x price, one row per kind of token
    gemini_usd / gemini_inr  the total cost of all the calls, including the calls that posted nothing
    inr_per_order          gemini_inr / orders (None until an order was posted)
    minutes_saved          orders x (manual minutes - measured minutes per order), never below 0, at the median
    inr_saved              orders x manual cost per order - gemini_inr (can be negative)
    """

    window_days: int
    calls: int
    calls_with_usage: int
    orders: int
    total_tokens: int
    lines: list[CostLine]
    gemini_usd: float
    gemini_inr: float
    usd_inr: float
    inr_per_order: float | None
    usd_per_order: float | None
    deck_inr_per_order_low: float
    deck_inr_per_order_high: float
    capture_time: CaptureTime
    manual: ManualBaseline
    minutes_saved: float | None
    inr_saved: float | None
