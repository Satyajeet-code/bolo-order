"""
Order tools: the functions the voice agent calls to build the order of the call (start_order, set_line, remove_line,
get_readback), to copy the shop's last order (get_last_order), to send the order to Tally (post_order) and to cancel
a posted order (cancel_order).

Same shape as the other tools: each call makes its own request_id, the first log line carries the session_id, and the
result is a plain dict with a "status". Who is calling (distribution, salesman) comes from the call's session state,
never from the model. Shop names are order contents and are never logged.
"""

import re
import uuid
from typing import Any

from google.adk.tools.tool_context import ToolContext

from services.cancel_order_service import CancelOrderService
from services.last_order_service import LastOrderService
from services.order_service import OrderService
from tools.session_state import caller_from
from tools.stock_tools import MAX_PACKETS
from utils.errors import (
    ApprovalPending,
    CancelNotConfirmed,
    EmptyOrder,
    LineNotOnOrder,
    NeedsApproval,
    NoOrderStarted,
    NoPreviousOrder,
    NoPrice,
    NotEnoughStock,
    NotReadBack,
    OrderAlreadyCancelled,
    OrderHasItems,
    OrderNotSaved,
    OrderToCancelNotFound,
    TallyCancelFailed,
    TallyRejected,
    TallyResponseError,
    TallyUnavailableError,
    TooManyLines,
    UnknownProduct,
    UnknownShop,
)
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

_ORDER_NUMBER = re.compile(r"(?:BO)?[\s-]*(\d{1,9})", re.IGNORECASE)  # BO-1001, bo 1001 and 1001 are one order


async def start_order(shop_name: str, tool_context: ToolContext | None = None) -> dict[str, Any]:
    """
    Starts the order of this call for a shop. It saves a draft; nothing is sent to anyone. Calling it again in the same
    call returns the same draft. With another shop it moves the draft to that shop, unless the draft already has items
    (the error "order_has_items"). While the call's order is held for the owner's decision it starts nothing (the
    error "approval_pending"). The other order tools find the draft by themselves.

    "possible_duplicate" is true when the shop already has an order dated today in Tally, or another call started one
    in the last minutes. The draft is saved either way.

    Args:
        shop_name: The shop name exactly as find_shop returned it.

    Returns:
        {"status": "success", "order_id": ..., "shop_name": ..., "already_started": true | false,
        "possible_duplicate": true | false, "orders_today_in_tally": ..., "other_open_orders": ...} or
        {"status": "error", "error_message": ..., "retryable": ...}. "order_id" is internal.
    """
    request_id = str(uuid.uuid4())
    session_id = tool_context.session.id if tool_context is not None else None
    logger.info("request_id: '%s' Tool start_order called (session_id: %s)", request_id, session_id)

    shop_name = shop_name.strip() if isinstance(shop_name, str) else ""
    if not shop_name:
        return {"status": "error", "error_message": "invalid_arguments", "retryable": False}
    caller = caller_from(tool_context)
    if caller is None:
        logger.error("request_id: '%s' start_order: the call has no salesman in its session state", request_id)
        return {"status": "error", "error_message": "no_session", "retryable": False}

    try:
        result = await OrderService(request_id=request_id).start(
            caller.distributor_id, caller.salesman_id, caller.session_id, shop_name
        )
    except UnknownShop:
        # Not an error of ours: the model used a name that find_shop never returned. It must call find_shop.
        return {"status": "error", "error_message": "unknown_shop", "retryable": False}
    except TallyUnavailableError:  # the service has already logged it
        return {"status": "error", "error_message": "tally_unreachable", "retryable": True}
    except TallyResponseError:
        return {"status": "error", "error_message": "tally_error", "retryable": False}
    except OrderHasItems:
        # Not an error of ours: the items were priced for the first shop. He must remove them or finish that order.
        return {"status": "error", "error_message": "order_has_items", "retryable": False}
    except ApprovalPending:
        return {"status": "error", "error_message": "approval_pending", "retryable": False}
    except OrderNotSaved:
        return {"status": "error", "error_message": "order_not_saved", "retryable": True}
    return {"status": "success", **result.model_dump(mode="json")}


