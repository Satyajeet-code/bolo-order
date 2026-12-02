"""
Settings of the backend, read from the environment (backend/.env is loaded first).

Every other module imports its settings from here. This module imports nothing from the project, so it can be
imported from anywhere (including the logger) without a circular import.

Nothing in here is ever logged as a value: main.py logs only whether a setting is present.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent

# backend/.env holds the real values and is never committed. .env.example lists the names.
load_dotenv(BACKEND_DIR / ".env", override=False)


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, str(default)))


def _list(name: str, default: str) -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


# Logging: LOG_LEVEL is DEBUG, INFO, WARNING or ERROR. The log goes to the console and to logs/app.log.
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")

# PostgreSQL (async, asyncpg). Contains the user and password: never log it.
DATABASE_URL = os.environ.get("DATABASE_URL", "")
DB_POOL_MIN_SIZE = _int("DB_POOL_MIN_SIZE", 1)
DB_POOL_MAX_SIZE = _int("DB_POOL_MAX_SIZE", 10)
# Longest a single query may run, and longest a request waits for a free connection from the pool.
DB_COMMAND_TIMEOUT_SECONDS = _int("DB_COMMAND_TIMEOUT_SECONDS", 10)
DB_ACQUIRE_TIMEOUT_SECONDS = _int("DB_ACQUIRE_TIMEOUT_SECONDS", 5)

# Browser origins allowed to call the API (the Vite dev server by default).
CORS_ORIGINS = _list("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")

# Gemini on the Gemini Enterprise Agent Platform (formerly Vertex AI). Uses the logged-in Google credentials.
GOOGLE_CLOUD_PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
GOOGLE_CLOUD_LOCATION = os.environ.get("GOOGLE_CLOUD_LOCATION", "asia-south1")
GOOGLE_GENAI_USE_ENTERPRISE = os.environ.get("GOOGLE_GENAI_USE_ENTERPRISE", "TRUE")
