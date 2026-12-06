"""
Bolo Order API: FastAPI application.

Start it from the backend folder:  uvicorn main:app --reload --port 8000
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import config  # loads backend/.env, so it must come before the logger is configured
from database import db
from routes.alias_routes import router as alias_router
from routes.approval_routes import router as approval_router
from routes.auth_routes import router as auth_router
from routes.connector_routes import router as connector_router
from routes.cost_routes import router as cost_router
from routes.dashboard_routes import router as dashboard_router
from routes.dead_letter_routes import get_enqueue
from routes.dead_letter_routes import router as dead_letter_router
from routes.health_routes import router as health_router
from routes.internal_routes import router as internal_router
from routes.reconciliation_routes import router as reconciliation_router
from routes.salesman_routes import router as salesman_router
from routes.voice_routes import router as voice_router
from services.connector_service import ConnectorService
from services.outbox.registry import register_handler
from services.outbox_enqueuer import outbox_enqueuer
from services.outbox_worker import outbox_worker
from services.whatsapp_service import handle_confirm
from utils.logger import AppLogger
from utils.single_page_app import SinglePageApp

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
    logger.info(
        "Tally: reached through the connector: %s, connector device key set: %s",
        config.TALLY_VIA_CONNECTOR,
        ConnectorService.is_configured(),
    )
    logger.info("Tally voucher date: %s", "fixed by TALLY_VOUCHER_DATE" if config.TALLY_VOUCHER_DATE else "today")
    logger.info(
        "WhatsApp: gateway key set: %s, every confirmation goes to the override number: %s, outbox worker: %s",
        bool(config.WAAUTO_API_KEY),
        bool(config.WHATSAPP_RECIPIENT_OVERRIDE),
        "on" if config.OUTBOX_WORKER_ENABLED else "off",
    )
    logger.info("Cloud Tasks: jobs are pushed through the queue: %s", config.cloud_tasks_enabled())


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Opens the database pool and the outbox worker when the app starts, and closes them when it stops."""
    logger.info("Application startup beginning")
    _log_startup_summary()
    await db.connect()  # raises (and stops the app) when the database cannot be reached
    if config.OUTBOX_WORKER_ENABLED:
        outbox_worker.start()
    logger.info("Application startup complete")
    try:
        yield
    finally:
        logger.info("Application shutdown beginning")
        await outbox_worker.stop()
        await db.disconnect()
        logger.info("Application shutdown complete")


# Websites allowed to call the API with the login cookie, and to open the voice websocket (routes/voice_routes.py reads
# the same list from app.state). In production ALLOWED_ORIGINS holds the app's own address and localhost is left out.
origins = config.ALLOWED_ORIGINS or [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

app = FastAPI(
    title="Bolo Order API",
    description="Voice-to-voice order agent for FMCG and pharma distributors",
    version="0.1.0",
    lifespan=lifespan,
)

app.state.allowed_origins = origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health_router)
app.include_router(auth_router)
app.include_router(salesman_router)
app.include_router(approval_router)
app.include_router(dashboard_router)
app.include_router(reconciliation_router)
app.include_router(alias_router)
app.include_router(cost_router)
app.include_router(voice_router)
app.include_router(connector_router)
app.include_router(dead_letter_router)
app.include_router(internal_router)

# The jobs that follow a saved order. A job runs the handler registered for its target and action (services/outbox).
register_handler("whatsapp", "confirm", handle_confirm)  # Developer B's sender


async def _outbox_enqueue():
    """What the dead-letter retry calls to put a job back in the queue: a Cloud Tasks task, or the worker without it."""
    return outbox_enqueuer.enqueue


app.dependency_overrides[get_enqueue] = _outbox_enqueue

# The built web app on the API's own address, so the login cookie, the websocket and the Origin check need no CORS.
# It is mounted last: every route above is matched first. Without a build (development: Vite serves the page) nothing
# is mounted.
if config.FRONTEND_DIST.joinpath("index.html").is_file():
    app.mount("/", SinglePageApp(directory=config.FRONTEND_DIST, html=True), name="web")

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
