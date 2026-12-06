"""
Alias Routes (admin only)

GET     /api/aliases                  the distribution's nicknames
GET     /api/aliases/targets?kind=    the shops or products Tally holds (to pick a nickname's target from)
POST    /api/aliases                  add a nickname for a shop or a product that Tally holds
DELETE  /api/aliases/{id}             remove a nickname
"""

from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status

from controllers.alias_controller import AliasController
from dependencies import require_admin
from schemas.alias import AddAliasRequest, AliasKind, AliasResponse, AliasTargets
from schemas.auth import UserResponse
from utils.errors import (
    AliasAlreadyExists,
    AliasNotFound,
    AliasTargetUnknown,
    AliasUnavailable,
    TallyResponseError,
    TallyUnavailableError,
)
from utils.helpers import request_id_from_header, safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

router = APIRouter(prefix="/api/aliases", tags=["Aliases"])

_TALLY_DOWN = "Tally cannot be reached right now. Check that TallyPrime and the connector are running."
_DATABASE_DOWN = "The nicknames are not available right now."


@router.get("", response_model=list[AliasResponse])
async def list_aliases(
    admin: UserResponse = Depends(require_admin),
    x_request_id: str | None = Header(default=None),
):
    """The admin's nicknames."""
    request_id = request_id_from_header(x_request_id)
    try:
        return await AliasController(request_id=request_id).list(admin)
    except AliasUnavailable:  # the service has already logged it
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_DATABASE_DOWN) from None
    except Exception as e:
        logger.error("request_id: '%s' Error in GET /api/aliases", request_id, exc_info=safe_exc_info(e))
        raise HTTPException(status_code=500, detail="Could not load the nicknames.") from None


@router.get("/targets", response_model=AliasTargets)
async def alias_targets(
    kind: AliasKind,
    admin: UserResponse = Depends(require_admin),
    x_request_id: str | None = Header(default=None),
):
    """The names Tally holds for a kind."""
    request_id = request_id_from_header(x_request_id)
    try:
        return await AliasController(request_id=request_id).targets(kind)
    except (TallyUnavailableError, TallyResponseError):  # the service has already logged it
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_TALLY_DOWN) from None
    except Exception as e:
        logger.error("request_id: '%s' Error in GET /api/aliases/targets", request_id, exc_info=safe_exc_info(e))
        raise HTTPException(status_code=500, detail="Could not load the names from Tally.") from None


@router.post("", response_model=AliasResponse, status_code=status.HTTP_201_CREATED)
async def add_alias(
    body: AddAliasRequest,
    admin: UserResponse = Depends(require_admin),
    x_request_id: str | None = Header(default=None),
):
    """Adds a nickname for a shop or a product that Tally holds."""
    request_id = request_id_from_header(x_request_id)
    try:
        return await AliasController(request_id=request_id).add(admin, body)
    except AliasTargetUnknown:
        raise HTTPException(
            status_code=422,
            detail="Tally holds no shop or product with that name, or the nickname has no letters.",
        ) from None
    except AliasAlreadyExists:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="You already have this nickname. Remove it first to change it."
        ) from None
    except (TallyUnavailableError, TallyResponseError):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_TALLY_DOWN) from None
    except AliasUnavailable:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_DATABASE_DOWN) from None
    except Exception as e:
        logger.error("request_id: '%s' Error in POST /api/aliases", request_id, exc_info=safe_exc_info(e))
        raise HTTPException(status_code=500, detail="Could not add the nickname.") from None


@router.delete("/{alias_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_alias(
    alias_id: UUID,
    admin: UserResponse = Depends(require_admin),
    x_request_id: str | None = Header(default=None),
):
    """Removes a nickname of the admin's distribution."""
    request_id = request_id_from_header(x_request_id)
    try:
        await AliasController(request_id=request_id).delete(admin, alias_id)
    except AliasNotFound:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such nickname.") from None
    except AliasUnavailable:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_DATABASE_DOWN) from None
    except Exception as e:
        logger.error("request_id: '%s' Error in DELETE /api/aliases", request_id, exc_info=safe_exc_info(e))
        raise HTTPException(status_code=500, detail="Could not remove the nickname.") from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)
