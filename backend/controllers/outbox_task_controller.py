"""
Outbox task controller: what happens when Cloud Tasks calls the dispatch route.
"""

from uuid import UUID

from integrations.google_oidc import GoogleOidcVerifier
from services.outbox_dispatch_service import DispatchResult, OutboxDispatchService
from services.outbox_enqueuer import OutboxEnqueuer, outbox_enqueuer
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class OutboxTaskController:
    """Checks who is calling, runs the job, and plans its next attempt when it failed but may be tried again."""

    def __init__(
        self,
        request_id: str,
        verifier: GoogleOidcVerifier | None = None,
        dispatcher: OutboxDispatchService | None = None,
        enqueuer: OutboxEnqueuer | None = None,
    ):
        """
        Args:
            request_id: Unique identifier of this call, for the logs
            verifier: Checks the token (tests pass one that answers yes or no)
            dispatcher: Runs the job (tests pass one with a fake handler)
            enqueuer: Starts the next attempt of a job that failed (tests pass one with a fake queue)
        """
        self.request_id = request_id
        self.verifier = verifier or GoogleOidcVerifier(request_id)
        self.dispatcher = dispatcher or OutboxDispatchService(request_id)
        self.enqueuer = enqueuer or outbox_enqueuer

    async def is_cloud_tasks(self, authorization: str | None) -> bool:
        """True when the Authorization header is the signed token of our queue's service account."""
        return await self.verifier.verify(authorization)

    async def dispatch(self, outbox_id: UUID) -> DispatchResult:
        """
        Runs the job once. A failure that may be tried again is put back on the queue for its backoff time: the answer
        to Cloud Tasks stays 200, because the retry is ours (a row of the outbox table with its own attempt count).

        Raises:
            OutboxUnavailable: the database did not answer (the route answers 503 and Cloud Tasks calls again)
        """
        result = await self.dispatcher.dispatch(outbox_id)
        if result.outcome == "retry":
            await self.enqueuer.enqueue(outbox_id, result.retry_in_seconds or 0.0)
        return result
