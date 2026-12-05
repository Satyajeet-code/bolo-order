"""
Approval tool: the function the voice agent calls when the order does not fit the shop's credit limit.

It holds the order for the owner and waits for his decision, which can take minutes. So the tool is declared
NON_BLOCKING and its result is delivered when the agent is idle (ADK reads `behavior` and `response_scheduling` from
the tool): the agent says that the owner was asked, the salesman can go on talking, and the decision is announced
when it arrives. The agent never decides anything: the owner decides, on his own page.

Same shape as the other tools: each call makes its own request_id, the first log line carries the session_id, and the
result is a plain dict with a "status". Who is calling comes from the call's session state, never from the model.
"""

import uuid
from typing import Any

from google.adk.tools import FunctionTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from services.approval_service import ApprovalService
from tools.session_state import caller_from
from utils.errors import (
    ApprovalNotNeeded,
    EmptyOrder,
    NoOrderStarted,
    NotReadBack,
    OrderNotSaved,
    TallyResponseError,
    TallyUnavailableError,
    UnknownShop,
)
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


async def request_approval(tool_context: ToolContext | None = None) -> dict[str, Any]:
    """
    Asks the owner to approve this call's order, which does not fit the shop's credit limit, and waits for his
    decision (at most 10 minutes). Only the owner can decide, on his own page. While it waits the order cannot be
    changed. When the owner approves, the order is sent to Tally by code. Asked again, it waits on the same request.

    Returns:
        {"status": "success", "decision": "approved" | "rejected" | "expired", "order_number": ... | null,
        "posted": true | false} or {"status": "error", "error_message": ..., "retryable": ...}. "decision" approved
        with "posted" true: the order is in Tally under "order_number"; with "posted" false it is approved and still
        being sent. "rejected": the owner said no, and the order is a draft again. "expired": nobody decided in time,
        and the order is a draft again. The errors: "no_order_started", "order_is_empty", "not_read_back" (the order was
        not read back as it is now), "approval_not_needed" (the order fits the credit limit), "unknown_shop",
        "tally_unreachable", "tally_error" and "order_not_saved".
    """
    request_id = str(uuid.uuid4())
    session_id = tool_context.session.id if tool_context is not None else None
    logger.info("request_id: '%s' Tool request_approval called (session_id: %s)", request_id, session_id)

    caller = caller_from(tool_context)
    if caller is None:
        logger.error("request_id: '%s' request_approval: the call has no salesman in its session state", request_id)
        return {"status": "error", "error_message": "no_session", "retryable": False}

    service = ApprovalService(request_id=request_id)
    try:
        requested = await service.request(caller.distributor_id, caller.salesman_id, caller.session_id)
        outcome = await service.wait(caller.distributor_id, requested.approval_id)
    except NoOrderStarted:
        return {"status": "error", "error_message": "no_order_started", "retryable": False}
    except EmptyOrder:
        return {"status": "error", "error_message": "order_is_empty", "retryable": False}
    except NotReadBack:
        return {"status": "error", "error_message": "not_read_back", "retryable": False}
    except ApprovalNotNeeded:
        return {"status": "error", "error_message": "approval_not_needed", "retryable": False}
    except UnknownShop:
        return {"status": "error", "error_message": "unknown_shop", "retryable": False}
    except TallyUnavailableError:  # the service has already logged it
        return {"status": "error", "error_message": "tally_unreachable", "retryable": True}
    except TallyResponseError:
        return {"status": "error", "error_message": "tally_error", "retryable": False}
    except OrderNotSaved:
        return {"status": "error", "error_message": "order_not_saved", "retryable": True}
    return {"status": "success", **outcome.model_dump()}


def _non_blocking(function) -> FunctionTool:
    """The function as an ADK tool that runs in the background and answers when the agent is idle."""
    tool = FunctionTool(function)
    tool.behavior = types.Behavior.NON_BLOCKING
    tool.response_scheduling = types.FunctionResponseScheduling.WHEN_IDLE
    return tool


# What the voice agent is given (the function above stays callable on its own, for the tests).
request_approval_tool = _non_blocking(request_approval)
