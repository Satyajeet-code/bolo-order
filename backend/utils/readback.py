"""
The read-back sentence.

The sentence the voice agent says to the salesman to check the order before it goes on. It is built here, by code, from
the saved draft: the model says it word for word and never words the items, the quantities or the total itself.

Short Hinglish, written in Roman letters, so the same text reads well in the transcript and sounds right when spoken.
It holds the shop, each product with its packets, and the total. It names order contents: never log it.
"""

import hashlib

from schemas.order import ReadBackLine

# What Tally calls a unit, in the word that is said aloud. Any other unit is said as Tally has it.
SPOKEN_UNITS = {"pkt": "packet", "pkts": "packet"}


def rupees_in_words(amount: float) -> str:
    """5640.0 -> '5640 rupaye'; 5640.5 -> '5640 rupaye 50 paise'. No separators, so it is spoken plainly."""
    rupees, paise = divmod(round(amount * 100), 100)
    return f"{rupees} rupaye" if paise == 0 else f"{rupees} rupaye {paise} paise"


def readback_signature(readback_text: str) -> str:
    """
    What identifies a read-back sentence (its SHA-256). It is saved when the sentence is given to the salesman, and an
    order is posted only when the sentence of the order as it is now has the same signature: the order that goes to
    Tally is exactly the one he heard. The sentence holds the shop, every product with its packets, and the total.
    """
    return hashlib.sha256(readback_text.encode("utf-8")).hexdigest()


def build_cancel_question(number: str, shop_name: str, order_total: float) -> str:
    """
    The question that asks the salesman whether an order goes, for example:
    "Order BO-1001, Sharma General Store ka, total 5640 rupaye. Isse cancel kar doon?"
    It names the order, its shop and its total, so he hears which order is meant. It names order contents: never log it.
    """
    return f"Order {number}, {shop_name} ka, total {rupees_in_words(order_total)}. Isse cancel kar doon?"


def cancel_signature(session_id: object, question: str) -> str:
    """
    What identifies a cancel question asked in one voice call. The question is saved with the order when it is asked,
    and the order is cancelled only when the question of this call, for this order as it is, has the same signature.
    """
    return readback_signature(f"{session_id}|{question}")


def build_readback(shop_name: str, lines: list[ReadBackLine], order_total: float) -> str:
    """
    The sentence for an order, for example:
    "Sharma General Store ke liye: Parle-G Carton 10 packet, Surf Excel 2 packet. Total 5640 rupaye. Sab theek hai?"

    Args:
        shop_name: The shop, as Tally has it
        lines: The products, in the order they were added; at least one
        order_total: The total of the order, computed by code

    Raises:
        ValueError: there are no lines (an empty order is never read back)
    """
    if not lines:
        raise ValueError("an empty order cannot be read back")
    items = ", ".join(
        f"{line.item_name} {line.packets} {SPOKEN_UNITS.get(line.unit.casefold(), line.unit)}" for line in lines
    )
    return f"{shop_name} ke liye: {items}. Total {rupees_in_words(order_total)}. Sab theek hai?"
