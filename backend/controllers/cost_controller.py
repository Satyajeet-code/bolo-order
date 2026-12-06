"""
Cost Controller

The cost math. The distribution comes from the login (the admin the route was given), never from the request.
"""

from schemas.auth import UserResponse
from schemas.cost import CostReport
from services.cost_service import CostService


class CostController:
    """Orchestrates the cost math (route -> CostController -> CostService)."""

    def __init__(self, request_id: str, service: CostService | None = None):
        """
        Args:
            request_id: Unique request identifier
            service: The cost service (tests pass one with their own database)
        """
        self.request_id = request_id
        self.service = service or CostService(request_id=request_id)

    async def get(self, admin: UserResponse) -> CostReport:
        """The cost report of the admin's own distribution."""
        return await self.service.get(admin.distributor_id)
