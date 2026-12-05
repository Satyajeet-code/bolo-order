"""
Stock Schemas

The answer to "is this much of this product available?". All numbers are computed by code, never by the model.
"""

from pydantic import BaseModel


class StockCheckResult(BaseModel):
    """
    available = Tally's closing stock minus the quantity of the live Sales Orders that are still pending. A Sales Order
    does not reduce Tally's stock by itself, so without the subtraction the same packets would be sold twice.

    Quantities are whole packets (the unit of the item); never below zero.
    """

    item_name: str  # exactly as Tally has it
    unit: str
    requested: int
    available: int
    enough: bool
    shortfall: int  # 0 when enough
