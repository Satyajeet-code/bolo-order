from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class OutboxDispatchRequest(BaseModel):
    """The body of a Cloud Tasks call: which outbox job to run. Nothing else travels in the task."""

    outbox_id: UUID


class OutboxDispatchResponse(BaseModel):
    """What happened. Any of these answers 200, so Cloud Tasks does not send the same task again."""

    outcome: Literal["done", "retry", "dead", "skipped"]
