"""
Tool Call Repository Module

Database queries for the tool_calls table: the trace of the agent's tool calls. SQL only: no transactions, no logging.
A row is written once and never changed.
"""

from uuid import UUID

from repository.base_repository import BaseRepository


class ToolCallRepository(BaseRepository):
    """Queries for tool_calls."""

    table = "tool_calls"

    async def create(
        self,
        distributor_id: UUID,
        salesman_id: UUID,
        session_id: UUID,
        tool: str,
        status: str,
        error_message: str | None,
        duration_ms: int,
        order_number: str | None,
    ) -> None:
        """Writes one tool call. Arguments and results of the call are never part of it."""
        await self.execute(
            """
            INSERT INTO tool_calls
                (distributor_id, salesman_id, session_id, tool, status, error_message, duration_ms, order_number)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            """,
            distributor_id,
            salesman_id,
            session_id,
            tool,
            status,
            error_message,
            duration_ms,
            order_number,
        )