async def set_line(item_name: str, packets: int, tool_context: ToolContext | None = None) -> dict[str, Any]:
    """
    Sets how many packets of a product the order has in all: it adds the line, or replaces the quantity when the
    product is already on the order (it never adds to it). The price is the product's Standard Selling Price in Tally
    today, and the line and order totals are computed by code.

    Args:
        item_name: The product name exactly as find_product returned it.
        packets: How many packets the order should have of this product in all, a whole number of at least 1.

    Returns:
        {"status": "success", "item_name": ..., "unit": ..., "packets": ..., "previous_packets": ... | null,
        "unit_price": ..., "line_total": ..., "order_total": ..., "line_count": ...} or
        {"status": "error", "error_message": ..., "retryable": ...}. "previous_packets" is null for a new line. The
        errors: "no_order_started", "unknown_product" (the name did not come from find_product), "no_price" (no selling
        price in Tally today, so the line is not added) and "too_many_lines" (the order is full).
    """
    request_id = str(uuid.uuid4())
    session_id = tool_context.session.id if tool_context is not None else None
    logger.info("request_id: '%s' Tool set_line called (session_id: %s)", request_id, session_id)

    item_name = item_name.strip() if isinstance(item_name, str) else ""
    if not item_name or not isinstance(packets, int) or isinstance(packets, bool) or not 1 <= packets <= MAX_PACKETS:
        return {"status": "error", "error_message": "invalid_arguments", "retryable": False}
    caller = caller_from(tool_context)
    if caller is None:
        logger.error("request_id: '%s' set_line: the call has no salesman in its session state", request_id)
        return {"status": "error", "error_message": "no_session", "retryable": False}

    try:
        result = await OrderService(request_id=request_id).set_line(
            caller.distributor_id, caller.salesman_id, caller.session_id, item_name, packets
        )
    except NoOrderStarted:
        return {"status": "error", "error_message": "no_order_started", "retryable": False}
    except UnknownProduct:
        return {"status": "error", "error_message": "unknown_product", "retryable": False}
    except NoPrice:
        return {"status": "error", "error_message": "no_price", "retryable": False}
    except TooManyLines:
        return {"status": "error", "error_message": "too_many_lines", "retryable": False}
    except TallyUnavailableError:  # the service has already logged it
        return {"status": "error", "error_message": "tally_unreachable", "retryable": True}
    except TallyResponseError:
        return {"status": "error", "error_message": "tally_error", "retryable": False}
    except OrderNotSaved:
        return {"status": "error", "error_message": "order_not_saved", "retryable": True}
    return {"status": "success", **result.model_dump()}


async def get_readback(tool_context: ToolContext | None = None) -> dict[str, Any]:
    """
    Gets the sentence that reads the whole order back to the salesman. The sentence is built by code from the saved
    order (shop, each product with its packets, and the total), so it is always the current order.

    Returns:
        {"status": "success", "readback_text": ..., "order_total": ..., "line_count": ...} or
        {"status": "error", "error_message": ..., "retryable": ...}. The errors: "no_order_started" and
        "order_is_empty" (no items are on the order).
    """
    request_id = str(uuid.uuid4())
    session_id = tool_context.session.id if tool_context is not None else None
    logger.info("request_id: '%s' Tool get_readback called (session_id: %s)", request_id, session_id)

    caller = caller_from(tool_context)
    if caller is None:
        logger.error("request_id: '%s' get_readback: the call has no salesman in its session state", request_id)
        return {"status": "error", "error_message": "no_session", "retryable": False}

    try:
        result = await OrderService(request_id=request_id).read_back(
            caller.distributor_id, caller.salesman_id, caller.session_id
        )
    except NoOrderStarted:
        return {"status": "error", "error_message": "no_order_started", "retryable": False}
    except EmptyOrder:
        return {"status": "error", "error_message": "order_is_empty", "retryable": False}
    except OrderNotSaved:
        return {"status": "error", "error_message": "order_not_saved", "retryable": True}
    return {"status": "success", **result.model_dump()}


