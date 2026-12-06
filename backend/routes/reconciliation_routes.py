"""
Reconciliation Routes (admin only)

GET   /api/reconciliation       the latest comparison of our orders with Tally, and how the earlier ones went
POST  /api/reconciliation/run   compare now (reads every Sales Order from Tally through the connector)
"""

from fastapi import APIRouter, Depends, Header, HTTPException, status

from controllers.reconciliation_controller import ReconciliationController
from dependencies import require_admin
from schemas.auth import UserResponse
from schemas.reconciliation import ReconciliationReport, ReconciliationStatus
from utils.errors import ReconciliationUnavailable, TallyResponseError, TallyUnavailableError
from utils.helpers import request_id_from_header, safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

router = APIRouter(prefix="/api/reconciliation", tags=["Reconciliation"])


@router.get("", response_model=ReconciliationStatus)
async def get_reconciliation(
    admin: UserResponse = Depends(require_admin),
    x_request_id: str | None = Header(default=None),
):
    """The latest comparison of the admin's distribution."""
    request_id = request_id_from_header(x_request_id)
    try:
        return await ReconciliationController(request_id=request_id).status(admin)
    except ReconciliationUnavailable:  # the service has already logged it
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="The checks are not available right now."
        ) from None
    except Exception as e:
        logger.error("request_id: '%s' Error in GET /api/reconciliation", request_id, exc_info=safe_exc_info(e))
        raise HTTPException(status_code=500, detail="Could not load the checks.") from None


@router.post("/run", response_model=ReconciliationReport)
async def run_reconciliation(
    admin: UserResponse = Depends(require_admin),
    x_request_id: str | None = Header(default=None),
):
    """Compares the admin's orders with Tally now and records the result."""
    request_id = request_id_from_header(x_request_id)
    try:
        return await ReconciliationController(request_id=request_id).run(admin)
    except (TallyUnavailableError, TallyResponseError):  # the service has already logged it
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Tally cannot be reached right now. Check that TallyPrime and the connector are running.",
        ) from None
    except ReconciliationUnavailable:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="The check could not be saved right now."
        ) from None
    except Exception as e:
        logger.error("request_id: '%s' Error in POST /api/reconciliation/run", request_id, exc_info=safe_exc_info(e))
        raise HTTPException(status_code=500, detail="Could not run the check.") from None
