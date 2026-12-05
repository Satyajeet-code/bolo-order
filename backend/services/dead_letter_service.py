"""
Dead-letter queue.

An outbox job that failed for good (a Permanent result, or the last attempt failed) is parked in the dead_letters
table, an alert line is written, and an admin can list the parked jobs and send one again.

The routes call DeadLetterService through DeadLetterController (route -> controller -> service -> repository). A's
outbox dispatcher calls dead_letter() directly, on its own connection and INSIDE its own transaction, in the same
transaction that marks the outbox row 'dead'. So dead_letter() opens no transaction of its own.

The alert: Cloud Logging matches the text DEAD_LETTER (Cloud Run reads plain log lines as text without a severity, so
the alert matches the text, not the level; see docs/setup-alerts.md). That text appears in exactly one log line, the
one written when a dead letter is first recorded, and in nothing else this module logs.

Never logged: the job's payload (it holds a phone number) and the error text (it can echo the same data).
"""

from collections.abc import Awaitable, Callable
from typing import Any, Protocol
from uuid import UUID

import asyncpg

from repository.dead_letter_repository import DeadLetterRepository
from services.outbox.types import OutboxRow
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

DEAD_LETTER_MARKER = "DEAD_LETTER"  # what the Cloud Logging alert matches. Do not put it in any other log line.
MAX_ERROR_LENGTH = 500
MAX_LIST_LIMIT = 500


class DeadLetterNotFound(Exception):
    """There is no dead letter for this outbox job (or it belongs to another distribution)."""


class DeadLetterNotRetryable(Exception):
    """The outbox row could not be put back to 'pending' (it is not dead any more, or it does not exist)."""


class OutboxNotConnected(Exception):
    """A's OutboxRepository is not in the code base yet, so a job cannot be put back in the queue."""


class OutboxResetter(Protocol):
    """The one thing the retry needs from A's OutboxRepository."""

    async def reset_for_retry(self, outbox_id: UUID) -> bool:
        """Sets the outbox row back to 'pending' with 0 attempts. False when there was nothing to reset."""
        ...


