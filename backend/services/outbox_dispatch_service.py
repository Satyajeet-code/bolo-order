"""
Outbox dispatch: runs one outbox job.

The three steps, and what each one holds:
  1. CLAIM    a short transaction: the job becomes 'in_progress' and its attempt count goes up. Only one caller can win.
  2. HANDLE   the handler of the job's target and action runs (for example B's WhatsApp sender). No database
              connection is held while it talks to an outside service.
  3. SETTLE   a short transaction records the result:
                Ok         -> 'done'
                Retryable  -> 'pending' again after a backoff, or 'dead' when this was the last attempt
                Permanent  -> 'dead'
              'dead' and the dead-letter record are written in ONE transaction (B's DeadLetterService.dead_letter runs
              on the same connection), so a dead job is never missing from the dead-letter list.

A crash between the steps is safe: a claimed job whose process died keeps 'in_progress' and is taken again after the
lease. The handler must therefore be safe to run twice for the same job (B's WhatsApp handler is: it checks
whatsapp_messages first).

Never logged: the payload (a phone number) and the handler's error text (it can repeat the same data).
"""

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

import asyncpg

import config
from database import Database, db
from repository.outbox_repository import OutboxRepository
from services.dead_letter_service import DeadLetterService
from services.outbox import registry
from services.outbox.types import HandlerResult, Ok, OutboxRow, Permanent, Retryable
from utils.circuit_breaker import CircuitOpen
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

MAX_ERROR_LENGTH = 200
MIN_BACKOFF_SECONDS = 2.0  # the wait after the first failure; it doubles with every attempt
MAX_BACKOFF_SECONDS = 120.0
MAX_RETRY_AFTER_SECONDS = 300.0  # the longest wait a handler's own hint can ask for

DispatchOutcome = Literal["done", "retry", "dead", "skipped"]


@dataclass(frozen=True)
class DispatchResult:
    """What happened to the job. 'skipped': somebody else has it, it is not due, or it is finished."""

    outcome: DispatchOutcome
    retry_in_seconds: float | None = None


