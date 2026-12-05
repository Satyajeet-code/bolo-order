"""
Approval Routes (admin only)

GET  /api/approvals                    the orders waiting for the owner's decision
POST /api/approvals/{id}/decide        approve (the order is sent to Tally) or reject
"""

from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, status

from controllers.approval_controller import ApprovalController
from dependencies import require_admin
from schemas.approval import DecideRequest, DecisionResponse, PendingApproval
from schemas.auth import UserResponse
from utils.errors import ApprovalAlreadyDecided, ApprovalNotFound
from utils.helpers import request_id_from_header, safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

router = APIRouter(prefix="/api/approvals", tags=["Approvals"])


@router.get("", response_model=list[PendingApproval])
async def list_approvals(
    admin: UserResponse = Depends(require_admin),
    x_request_id: str | None = Header(default=None),
):
    """The orders of the admin's distribution that wait for his decision."""
    request_id = request_id_from_header(x_request_id)
    try:
        return await ApprovalController(request_id=request_id).list_pending(admin)
    except Exception as e:
        logger.error("request_id: '%s' Error in GET /api/approvals", request_id, exc_info=safe_exc_info(e))
        raise HTTPException(status_code=500, detail="Could not load the orders waiting for approval.") from None


@router.post("/{approval_id}/decide", response_model=DecisionResponse)
async def decide(
    approval_id: UUID,
    body: DecideRequest,
    admin: UserResponse = Depends(require_admin),
    x_request_id: str | None = Header(default=None),
):
    """Approve or reject. Approving sends the order to Tally; pressing Approve again retries a send that failed."""
    request_id = request_id_from_header(x_request_id)
    try:
        return await ApprovalController(request_id=request_id).decide(admin, approval_id, body)
    except ApprovalNotFound:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This approval was not found.") from None
    except ApprovalAlreadyDecided:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="This approval was already decided or has expired."
        ) from None
    except Exception as e:
        logger.error("request_id: '%s' Error in POST /api/approvals/decide", request_id, exc_info=safe_exc_info(e))
        raise HTTPException(status_code=500, detail="Could not save the decision. Please try again.") from None
