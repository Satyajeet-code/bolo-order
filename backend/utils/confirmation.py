"""
The payload of the WhatsApp order confirmation (outbox target 'whatsapp', action 'confirm'), as Developer B's handler
expects it (schemas/whatsapp.py, docs/TEAM-B.md 5.2). Pure functions: no database, no network.

Who gets a confirmation: this system keeps no phone numbers (shops are read live from Tally), so the only recipient
there is today is WHATSAPP_RECIPIENT_OVERRIDE, the one number every confirmation goes to during the prototype. Without
it no confirmation is made. When shops get phone numbers and an opt-in, `recipient` is where they come in.
"""

from collections.abc import Sequence
from typing import Any

import config

MAX_ITEMS_LENGTH = 600  # B's limit for items_display
LANGUAGE = "hi"  # the salesman speaks Hinglish: the Hindi template


def format_rupees(amount: float) -> str:
    """1620 -> '₹1,620', 123456.5 -> '₹1,23,456.50' (Indian digit grouping; paise only when there are some)."""
    paise = round(abs(amount) * 100)
    rupees, fraction = divmod(paise, 100)
    digits = str(rupees)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join([*groups, tail])
    sign = "-" if amount < 0 and paise else ""
    return f"{sign}₹{digits}" + (f".{fraction:02d}" if fraction else "")


def format_items(lines: Sequence[Any]) -> str:
    """'Parle-G Carton x10, Surf Excel 1 Kg x4'. Too long for the template: the rest becomes ', +N more'."""
    parts = [f"{line['item_name']} x{line['packets']:g}" for line in lines]
    for shown in range(len(parts), -1, -1):  # all of them first, then one fewer until it fits
        hidden = len(parts) - shown
        text = ", ".join(parts[:shown])
        if hidden:
            text = f"{text}, +{hidden} more" if text else f"+{hidden} more"
        if len(text) <= MAX_ITEMS_LENGTH:
            return text
    return ""  # not reached: with nothing shown the text is short


def recipient() -> dict[str, Any] | None:
    """Who the confirmation goes to: {'to_e164': ..., 'opted_in': ...}, or None when there is nobody to send it to."""
    if config.WHATSAPP_RECIPIENT_OVERRIDE:
        # The handler sends to the override whatever the payload says, so the number is not copied into the payload.
        return {"to_e164": None, "opted_in": True}
    return None


def build_confirmation_payload(
    shop_name: str, order_number: str, lines: Sequence[Any], total: float
) -> dict[str, Any] | None:
    """The payload for one posted order, or None when no confirmation is to be sent."""
    who = recipient()
    if who is None:
        return None
    return {
        **who,
        "language": LANGUAGE,
        "shop_name": shop_name,
        "order_number": order_number,
        "items_display": format_items(lines),
        "total_display": format_rupees(total),
        "total_paise": round(total * 100),
    }
