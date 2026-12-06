"""
Dashboard Routes (admin only)

GET  /api/dashboard    the day's numbers, how fast the agent answers, and the latest tool calls
"""

from fastapi import APIRouter, Depends, Header, HTTPException, status

from controllers.dashboard_controller import DashboardController
from dependencies import require_admin
from schemas.auth import UserResponse
from schemas.dashboard import Dashboard
from utils.errors import DashboardUnavailable
from utils.helpers import request_id_from_header, safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

router = APIRouter(prefix="/api/dashboard", tags=["Dashboard"])


@router.get("", response_model=Dashboard)
async def get_dashboard(
    admin: UserResponse = Depends(require_admin),
    x_request_id: str | None = Header(default=None),
):
    """The dashboard of the admin's distribution. The page asks again every few seconds."""
    request_id = request_id_from_header(x_request_id)
    try:
        return await DashboardController(request_id=request_id).get(admin)
    except DashboardUnavailable:  # the service has already logged it
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="The dashboard is not available right now."
        ) from None
    except Exception as e:
        logger.error("request_id: '%s' Error in GET /api/dashboard", request_id, exc_info=safe_exc_info(e))
        raise HTTPException(status_code=500, detail="Could not load the dashboard.") from None
