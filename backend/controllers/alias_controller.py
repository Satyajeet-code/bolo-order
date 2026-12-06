"""
Alias Controller

The nicknames of shops and products. The distribution comes from the login (the admin the route was given), never from
the request.
"""

from uuid import UUID

from schemas.alias import AddAliasRequest, AliasKind, AliasResponse, AliasTargets
from schemas.auth import UserResponse
from services.alias_service import AliasService


class AliasController:
    """Orchestrates the nicknames (route -> AliasController -> AliasService)."""

    def __init__(self, request_id: str, service: AliasService | None = None):
        """
        Args:
            request_id: Unique request identifier
            service: The alias service (tests pass one with their own database and Tally)
        """
        self.request_id = request_id
        self.service = service or AliasService(request_id=request_id)

    async def list(self, admin: UserResponse) -> list[AliasResponse]:
        """The admin's nicknames."""
        return await self.service.list(admin.distributor_id)

    async def targets(self, kind: AliasKind) -> AliasTargets:
        """The names Tally holds for a kind."""
        return await self.service.targets(kind)

    async def add(self, admin: UserResponse, request: AddAliasRequest) -> AliasResponse:
        """Adds a nickname to the admin's distribution."""
        return await self.service.add(admin.distributor_id, request)

    async def delete(self, admin: UserResponse, alias_id: UUID) -> None:
        """Removes a nickname of the admin's distribution."""
        await self.service.delete(admin.distributor_id, alias_id)
