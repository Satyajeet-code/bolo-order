"""
Bolo Order API: FastAPI application.

Start it from the backend folder:  uvicorn main:app --reload --port 8000
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import config  # loads backend/.env, so it must come before the logger is configured
from database import db
from routes.health_routes import router as health_router
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


def _log_startup_summary() -> None:
    """One line per area saying what is configured. Booleans only: no values are ever logged."""
    logger.info("Log level: %s", config.LOG_LEVEL.upper())
    logger.info("Database URL set: %s", bool(config.DATABASE_URL))
    if config.GOOGLE_CLOUD_PROJECT and not config.GOOGLE_CLOUD_PROJECT.startswith("<"):
        logger.info(
            "Gemini (Agent Platform): configured (location %s, enterprise mode %s)",
            config.GOOGLE_CLOUD_LOCATION,
            config.GOOGLE_GENAI_USE_ENTERPRISE,
        )
    else:
        logger.warning("Gemini (Agent Platform): NOT configured (GOOGLE_CLOUD_PROJECT is not set). Voice is off.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Opens the database pool when the app starts and closes it when the app stops."""
    logger.info("Application startup beginning")
    _log_startup_summary()
    await db.connect()  # raises (and stops the app) when the database cannot be reached
    logger.info("Application startup complete")
    try:
        yield
    finally:
        logger.info("Application shutdown beginning")
        await db.disconnect()
        logger.info("Application shutdown complete")


app = FastAPI(
    title="Bolo Order API",
    description="Voice-to-voice order agent for FMCG and pharma distributors",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health_router)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
