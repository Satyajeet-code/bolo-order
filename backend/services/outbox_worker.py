"""
The outbox worker: a loop inside the app that finds the jobs that are due and runs them one after another.

This is the local stand-in for Cloud Tasks (docs/PLAN.md 6.5): the same handler contract, the same retries, but the
queue is the outbox table itself. It is enough for one Cloud Run instance too, and it picks up what a lost "enqueue"
leaves behind: a job that was written but never nudged is found by the next poll.

`enqueue(outbox_id)` only wakes the loop, so a new job does not wait for the next poll. B's dead-letter retry is given
this function. Several workers (several instances) are safe: the claim in OutboxRepository lets only one take a job.
"""

import asyncio
import uuid
from uuid import UUID

import asyncpg

import config
from database import Database, db
from repository.outbox_repository import OutboxRepository
from services.outbox_dispatch_service import OutboxDispatchService, OutboxUnavailable
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

BATCH_SIZE = 10  # jobs taken from the table in one look


class OutboxWorker:
    """The loop. start() when the app starts, stop() when it stops."""

    def __init__(self, database: Database | None = None, poll_seconds: float | None = None):
        self.database = database or db
        if poll_seconds is None:  # with Cloud Tasks the worker is only the safety net: it looks less often
            poll_seconds = config.OUTBOX_SWEEP_SECONDS if config.cloud_tasks_enabled() else config.OUTBOX_POLL_SECONDS
        self.poll_seconds = float(poll_seconds)
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._failing = False  # the last look failed: the error is logged once, not on every poll

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        """Starts the loop (it needs the running event loop, so call it from the app's startup)."""
        if self.running:
            return
        self._task = asyncio.create_task(self._loop(), name="outbox-worker")
        logger.info("Outbox worker started (poll every %.1f s)", self.poll_seconds)

    async def stop(self) -> None:
        """Stops the loop. A running job is cancelled: it stays 'in_progress' and is taken again after the lease."""
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        logger.info("Outbox worker stopped")

    async def enqueue(self, outbox_id: UUID) -> None:
        """Wakes the loop for a job that is due now. (The loop finds the job itself: only the wait is shortened.)"""
        self._wake.set()

    async def run_once(self) -> int:
        """Runs every job that is due now, once. Returns how many were taken. The loop calls this; tests do too."""
        async with self.database.acquire() as conn:
            due = await OutboxRepository("outbox-worker", conn).list_due(config.OUTBOX_LEASE_SECONDS, BATCH_SIZE)
        taken = 0
        for outbox_id in due:
            request_id = str(uuid.uuid4())  # a worker job makes its own request id
            try:
                result = await OutboxDispatchService(request_id, database=self.database).dispatch(outbox_id)
            except OutboxUnavailable:
                continue  # already logged; the job keeps its state
            if result.outcome != "skipped":
                taken += 1
        return taken

    async def _loop(self) -> None:
        while True:
            try:
                await self.run_once()
                self._failing = False
            except asyncio.CancelledError:
                raise
            except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: pool not open
                if not self._failing:
                    logger.error("The outbox worker could not look for jobs", exc_info=safe_exc_info(e))
                self._failing = True
            except Exception as e:  # a bug must not stop the loop: every other job would wait forever
                logger.error("The outbox worker failed", exc_info=safe_exc_info(e))
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.poll_seconds)
            except TimeoutError:
                pass
            self._wake.clear()


# The worker of the running app (main.py starts and stops it; the order service and the dead-letter retry nudge it).
outbox_worker = OutboxWorker()
