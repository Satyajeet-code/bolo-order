"""
Health Routes

GET /health      }  the same check; Cloud Run and load balancers poll it
GET /api/health  }

200 when the database answers (status "ok", or "degraded" when pg_trgm is missing), 503 when it does not.
"""

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse

from controllers.health_controller import HealthController
from dependencies import get_db, get_request_id
from schemas.health import HealthResponse
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

router = APIRouter(tags=["Health"])


@router.get("/health", response_model=HealthResponse)
@router.get("/api/health", response_model=HealthResponse)
async def health_check(
    request_id: str = Depends(get_request_id),
    conn: asyncpg.Connection = Depends(get_db),
):
    """Whether the API is up, the database answers and the database is ready for Bolo Order."""
    try:
        logger.debug("request_id: '%s' GET /health", request_id)

        controller = HealthController(request_id=request_id, conn=conn)
        result = await controller.get_health()

        if result.database == "disconnected":
            logger.warning("request_id: '%s' Health check answered 503 (database not answering)", request_id)
            return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content=result.model_dump())

        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "request_id: '%s' Error in the health check: %s",
            request_id,
            type(e).__name__,
            exc_info=safe_exc_info(e),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The health check failed.",
        ) from None
