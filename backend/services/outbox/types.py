from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

Target = Literal["tally", "whatsapp"]
Action = Literal["create", "cancel", "confirm"]
OutboxStatus = Literal["pending", "in_progress", "done", "dead"]


@dataclass(frozen=True)
class OutboxRow:
    id: UUID
    distributor_id: UUID
    order_id: UUID
    target: Target
    action: Action
    payload: dict[str, Any]
    status: OutboxStatus
    attempts: int  # attempts already made, including the current one
    max_attempts: int
    created_at: datetime
    last_error: str | None


@dataclass(frozen=True)
class Ok:
    external_id: str | None = None  # e.g. the WhatsApp wamid


@dataclass(frozen=True)
class Retryable:
    error: str
    retry_after_s: float | None = None  # hint, e.g. for 131056 pair-rate limit


@dataclass(frozen=True)
class Permanent:
    error: str


HandlerResult = Ok | Retryable | Permanent
