"""
Stock tool: the function the voice agent calls to check that a product is available in the quantity wanted.

Same shape as tools/catalog_tools.py: each call makes its own request_id, the first log line carries the session_id,
and the result is a plain dict with a "status". The numbers are computed by code (services/stock_service.py); the model
only says them. Product names and quantities are order contents and are never logged.
"""

import uuid
from typing import Any

from google.adk.tools.tool_context import ToolContext

from services.stock_service import StockService
from utils.errors import TallyResponseError, TallyUnavailableError, UnknownProduct
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

MAX_PACKETS = 100_000


async def check_stock(item_name: str, packets: int, tool_context: ToolContext | None = None) -> dict[str, Any]:
    """
    Checks whether a product is available in the quantity wanted. Available is Tally's closing stock minus the live
    pending orders, computed by code.

    Args:
        item_name: The product name exactly as find_product returned it.
        packets: How many packets he wants, a whole number of at least 1.

    Returns:
        {"status": "success", "item_name": ..., "unit": ..., "requested": ..., "available": ..., "enough": true | false,
        "shortfall": ...} or {"status": "error", "error_message": ..., "retryable": ...}. "shortfall" is how many
        packets are missing (0 when enough). The error "unknown_product" means the name did not come from find_product.
    """
    request_id = str(uuid.uuid4())
    session_id = tool_context.session.id if tool_context is not None else None
    logger.info("request_id: '%s' Tool check_stock called (session_id: %s)", request_id, session_id)

    item_name = (item_name or "").strip()
    if not item_name or not isinstance(packets, int) or isinstance(packets, bool) or not 1 <= packets <= MAX_PACKETS:
        return {"status": "error", "error_message": "invalid_arguments", "retryable": False}

    try:
        result = await StockService(request_id=request_id).check(item_name, packets)
    except UnknownProduct:
        # Not an error of ours: the model used a name that find_product never returned. It must call find_product.
        return {"status": "error", "error_message": "unknown_product", "retryable": False}
    except TallyUnavailableError:  # the service has already logged it
        return {"status": "error", "error_message": "tally_unreachable", "retryable": True}
    except TallyResponseError:
        return {"status": "error", "error_message": "tally_error", "retryable": False}
    return {"status": "success", **result.model_dump()}
