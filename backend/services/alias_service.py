"""
Alias Service

The nicknames of a distribution's shops and products. A nickname may only point at a name that Tally holds right now
(checked live), and what is stored is Tally's own spelling of it. Finding a shop or a product by nickname is in
services/catalog_service.py.

Nicknames are the distributor's own words for his shops: never logged (ids and counts only).
"""

from uuid import UUID

import asyncpg

from database import Database, db
from integrations.tally import TallyIntegration
from repository.alias_repository import AliasRepository
from schemas.alias import AddAliasRequest, AliasKind, AliasResponse, AliasTargets
from services.catalog_service import CatalogService
from utils.errors import (
    AliasAlreadyExists,
    AliasNotFound,
    AliasTargetUnknown,
    AliasUnavailable,
)
from utils.helpers import safe_exc_info
from utils.logger import AppLogger
from utils.matching import normalise

logger = AppLogger.get_logger(__file__)

_DATABASE_ERRORS = (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError)  # RuntimeError: the pool is not open


class AliasService:
    """Service for the nicknames (route -> AliasController -> AliasService -> AliasRepository)."""

    def __init__(self, request_id: str, database: Database | None = None, tally: TallyIntegration | None = None):
        """
        Args:
            request_id: Unique request identifier
            database: The database (tests pass their own)
            tally: A Tally integration (tests pass one with a fake transport)
        """
        self.request_id = request_id
        self.database = database or db
        self.catalog = CatalogService(request_id, tally=tally, database=self.database)

    async def list(self, distributor_id: UUID) -> list[AliasResponse]:
        """
        Every nickname of the distribution.

        Raises:
            AliasUnavailable: the database did not answer
        """
        try:
            async with self.database.acquire() as conn:
                rows = await AliasRepository(self.request_id, conn).list_for(distributor_id)
        except _DATABASE_ERRORS as e:
            logger.error("request_id: '%s' Nicknames not read", self.request_id, exc_info=safe_exc_info(e))
            raise AliasUnavailable("The nicknames could not be read") from None
        return [AliasResponse(**dict(row)) for row in rows]

    async def targets(self, kind: AliasKind) -> AliasTargets:
        """
        The names Tally holds for a kind (the admin picks the nickname's target from them).

        Raises:
            TallyUnavailableError: Tally did not answer
            TallyResponseError: Tally's answer could not be read
        """
        names = await (self.catalog.shop_names() if kind == "shop" else self.catalog.product_names())
        return AliasTargets(kind=kind, names=sorted(name for name, _ in names))

    async def add(self, distributor_id: UUID, request: AddAliasRequest) -> AliasResponse:
        """
        Adds a nickname for a shop or a product that Tally holds.

        Raises:
            TallyUnavailableError, TallyResponseError: Tally could not be asked
            AliasTargetUnknown: Tally holds no such shop or product, or the nickname has no letters or digits
            AliasAlreadyExists: the distribution already has this nickname for this kind
            AliasUnavailable: the database did not answer
        """
        key = normalise(request.alias)
        if not key:
            raise AliasTargetUnknown("The nickname has no letters or digits")
        names = await (self.catalog.shop_names() if request.kind == "shop" else self.catalog.product_names())
        exact = {name.casefold(): name for name, _ in names}.get(request.target.strip().casefold())
        if exact is None:
            raise AliasTargetUnknown("Tally holds no such name")

        try:
            async with self.database.acquire() as conn:
                row = await AliasRepository(self.request_id, conn).add(
                    distributor_id, request.kind, request.alias.strip(), key, exact
                )
        except _DATABASE_ERRORS as e:
            logger.error("request_id: '%s' Nickname not saved", self.request_id, exc_info=safe_exc_info(e))
            raise AliasUnavailable("The nickname could not be saved") from None
        if row is None:
            raise AliasAlreadyExists("The nickname exists")
        logger.info("request_id: '%s' Nickname added (id: %s, kind: %s)", self.request_id, row["id"], request.kind)
        return AliasResponse(**dict(row))

    async def delete(self, distributor_id: UUID, alias_id: UUID) -> None:
        """
        Removes a nickname.

        Raises:
            AliasNotFound: the distribution has no nickname with this id
            AliasUnavailable: the database did not answer
        """
        try:
            async with self.database.acquire() as conn:
                deleted = await AliasRepository(self.request_id, conn).delete(distributor_id, alias_id)
        except _DATABASE_ERRORS as e:
            logger.error("request_id: '%s' Nickname not removed", self.request_id, exc_info=safe_exc_info(e))
            raise AliasUnavailable("The nickname could not be removed") from None
        if not deleted:
            raise AliasNotFound("No such nickname")
        logger.info("request_id: '%s' Nickname removed (id: %s)", self.request_id, alias_id)
