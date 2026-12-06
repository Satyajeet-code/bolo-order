"""
Tool Trace Service

Writes one row to the trace of the agent's tool calls (tool_calls). The trace only ever watches: a failed write is
logged and swallowed, so it can never make a tool, an order or a call fail.

What is kept: the tool's name, success or error, our own short error code, the duration, and the order number when the
call was about a posted order. What is never kept: the arguments or the result of a call (shop names, products,
quantities, the spoken text).
"""

from uuid import UUID

import asyncpg

from database import Database, db
from repository.tool_call_repository import ToolCallRepository
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class ToolTraceService:
    """
    Service for the tool-call trace (tool trace hook -> ToolTraceService -> ToolCallRepository).

    Attributes:
        request_id: Unique identifier for tracking the call across log lines
        database: Where the connection is borrowed from (tests pass their own)
    """

    def __init__(self, request_id: str, database: Database | None = None):
        """
        Args:
            request_id: Unique request identifier
            database: The database (tests pass one connected to a test database)
        """
        self.request_id = request_id
        self.database = database or db

    async def record(
        self,
        distributor_id: UUID,
        salesman_id: UUID,
        session_id: UUID,
        tool: str,
        status: str,
        error_message: str | None,
        duration_ms: int,
        order_number: str | None,
    ) -> bool:
        """
        Saves one tool call. Returns True when it was saved and False when it was not (the database did not answer);
        it never raises.
        """
        try:
            async with self.database.acquire() as conn:
                await ToolCallRepository(self.request_id, conn).create(
                    distributor_id, salesman_id, session_id, tool, status, error_message, duration_ms, order_number
                )
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' A tool call was not traced", self.request_id, exc_info=safe_exc_info(e))
            return False
        logger.debug("request_id: '%s' Tool call traced (tool: %s, status: %s)", self.request_id, tool, status)
        return True