async def get_last_order(shop_name: str, tool_context: ToolContext | None = None) -> dict[str, Any]:
    """
    Gets the last live order of a shop from Tally, to copy into the new one. It changes nothing: each product still
    has to be added to the order with set_line, at today's price. Prices and the old order's number are not included.

    Args:
        shop_name: The shop name exactly as find_shop returned it.

    Returns:
        {"status": "success", "order_date": "YYYY-MM-DD", "lines": [{"item_name": ..., "packets": ..., "unit": ...}],
        "skipped_lines": ...} or {"status": "error", "error_message": ..., "retryable": ...}. "skipped_lines" counts
        the products left out because their quantity was not a whole number of packets. The errors: "unknown_shop"
        (the name did not come from find_shop), "no_previous_order" (the shop has no earlier order),
        "tally_unreachable" and "tally_error".
    """
    request_id = str(uuid.uuid4())
    session_id = tool_context.session.id if tool_context is not None else None
    logger.info("request_id: '%s' Tool get_last_order called (session_id: %s)", request_id, session_id)

    shop_name = shop_name.strip() if isinstance(shop_name, str) else ""
    if not shop_name:
        return {"status": "error", "error_message": "invalid_arguments", "retryable": False}

    try:
        result = await LastOrderService(request_id=request_id).get(shop_name)
    except UnknownShop:
        # Not an error of ours: the model used a name that find_shop never returned. It must call find_shop.
        return {"status": "error", "error_message": "unknown_shop", "retryable": False}
    except NoPreviousOrder:
        return {"status": "error", "error_message": "no_previous_order", "retryable": False}
    except TallyUnavailableError:  # the service has already logged it
        return {"status": "error", "error_message": "tally_unreachable", "retryable": True}
    except TallyResponseError:
        return {"status": "error", "error_message": "tally_error", "retryable": False}
    return {"status": "success", **result.model_dump(mode="json")}


async def post_order(tool_context: ToolContext | None = None) -> dict[str, Any]:
    """
    Sends the call's order to Tally as a Sales Order and gives its number. The number is made by code. It sends only
    an order that was read back exactly as it is now, that fits the shop's credit limit, and whose products are all
    still in stock. Called again for an order that is already posted, it returns the same number and sends nothing.

    Returns:
        {"status": "success", "order_number": ..., "order_total": ..., "line_count": ..., "already_posted": true |
        false} or {"status": "error", "error_message": ..., "retryable": ...}. The errors: "no_order_started",
        "order_is_empty", "not_read_back" (the order was not read back as it is now: it was never read back, or it
        changed after), "needs_approval" (it does not fit the credit limit), "approval_pending" (the owner has not
        decided yet), "not_enough_stock", "tally_unreachable"
        (Tally did not answer: the order is kept and is not posted yet; calling again finishes it), "tally_rejected"
        (Tally refused it: the order is closed), "tally_error" and "order_not_saved".
    """
    request_id = str(uuid.uuid4())
    session_id = tool_context.session.id if tool_context is not None else None
    logger.info("request_id: '%s' Tool post_order called (session_id: %s)", request_id, session_id)

    caller = caller_from(tool_context)
    if caller is None:
        logger.error("request_id: '%s' post_order: the call has no salesman in its session state", request_id)
        return {"status": "error", "error_message": "no_session", "retryable": False}

    try:
        result = await OrderService(request_id=request_id).post(
            caller.distributor_id, caller.salesman_id, caller.session_id
        )
    except NoOrderStarted:
        return {"status": "error", "error_message": "no_order_started", "retryable": False}
    except EmptyOrder:
        return {"status": "error", "error_message": "order_is_empty", "retryable": False}
    except NotReadBack:
        return {"status": "error", "error_message": "not_read_back", "retryable": False}
    except NeedsApproval:
        return {"status": "error", "error_message": "needs_approval", "retryable": False}
    except ApprovalPending:
        return {"status": "error", "error_message": "approval_pending", "retryable": False}
    except NotEnoughStock:
        return {"status": "error", "error_message": "not_enough_stock", "retryable": False}
    except (TallyRejected, UnknownShop, UnknownProduct):
        return {"status": "error", "error_message": "tally_rejected", "retryable": False}
    except TallyUnavailableError:  # the service has already logged it
        return {"status": "error", "error_message": "tally_unreachable", "retryable": True}
    except TallyResponseError:
        return {"status": "error", "error_message": "tally_error", "retryable": False}
    except OrderNotSaved:
        return {"status": "error", "error_message": "order_not_saved", "retryable": True}
    return {"status": "success", **result.model_dump()}


