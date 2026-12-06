"""
Cloud Tasks integration

Puts one outbox job on a Cloud Tasks queue. The queue calls POST {PUBLIC_BASE_URL}/internal/outbox/dispatch with the
job's id, signed as CLOUD_TASKS_SERVICE_ACCOUNT (an OIDC token, checked by integrations/google_oidc.py).

The task has no name on purpose: a name makes Cloud Tasks refuse the same name for up to a day, and a dead job that is
retried needs a new task. A job that is run twice is harmless (the claim in OutboxRepository lets only one run take it,
and the handler is safe to repeat), and Cloud Tasks itself can deliver a task twice.

The task carries only the outbox id. The phone number and the message stay in our database.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from google.cloud import tasks_v2
from google.protobuf import timestamp_pb2

import config
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

DISPATCH_PATH = "/internal/outbox/dispatch"


class CloudTasksError(Exception):
    """The task could not be created. The cause is logged here; the job is not lost (the worker finds it)."""


class CloudTasksIntegration:
    """Creates the tasks of the outbox queue."""

    def __init__(self, request_id: str, client: Any | None = None):
        """
        Args:
            request_id: Unique request identifier, for the logs
            client: A Cloud Tasks async client (tests pass a fake); by default the real one, made when first needed
        """
        self.request_id = request_id
        self._client = client

    async def enqueue(self, outbox_id: UUID, delay_seconds: float = 0.0) -> None:
        """
        Creates a task that dispatches the job, now or after a delay.

        Raises:
            CloudTasksError: the queue did not accept it
        """
        client = self._client or tasks_v2.CloudTasksAsyncClient()
        self._client = client
        task = self.build_task(outbox_id, delay_seconds)
        parent = client.queue_path(config.GOOGLE_CLOUD_PROJECT, config.CLOUD_TASKS_LOCATION, config.CLOUD_TASKS_QUEUE)
        try:
            await client.create_task(request=tasks_v2.CreateTaskRequest(parent=parent, task=task))
        except Exception as e:
            logger.error(
                "request_id: '%s' The task was not created (outbox_id: %s)",
                self.request_id,
                outbox_id,
                exc_info=safe_exc_info(e),
            )
            raise CloudTasksError from None
        logger.info(
            "request_id: '%s' Outbox task created (outbox_id: %s, delay: %.0f s)",
            self.request_id,
            outbox_id,
            delay_seconds,
        )

    @staticmethod
    def build_task(outbox_id: UUID, delay_seconds: float = 0.0) -> tasks_v2.Task:
        """The task: a POST with the outbox id, signed with an OIDC token whose audience is our own address."""
        task = tasks_v2.Task(
            http_request=tasks_v2.HttpRequest(
                http_method=tasks_v2.HttpMethod.POST,
                url=config.PUBLIC_BASE_URL + DISPATCH_PATH,
                headers={"Content-Type": "application/json"},
                body=json.dumps({"outbox_id": str(outbox_id)}).encode(),
                oidc_token=tasks_v2.OidcToken(
                    service_account_email=config.CLOUD_TASKS_SERVICE_ACCOUNT,
                    audience=config.PUBLIC_BASE_URL,
                ),
            )
        )
        if delay_seconds > 0:
            when = timestamp_pb2.Timestamp()
            when.FromDatetime(datetime.now(UTC) + timedelta(seconds=delay_seconds))
            task.schedule_time = when
        return task
