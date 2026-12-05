"""
Pydantic schemas of the WhatsApp order confirmation.
"""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

# A phone number in international form: + and the country code and number, 7 to 15 digits in all.
E164 = Annotated[str, StringConstraints(pattern=r"^\+[1-9][0-9]{6,14}$")]
_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class OrderConfirmationPayload(BaseModel):
    """
    The payload of an outbox job with target 'whatsapp' and action 'confirm' (what A builds when an order is posted).

    The *_display fields are text that A has already formatted (money included), so this code never formats money.
    Fields that are not listed here (for example total_paise) are ignored.

    Never log an instance or its error details: they hold a phone number and the shop's name.
    """

    model_config = ConfigDict(extra="ignore")

    to_e164: E164 | None = None  # the retailer's number. Ignored while WHATSAPP_RECIPIENT_OVERRIDE is set.
    language: str = "en"  # 'hi' picks the Hindi template, anything else the English one
    shop_name: _Text
    order_number: _Text
    items_display: _Text
    qty_display: _Text = "-"  # the template has a Quantity line; A's payload does not carry it yet
    price_display: _Text = "-"  # the same for the Price line
    total_display: _Text
    opted_in: bool = False
