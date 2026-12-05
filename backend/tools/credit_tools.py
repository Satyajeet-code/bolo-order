"""
Credit tool: the function the voice agent calls to see how much credit a shop has left.

Same shape as tools/stock_tools.py: each call makes its own request_id, the first log line carries the session_id, and
the result is a plain dict with a "status". The numbers are computed by code (services/credit_service.py); the model
only says them. Shop names and amounts are order contents and are never logged.
"""

import uuid
from typing import Any

from google.adk.tools.tool_context import ToolContext

from services.credit_service import CreditService
from tools.session_state import caller_from
from utils.errors import TallyResponseError, TallyUnavailableError, UnknownShop
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


async def check_credit(shop_name: str, tool_context: ToolContext | None = None) -> dict[str, Any]:
    """
    Checks a shop's credit now: what it owes (its Tally balance plus its pending orders) against its credit limit.
    When this call's order is for the same shop and has items, it also says whether that order fits. All computed by
    code.

    Args:
        shop_name: The shop name exactly as find_shop returned it.

    Returns:
        {"status": "success", "shop_name": ..., "credit_limit": ... | null, "balance_due": ..., "pending_orders_value":
        ..., "used": ..., "room_left": ... | null, "over_limit": true | false, "order_total": ... | null,
        "order_fits": true | false | null, "room_after_order": ... | null} or
        {"status": "error", "error_message": ..., "retryable": ...}. "credit_limit" null means the shop has no limit.
        "over_limit" is true when the shop already owes more than its limit. "order_total", "order_fits" and
        "room_after_order" are null when this call has no order with items for this shop. The error "unknown_shop" means
        the name did not come from find_shop.
    """
    request_id = str(uuid.uuid4())
    session_id = tool_context.session.id if tool_context is not None else None
    logger.info("request_id: '%s' Tool check_credit called (session_id: %s)", request_id, session_id)

    shop_name = shop_name.strip() if isinstance(shop_name, str) else ""
    if not shop_name:
        return {"status": "error", "error_message": "invalid_arguments", "retryable": False}

    # Who is calling picks the draft order whose total is checked. Without a salesman in the state (a bug, never the
    # model's doing) the shop is still checked, just without an order.
    caller = caller_from(tool_context)
    who = (caller.distributor_id, caller.salesman_id, caller.session_id) if caller is not None else ()

    try:
        result = await CreditService(request_id=request_id).check(shop_name, *who)
    except UnknownShop:
        # Not an error of ours: the model used a name that find_shop never returned. It must call find_shop.
        return {"status": "error", "error_message": "unknown_shop", "retryable": False}
    except TallyUnavailableError:  # the service has already logged it
        return {"status": "error", "error_message": "tally_unreachable", "retryable": True}
    except TallyResponseError:
        return {"status": "error", "error_message": "tally_error", "retryable": False}
    return {"status": "success", **result.model_dump()}
