"""
Tool trace: times every tool call of a voice call and saves it (services/tool_trace_service.py), for the owner's
dashboard (the live trace and the median and p95 of how fast the tools answer).

ADK calls three hooks around every tool call of the agent: before, after, and on an error that was raised. This class
is those hooks for one voice call. They only watch: each returns None, so ADK uses the tool's own answer unchanged.

The write is done in the background, after the tool has answered, so the trace never delays what the salesman hears,
and a failed write never fails the tool (the service logs it and moves on). The call waits for the writes still under
way when it ends (flush).

Kept per call: the tool's name, success or error, the tool's own short error code, the duration, and the order number
when the result has one. Never kept: the arguments or the result of a call.
"""

import asyncio
import re
import time
import uuid
from typing import Any

from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from services.tool_trace_service import ToolTraceService
from tools.session_state import caller_from
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

_ORDER_NUMBER = re.compile(r"BO-\d{1,9}")
MAX_CODE_LENGTH = 60  # the longest tool name or error code that is kept (the table refuses more)


class ToolTrace:
    """
    The tool-call hooks of one voice call.

    Attributes:
        request_id: Unique identifier of the call, for the log lines
        service: Where each call is saved (tests pass a fake)
    """

    FLUSH_SECONDS = 5  # how long the end of a call waits for the writes still under way

    def __init__(self, request_id: str, service: ToolTraceService | None = None):
        """
        Args:
            request_id: Unique request identifier
            service: The trace service (tests pass a fake)
        """
        self.request_id = request_id
        self.service = service or ToolTraceService(request_id)
        self._started: dict[str, float] = {}  # function call id -> when the tool call began
        self._writes: set[asyncio.Task] = set()

    async def before(self, tool: BaseTool, args: dict[str, Any], tool_context: ToolContext) -> None:
        """Starts the clock of this tool call. Returns None: the tool is called as usual."""
        self._started[self._key(tool_context)] = time.perf_counter()

    async def after(self, tool: BaseTool, args: dict[str, Any], tool_context: ToolContext, tool_response: Any) -> None:
        """The tool answered: saves the call. Returns None: the tool's answer is used as it is."""
        result = tool_response if isinstance(tool_response, dict) else {}
        status = "success" if result.get("status") == "success" else "error"
        code = result.get("error_message") if status == "error" else None
        order_number = result.get("order_number")
        self._finish(
            tool,
            tool_context,
            status,
            code if isinstance(code, str) else None,
            order_number if isinstance(order_number, str) and _ORDER_NUMBER.fullmatch(order_number) else None,
        )

    async def on_error(self, tool: BaseTool, args: dict[str, Any], tool_context: ToolContext, error: Exception) -> None:
        """The tool raised: saves the call as an error ('exception': the error's text is never kept). Returns None."""
        self._finish(tool, tool_context, "error", "exception", None)

    async def flush(self) -> None:
        """Waits (briefly) for the writes still under way, so the end of the call does not lose the last rows."""
        if self._writes:
            await asyncio.wait(set(self._writes), timeout=self.FLUSH_SECONDS)

    @staticmethod
    def _key(tool_context: ToolContext) -> str:
        return str(tool_context.function_call_id)

    def _finish(
        self, tool: BaseTool, tool_context: ToolContext, status: str, code: str | None, order_number: str | None
    ) -> None:
        started = self._started.pop(self._key(tool_context), None)
        caller = caller_from(tool_context)
        if started is None or caller is None:  # not traced: no clock, or no salesman to attach the call to
            logger.debug("request_id: '%s' A tool call was left out of the trace", self.request_id)
            return
        duration_ms = max(0, round((time.perf_counter() - started) * 1000))
        write = asyncio.create_task(
            self._write(
                caller.distributor_id,
                caller.salesman_id,
                caller.session_id,
                str(tool.name)[:MAX_CODE_LENGTH],
                status,
                code[:MAX_CODE_LENGTH] if code else None,
                duration_ms,
                order_number,
            ),
            name=f"tool-trace-{uuid.uuid4()}",
        )
        self._writes.add(write)  # a task nobody refers to can be dropped half way
        write.add_done_callback(self._writes.discard)

    async def _write(self, *call: Any) -> None:
        """The background write. Whatever goes wrong is logged here: the trace never fails a tool or the call."""
        try:
            await self.service.record(*call)
        except Exception as e:  # noqa: BLE001 - a watcher must never break what it watches
            logger.error("request_id: '%s' A tool call was not traced", self.request_id, exc_info=safe_exc_info(e))
