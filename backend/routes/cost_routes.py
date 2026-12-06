"""
Cost Routes (admin only)

GET  /api/cost   the cost math of the last 30 days: Gemini tokens x price, cost per order, capture time, saving
"""

from fastapi import APIRouter, Depends, Header, HTTPException, status

from controllers.cost_controller import CostController
from dependencies import require_admin
from schemas.auth import UserResponse
from schemas.cost import CostReport
from utils.errors import CostUnavailable
from utils.helpers import request_id_from_header, safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

router = APIRouter(prefix="/api/cost", tags=["Cost"])


@router.get("", response_model=CostReport)
async def get_cost(
    admin: UserResponse = Depends(require_admin),
    x_request_id: str | None = Header(default=None),
):
    """The cost math of the admin's distribution."""
    request_id = request_id_from_header(x_request_id)
    try:
        return await CostController(request_id=request_id).get(admin)
    except CostUnavailable:  # the service has already logged it
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="The cost is not available right now."
        ) from None
    except Exception as e:
        logger.error("request_id: '%s' Error in GET /api/cost", request_id, exc_info=safe_exc_info(e))
        raise HTTPException(status_code=500, detail="Could not load the cost.") from None