class OutboxDispatchService:
    """Runs one outbox job through its handler. Background code: it borrows connections for short steps only."""

    def __init__(
        self,
        request_id: str,
        database: Database | None = None,
        find_handler: Callable[[str, str], registry.Handler] | None = None,
    ):
        """
        Args:
            request_id: Unique identifier of this run, for the logs (a worker job makes its own)
            database: The database (tests pass one connected to a test database)
            find_handler: Finds the handler of a target and action (tests pass their own)
        """
        self.request_id = request_id
        self.database = database or db
        self.find_handler = find_handler or registry.get_handler

    async def dispatch(self, outbox_id: UUID) -> DispatchResult:
        """
        Runs the next attempt of the job, if it can be taken. A failure of the job itself is a result, not an error.

        Raises:
            OutboxUnavailable: the database did not answer (the job keeps its state and is taken again later)
        """
        row = await self._claim(outbox_id)
        if row is None:
            return DispatchResult("skipped")
        # The first line of a worker job: it ties this request id to the outbox row.
        logger.info(
            "request_id: '%s' Outbox job started (outbox_id: %s, target: %s, action: %s, attempt: %d of %d)",
            self.request_id,
            row.id,
            row.target,
            row.action,
            row.attempts,
            row.max_attempts,
        )
        if row.attempts > row.max_attempts:  # the last attempt began and the process died: the job is not run again
            return await self._settle(row, Permanent("gave_up_after_crash"))
        return await self._settle(row, await self._handle(row))

    # ------------------------------------------------------------------ steps

    async def _claim(self, outbox_id: UUID) -> OutboxRow | None:
        try:
            async with self.database.acquire() as conn, conn.transaction():
                record = await OutboxRepository(self.request_id, conn).claim(outbox_id, config.OUTBOX_LEASE_SECONDS)
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error(
                "request_id: '%s' The job was not claimed (outbox_id: %s)",
                self.request_id,
                outbox_id,
                exc_info=safe_exc_info(e),
            )
            raise OutboxUnavailable from None
        return None if record is None else self._row_of(record)

    async def _handle(self, row: OutboxRow) -> HandlerResult:
        """Runs the handler. Whatever goes wrong inside it is a result, never an exception."""
        try:
            handler = self.find_handler(row.target, row.action)
        except KeyError:
            logger.error("request_id: '%s' No handler for this job (outbox_id: %s)", self.request_id, row.id)
            return Permanent("no_handler")
        try:
            return await asyncio.wait_for(handler(row, self.request_id), timeout=config.OUTBOX_HANDLER_TIMEOUT_SECONDS)
        except CircuitOpen:
            logger.warning("request_id: '%s' The circuit is open (outbox_id: %s)", self.request_id, row.id)
            return Retryable("circuit_open")
        except TimeoutError:
            logger.error("request_id: '%s' The handler took too long (outbox_id: %s)", self.request_id, row.id)
            return Retryable("handler_timeout")
        except Exception as e:
            logger.error(
                "request_id: '%s' The handler raised (outbox_id: %s)",
                self.request_id,
                row.id,
                exc_info=safe_exc_info(e),
            )
            return Retryable(f"handler_error_{type(e).__name__}")

    async def _settle(self, row: OutboxRow, result: HandlerResult) -> DispatchResult:
        """Writes down what the handler answered."""
        try:
            async with self.database.acquire() as conn, conn.transaction():
                repo = OutboxRepository(self.request_id, conn)
                if isinstance(result, Ok):
                    await repo.mark_done(row.id, result.external_id)
                    outcome = DispatchResult("done")
                elif isinstance(result, Retryable) and row.attempts < row.max_attempts:
                    delay = self._delay_after(row.attempts, result.retry_after_s)
                    await repo.mark_retry(row.id, _short(result.error), delay)
                    outcome = DispatchResult("retry", retry_in_seconds=delay)
                else:
                    error = _short(result.error)  # Permanent, or Retryable on the last attempt
                    await repo.mark_dead(row.id, error)
                    await DeadLetterService(self.request_id, conn).dead_letter(row, error)
                    outcome = DispatchResult("dead")
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            # The row stays 'in_progress'. It is taken again after the lease, and the handler is safe to run twice.
            logger.error(
                "request_id: '%s' The result was not saved (outbox_id: %s)",
                self.request_id,
                row.id,
                exc_info=safe_exc_info(e),
            )
            raise OutboxUnavailable from None
        logger.info(
            "request_id: '%s' Outbox job settled: %s (outbox_id: %s, attempt: %d of %d)",
            self.request_id,
            outcome.outcome,
            row.id,
            row.attempts,
            row.max_attempts,
        )
        return outcome

    # ---------------------------------------------------------------- helpers

    @staticmethod
    def _delay_after(attempts: int, hint: float | None) -> float:
        """How long to wait before the next attempt: the handler's own hint, else 2 s, 4 s, 8 s ... up to 2 minutes."""
        if hint is not None:
            return min(max(float(hint), 0.0), MAX_RETRY_AFTER_SECONDS)
        return min(MIN_BACKOFF_SECONDS * 2 ** max(attempts - 1, 0), MAX_BACKOFF_SECONDS)

    @staticmethod
    def _row_of(record: Any) -> OutboxRow:
        payload = record["payload"]
        return OutboxRow(
            id=record["id"],
            distributor_id=record["distributor_id"],
            order_id=record["order_id"],
            target=record["target"],
            action=record["action"],
            payload=payload if isinstance(payload, dict) else json.loads(payload),
            status=record["status"],
            attempts=record["attempts"],
            max_attempts=record["max_attempts"],
            created_at=record["created_at"],
            last_error=record["last_error"],
        )


class OutboxUnavailable(Exception):
    """The database did not answer. The job keeps its state: it is taken again later."""


def _short(error: str) -> str:
    return (error or "unknown")[:MAX_ERROR_LENGTH]
