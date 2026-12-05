"""
Pydantic schemas of the dead-letter queue (the ops page).
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class DeadLetterResponse(BaseModel):
    """One outbox job that failed for good. The job's payload is never included: it can hold a phone number."""

    id: UUID
    outbox_id: UUID
    distributor_id: UUID
    order_id: UUID
    target: str
    action: str
    attempts: int
    final_error: str
    moved_at: datetime
    alerted_at: datetime | None = None
    retried_at: datetime | None = None
    retried_by: UUID | None = None


class RetryResponse(BaseModel):
    """The job is back in the queue. The result of the new attempt shows up in the outbox, not here."""

    status: Literal["requeued"] = "requeued"
    outbox_id: UUID
