"""
Catalog tools: the functions the voice agent may call to find a shop or a product.

A tool has no web request, so each call makes its own request_id and the first log line carries the session_id (that
line ties the request_id to the call). The function's name, arguments and docstring are what the model sees: the
docstring is written for the model. A tool returns a plain dict with a "status" ("success" or "error"), the result
fields, and "error_message" and "retryable" on failure; ADK passes it on as the FunctionResponse.

Code decides, the model only says: the decision (accept / ask / retry) and the names come from code, and the names are
Tally's own, to be passed on unchanged. Spoken text is never logged.
"""

import uuid
from typing import Any

from google.adk.tools.tool_context import ToolContext

from schemas.catalog import MatchResult
from services.catalog_service import CatalogService
from utils.errors import TallyResponseError, TallyUnavailableError
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

MAX_SPOKEN_NAME_LENGTH = 100


async def find_shop(spoken_name: str, tool_context: ToolContext | None = None) -> dict[str, Any]:
    """
    Finds the shop the salesman means among the distributor's customers.

    Call this as soon as the salesman says which shop the order is for. Pass only the shop name as he said it, without
    the order. Act on the "decision" in the result:
    - "accept": this is the shop. Use the one name in "candidates" exactly as it is written.
    - "ask": ask the salesman which one he means, reading out the names in "candidates" (best first).
    - "retry": no shop is close to that. Ask him to say the shop name again.

    Args:
        spoken_name: The shop name as the salesman said it, for example "sharma general store".

    Returns:
        {"status": "success", "decision": "accept" | "ask" | "retry", "candidates": [{"name": ..., "score": ...}]}
        or {"status": "error", "error_message": ..., "retryable": ...}.
    """
    return await _find("shop", spoken_name, tool_context)


async def find_product(spoken_name: str, tool_context: ToolContext | None = None) -> dict[str, Any]:
    """
    Finds the product the salesman means among the distributor's products.

    Call this for each item the salesman names. Pass only the product name as he said it (include the size if he said
    it, such as "1 kilo" or "500 gram"), without the quantity. Act on the "decision" in the result:
    - "accept": this is the product. Use the one name in "candidates" exactly as it is written.
    - "ask": ask which one he means, reading out the names in "candidates" (best first), for example the sizes.
    - "retry": no product is close to that. Ask him to say the product name again.
    Each candidate has the "unit" the product is counted in.

    Args:
        spoken_name: The product name as the salesman said it, for example "surf excel 1 kilo".

    Returns:
        {"status": "success", "decision": ..., "candidates": [{"name": ..., "unit": ..., "score": ...}]}
        or {"status": "error", "error_message": ..., "retryable": ...}.
    """
    return await _find("product", spoken_name, tool_context)


async def _find(kind: str, spoken_name: str, tool_context: ToolContext | None) -> dict[str, Any]:
    request_id = str(uuid.uuid4())
    session_id = tool_context.session.id if tool_context is not None else None
    logger.info("request_id: '%s' Tool find_%s called (session_id: %s)", request_id, kind, session_id)

    spoken_name = (spoken_name or "").strip()
    if not spoken_name or len(spoken_name) > MAX_SPOKEN_NAME_LENGTH:
        return {"status": "error", "error_message": "invalid_name", "retryable": False}

    service = CatalogService(request_id=request_id)
    try:
        result: MatchResult = await (service.find_shop if kind == "shop" else service.find_product)(spoken_name)
    except TallyUnavailableError:  # the service has already logged it
        return {"status": "error", "error_message": "tally_unreachable", "retryable": True}
    except TallyResponseError:
        return {"status": "error", "error_message": "tally_error", "retryable": False}
    return {"status": "success", **result.model_dump()}