async def cancel_order(
    order_number: str | None = None,
    confirmed: bool = False,
    reason: str | None = None,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """
    Cancels an order of this salesman that was posted to Tally, in two steps. Without "confirmed" it cancels nothing:
    it finds the order (the one named, or his most recent posted order) and gives the question that names it. With
    "confirmed" true and the order_number from that question, it cancels the order in Tally. The order is kept in our
    own records and marked reversed; nothing is deleted. It works only for an order of his own, and only after the
    question for that order was given in this call. Whether the order was already invoiced is not checked.

    Args:
        order_number: The order's number, like BO-1001. Leave it out for his most recent posted order; it is required
            when "confirmed" is true.
        confirmed: False to get the question, true to cancel.
        reason: Why he cancels it, in a few words. Only used when "confirmed" is true.

    Returns:
        Without "confirmed": {"status": "success", "order_number": ..., "shop_name": ..., "order_total": ...,
        "cancel_text": ...}. With it: {"status": "success", "order_number": ..., "order_total": ...,
        "already_cancelled": true | false}. Or {"status": "error", "error_message": ..., "retryable": ...}. The errors:
        "order_not_found" (he has no such posted order), "already_cancelled" (asked about an order cancelled before),
        "not_asked" (the question for this order was not given in this call), "tally_cancel_failed" (Tally did not
        cancel it: the order stays as it was), "tally_unreachable", "tally_error" and "order_not_saved".
    """
    request_id = str(uuid.uuid4())
    session_id = tool_context.session.id if tool_context is not None else None
    logger.info("request_id: '%s' Tool cancel_order called (session_id: %s)", request_id, session_id)

    number = _order_number_from(order_number)
    if (order_number not in (None, "") and number is None) or (confirmed is True and number is None):
        return {"status": "error", "error_message": "invalid_arguments", "retryable": False}
    caller = caller_from(tool_context)
    if caller is None:
        logger.error("request_id: '%s' cancel_order: the call has no salesman in its session state", request_id)
        return {"status": "error", "error_message": "no_session", "retryable": False}

    service = CancelOrderService(request_id=request_id)
    try:
        if confirmed is True:
            done = await service.cancel(
                caller.distributor_id,
                caller.salesman_id,
                caller.session_id,
                number,
                reason if isinstance(reason, str) else "",
            )
            return {"status": "success", **done.model_dump()}
        question = await service.ask(caller.distributor_id, caller.salesman_id, caller.session_id, number)
    except OrderToCancelNotFound:
        return {"status": "error", "error_message": "order_not_found", "retryable": False}
    except OrderAlreadyCancelled:
        return {"status": "error", "error_message": "already_cancelled", "retryable": False}
    except CancelNotConfirmed:
        return {"status": "error", "error_message": "not_asked", "retryable": False}
    except TallyCancelFailed:
        return {"status": "error", "error_message": "tally_cancel_failed", "retryable": False}
    except TallyUnavailableError:  # the service has already logged it
        return {"status": "error", "error_message": "tally_unreachable", "retryable": True}
    except TallyResponseError:
        return {"status": "error", "error_message": "tally_error", "retryable": False}
    except OrderNotSaved:
        return {"status": "error", "error_message": "order_not_saved", "retryable": True}
    return {"status": "success", **question.model_dump()}


def _order_number_from(text: Any) -> str | None:
    """'bo-1001', 'BO 1001' or '1001' -> 'BO-1001'; anything that is not an order number of ours -> None."""
    found = _ORDER_NUMBER.fullmatch(text.strip()) if isinstance(text, str) else None
    return f"BO-{int(found.group(1))}" if found else None


async def remove_line(item_name: str, tool_context: ToolContext | None = None) -> dict[str, Any]:
    """
    Takes a product off the order. It does not call Tally.

    Args:
        item_name: The product name exactly as set_line returned it.

    Returns:
        {"status": "success", "item_name": ..., "unit": ..., "removed_packets": ..., "order_total": ...,
        "line_count": ...} or {"status": "error", "error_message": ..., "retryable": ...}. "order_total" and
        "line_count" are what is left. The errors: "no_order_started" and "not_on_order" (that product is not on it).
    """
    request_id = str(uuid.uuid4())
    session_id = tool_context.session.id if tool_context is not None else None
    logger.info("request_id: '%s' Tool remove_line called (session_id: %s)", request_id, session_id)

    item_name = item_name.strip() if isinstance(item_name, str) else ""
    if not item_name:
        return {"status": "error", "error_message": "invalid_arguments", "retryable": False}
    caller = caller_from(tool_context)
    if caller is None:
        logger.error("request_id: '%s' remove_line: the call has no salesman in its session state", request_id)
        return {"status": "error", "error_message": "no_session", "retryable": False}

    try:
        result = await OrderService(request_id=request_id).remove_line(
            caller.distributor_id, caller.salesman_id, caller.session_id, item_name
        )
    except NoOrderStarted:
        return {"status": "error", "error_message": "no_order_started", "retryable": False}
    except LineNotOnOrder:
        return {"status": "error", "error_message": "not_on_order", "retryable": False}
    except OrderNotSaved:
        return {"status": "error", "error_message": "order_not_saved", "retryable": True}
    return {"status": "success", **result.model_dump()}
