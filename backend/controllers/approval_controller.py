"""
Approval Controller

The owner's side of approvals: what is waiting, and his decision. The distribution comes from the login (the admin
the route was given), never from the request.
"""

from uuid import UUID

from schemas.approval import DecideRequest, DecisionResponse, PendingApproval
from schemas.auth import UserResponse
from services.approval_service import ApprovalService


class ApprovalController:
    """Orchestrates the owner's approval workflows (route -> ApprovalController -> ApprovalService)."""

    def __init__(self, request_id: str, service: ApprovalService | None = None):
        """
        Args:
            request_id: Unique request identifier
            service: The approval service (tests pass one with a fake Tally and their own database)
        """
        self.request_id = request_id
        self.service = service or ApprovalService(request_id=request_id)

    async def list_pending(self, admin: UserResponse) -> list[PendingApproval]:
        """The orders of the admin's distribution that wait for his decision."""
        return await self.service.list_pending(admin.distributor_id)

    async def decide(self, admin: UserResponse, approval_id: UUID, body: DecideRequest) -> DecisionResponse:
        """Records the admin's decision on one approval of his own distribution; an approval is posted to Tally."""
        return await self.service.decide(admin.distributor_id, admin.id, approval_id, body.decision == "approve")
