"""
Internal Routes

POST /internal/outbox/dispatch   Cloud Tasks runs one outbox job (the WhatsApp confirmation) through this address.

Not for browsers. The service is public, so the only guard is the OIDC token of the queue's service account in the
Authorization header: anything else is refused before the body is looked at. Every answer except a refusal or a database
outage is 200, because Cloud Tasks sends a task again for any other status.
"""

import uuid

from fastapi import APIRouter, Header, HTTPException, status

from controllers.outbox_task_controller import OutboxTaskController
from schemas.outbox import OutboxDispatchRequest, OutboxDispatchResponse
from services.outbox_dispatch_service import OutboxUnavailable
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

router = APIRouter(prefix="/internal", tags=["Internal"])


@router.post("/outbox/dispatch", response_model=OutboxDispatchResponse)
async def dispatch_outbox_job(body: OutboxDispatchRequest, authorization: str | None = Header(default=None)):
    """Runs the outbox job named in the task."""
    request_id = str(uuid.uuid4())  # not called by our web app: this route makes its own request id
    controller = OutboxTaskController(request_id=request_id)
    if not await controller.is_cloud_tasks(authorization):
        logger.warning("request_id: '%s' POST /internal/outbox/dispatch refused", request_id)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not allowed.")
    try:
        result = await controller.dispatch(body.outbox_id)
    except OutboxUnavailable:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="The database did not answer."
        ) from None
    return OutboxDispatchResponse(outcome=result.outcome)
