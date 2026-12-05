"""
Who is calling, for the tools.

The voice call puts the salesman and his distribution into the ADK session state when it starts
(services/voice_session_service.py). A tool reads them here. They come from the login, never from the model: the model
cannot name another distribution or another salesman.
"""

from dataclasses import dataclass
from uuid import UUID

from google.adk.tools.tool_context import ToolContext

DISTRIBUTOR_ID_KEY = "distributor_id"
SALESMAN_ID_KEY = "salesman_id"


@dataclass(frozen=True)
class Caller:
    """The salesman on the call, and the call itself."""

    distributor_id: UUID
    salesman_id: UUID
    session_id: UUID


def caller_from(tool_context: ToolContext | None) -> Caller | None:
    """The caller of this tool call, or None when the call was not set up with one (a bug, never the model's doing)."""
    if tool_context is None:
        return None
    try:
        return Caller(
            distributor_id=UUID(str(tool_context.state[DISTRIBUTOR_ID_KEY])),
            salesman_id=UUID(str(tool_context.state[SALESMAN_ID_KEY])),
            session_id=UUID(str(tool_context.session.id)),
        )
    except (KeyError, ValueError, AttributeError):
        return None