class DeadLetterService:
    """
    Service for the dead-letter queue.

    Attributes:
        request_id: Unique identifier for tracking the request across route, controller and service logs
        conn: asyncpg connection (for the dispatcher: its own connection, with its own transaction open)
        dead_letter_repo: Dead-letter repository sharing the same request_id and connection
        outbox_repo: A's OutboxRepository, found on first use (see _get_outbox_repo). Tests put a fake here.
    """

    def __init__(self, request_id: str, conn: asyncpg.Connection):
        """
        Initialize the Dead Letter Service.

        Args:
            request_id: Unique request identifier
            conn: asyncpg connection
        """
        self.request_id = request_id
        self.conn = conn

        # Initialize repositories
        self.dead_letter_repo = DeadLetterRepository(request_id=request_id, conn=conn)
        self.outbox_repo: OutboxResetter | None = None

        logger.debug("request_id: '%s' DeadLetterService initialized", self.request_id)

    async def dead_letter(self, row: OutboxRow, final_error: str) -> None:
        """
        Parks a failed outbox job and raises the alert. Called by A's dispatcher INSIDE A's transaction.

        It does not touch the outbox table: the dispatcher marks the row 'dead' itself, in the same transaction.
        Calling it twice for the same job leaves one row and raises the alert once. A job that was retried and
        failed again is recorded and alerted again.

        Raises:
            Exception: whatever the database raised, after logging it once. The dispatcher's transaction then rolls
                back, the HTTP answer is a 5xx, and Cloud Tasks tries again.
        """
        try:
            recorded = await self.dead_letter_repo.record(row, _short(final_error))
        except Exception as e:
            logger.error(
                "request_id: '%s' Could not record the dead letter (outbox_id: %s)",
                self.request_id,
                row.id,
                exc_info=safe_exc_info(e),
            )
            raise

        if recorded:
            logger.error(
                "request_id: '%s' %s outbox_id: %s order_id: %s target: %s action: %s attempts: %s",
                self.request_id,
                DEAD_LETTER_MARKER,
                row.id,
                row.order_id,
                row.target,
                row.action,
                row.attempts,
            )
        else:
            # No marker in this line: it must not raise a second alert.
            logger.info(
                "request_id: '%s' This job is already parked, no second alert (outbox_id: %s)",
                self.request_id,
                row.id,
            )

    async def list_dead_letters(self, distributor_id: UUID | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """
        The parked jobs, newest first, without their payloads.

        Args:
            distributor_id: Only this distribution's jobs. None means every distribution.
            limit: How many to return, from 1 to MAX_LIST_LIMIT (anything else is cut to that range).
        """
        limit = max(1, min(limit, MAX_LIST_LIMIT))
        try:
            rows = await self.dead_letter_repo.list_recent(distributor_id, limit)
        except Exception as e:
            logger.error("request_id: '%s' Could not list the dead letters", self.request_id, exc_info=safe_exc_info(e))
            raise
        logger.debug("request_id: '%s' Listed %d dead letters", self.request_id, len(rows))
        return [dict(r) for r in rows]

    async def retry_dead_letter(
        self,
        outbox_id: UUID,
        actor_id: UUID,
        enqueue: Callable[[UUID], Awaitable[None]],
        *,
        distributor_id: UUID | None = None,
    ) -> None:
        """
        Sends a parked job again: records who retried it, sets the outbox row back to 'pending' with 0 attempts,
        and asks `enqueue` (A passes its Cloud Tasks function) to schedule it.

        The two database changes are one transaction. `enqueue` runs after it has committed, never inside it: it is
        a call to an outside service. If `enqueue` fails, the changes stay: the outbox row is 'pending' but has no
        task, which A's dispatcher loop has to pick up (see the PR notes). The error is logged and raised.

        Args:
            outbox_id: The job to retry.
            actor_id: The admin who asked for it.
            enqueue: Schedules the job. Called once, with the outbox id.
            distributor_id: When given, only a dead letter of this distribution can be retried (the routes always
                pass the signed-in admin's distribution, so one distribution cannot retry another's jobs).

        Raises:
            DeadLetterNotFound: no such dead letter.
            DeadLetterNotRetryable: the outbox row could not be reset. Nothing was changed.
            OutboxNotConnected: A's OutboxRepository does not exist yet. Nothing was changed.
        """
        outbox_repo = self._get_outbox_repo()

        try:
            async with self.conn.transaction():
                if not await self.dead_letter_repo.mark_retried(outbox_id, actor_id, distributor_id):
                    raise DeadLetterNotFound
                if not await outbox_repo.reset_for_retry(outbox_id):
                    raise DeadLetterNotRetryable
        except (DeadLetterNotFound, DeadLetterNotRetryable) as e:
            logger.warning(
                "request_id: '%s' Retry refused: %s (outbox_id: %s)", self.request_id, type(e).__name__, outbox_id
            )
            raise
        except Exception as e:
            logger.error(
                "request_id: '%s' Could not reset the job for a retry (outbox_id: %s)",
                self.request_id,
                outbox_id,
                exc_info=safe_exc_info(e),
            )
            raise

        logger.info(
            "request_id: '%s' Job reset for a retry by user %s (outbox_id: %s)", self.request_id, actor_id, outbox_id
        )
        try:
            await enqueue(outbox_id)
        except Exception as e:
            logger.error(
                "request_id: '%s' The job was reset but could not be scheduled; it waits as pending (outbox_id: %s)",
                self.request_id,
                outbox_id,
                exc_info=safe_exc_info(e),
            )
            raise

    def _get_outbox_repo(self) -> OutboxResetter:
        """
        A's OutboxRepository, built on first use. It is imported here, not at the top of the file, because it is
        not in the code base yet: until it is, dead_letter() and the listing still work and only the retry says so.
        """
        if self.outbox_repo is None:
            try:
                from repository.outbox_repository import OutboxRepository
            except ImportError:
                raise OutboxNotConnected("repository.outbox_repository does not exist yet") from None
            self.outbox_repo = OutboxRepository(request_id=self.request_id, conn=self.conn)
        return self.outbox_repo


def _short(text: str) -> str:
    """The error text, cut so one very long message cannot fill the table."""
    return text if len(text) <= MAX_ERROR_LENGTH else text[: MAX_ERROR_LENGTH - 3] + "..."
