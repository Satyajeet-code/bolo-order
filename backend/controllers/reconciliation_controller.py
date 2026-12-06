"""
Reconciliation Controller

The comparison of our orders with Tally. The distribution comes from the login (the admin the route was given), never
from the request.
"""

from schemas.auth import UserResponse
from schemas.reconciliation import ReconciliationReport, ReconciliationStatus
from services.reconciliation_service import ReconciliationService


class ReconciliationController:
    """Orchestrates the reconciliation (route -> ReconciliationController -> ReconciliationService)."""

    def __init__(self, request_id: str, service: ReconciliationService | None = None):
        """
        Args:
            request_id: Unique request identifier
            service: The reconciliation service (tests pass one with their own database and Tally)
        """
        self.request_id = request_id
        self.service = service or ReconciliationService(request_id=request_id)

    async def status(self, admin: UserResponse) -> ReconciliationStatus:
        """The latest comparison of the admin's own distribution, and how the earlier ones went."""
        return await self.service.status(admin.distributor_id)

    async def run(self, admin: UserResponse) -> ReconciliationReport:
        """Compares the admin's orders with Tally now."""
        return await self.service.run(admin.distributor_id)
