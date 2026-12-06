"""
Outbox enqueuer: how a job that is due gets started.

With Cloud Tasks set up (config.cloud_tasks_enabled) the job is put on the queue and the queue calls
POST /internal/outbox/dispatch. Without it, or when the queue does not accept the task, the in-app worker is woken
instead, so a job is never left waiting for the queue: the worker would find it on its next look anyway.

The order service and B's dead-letter retry both call `outbox_enqueuer.enqueue(outbox_id)`.
"""

import uuid
from uuid import UUID

import config
from integrations.cloud_tasks import CloudTasksError, CloudTasksIntegration
from services.outbox_worker import OutboxWorker, outbox_worker
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class OutboxEnqueuer:
    """Starts outbox jobs: through Cloud Tasks when it is set up, else through the worker."""

    def __init__(self, worker: OutboxWorker | None = None, tasks: CloudTasksIntegration | None = None):
        """
        Args:
            worker: The worker to wake (the running app's by default)
            tasks: A Cloud Tasks integration (tests pass one with a fake client); by default one per call
        """
        self.worker = worker or outbox_worker
        self.tasks = tasks

    async def enqueue(self, outbox_id: UUID, delay_seconds: float = 0.0) -> None:
        """
        Starts the job now, or after a delay (a job that failed and waits for its next attempt). Never raises: the job
        is in the database and the worker finds it.
        """
        if config.cloud_tasks_enabled():
            tasks = self.tasks or CloudTasksIntegration(request_id=str(uuid.uuid4()))
            try:
                await tasks.enqueue(outbox_id, delay_seconds)
                return
            except CloudTasksError:
                logger.warning("The queue did not take the job, the worker will run it (outbox_id: %s)", outbox_id)
        await self.worker.enqueue(outbox_id)


# The enqueuer of the running app.
outbox_enqueuer = OutboxEnqueuer()
