"""
Salesman Routes (admin only)

POST /api/salesmen  add a salesman by email; the response holds the generated password, shown this once
GET  /api/salesmen  the salesmen of the admin's distribution
"""

import asyncpg
from fastapi import APIRouter, Depends, Header, HTTPException, status

from controllers.salesman_controller import SalesmanController
from dependencies import get_db, require_admin
from schemas.auth import CreateSalesmanRequest, SalesmanCreatedResponse, SalesmanResponse, UserResponse
from utils.errors import EmailAlreadyRegistered
from utils.helpers import request_id_from_header, safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

router = APIRouter(prefix="/api/salesmen", tags=["Salesmen"])


@router.post("", response_model=SalesmanCreatedResponse, status_code=status.HTTP_201_CREATED)
async def add_salesman(
    body: CreateSalesmanRequest,
    admin: UserResponse = Depends(require_admin),
    conn: asyncpg.Connection = Depends(get_db),
    x_request_id: str | None = Header(default=None),
):
    """Adds a salesman. The password is made by the server and is in this response only."""
    request_id = request_id_from_header(x_request_id)
    try:
        return await SalesmanController(request_id=request_id, conn=conn).add_salesman(admin, body)
    except EmailAlreadyRegistered:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This email is already registered.") from None
    except Exception as e:
        logger.error("request_id: '%s' Error in POST /api/salesmen", request_id, exc_info=safe_exc_info(e))
        raise HTTPException(status_code=500, detail="Could not add the salesman. Please try again.") from None


@router.get("", response_model=list[SalesmanResponse])
async def list_salesmen(
    admin: UserResponse = Depends(require_admin),
    conn: asyncpg.Connection = Depends(get_db),
    x_request_id: str | None = Header(default=None),
):
    """The salesmen of the admin's distribution."""
    request_id = request_id_from_header(x_request_id)
    try:
        return await SalesmanController(request_id=request_id, conn=conn).list_salesmen(admin)
    except Exception as e:
        logger.error("request_id: '%s' Error in GET /api/salesmen", request_id, exc_info=safe_exc_info(e))
        raise HTTPException(status_code=500, detail="Could not load the salesmen.") from None
