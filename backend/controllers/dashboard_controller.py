"""
Dashboard Controller

The owner's dashboard. The distribution comes from the login (the admin the route was given), never from the request.
"""

from schemas.auth import UserResponse
from schemas.dashboard import Dashboard
from services.dashboard_service import DashboardService


class DashboardController:
    """Orchestrates the dashboard read (route -> DashboardController -> DashboardService)."""

    def __init__(self, request_id: str, service: DashboardService | None = None):
        """
        Args:
            request_id: Unique request identifier
            service: The dashboard service (tests pass one with their own database)
        """
        self.request_id = request_id
        self.service = service or DashboardService(request_id=request_id)

    async def get(self, admin: UserResponse) -> Dashboard:
        """The dashboard of the admin's own distribution."""
        return await self.service.get(admin.distributor_id)
