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


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name, str(default)))


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


# Logging: LOG_LEVEL is DEBUG, INFO, WARNING or ERROR. The log goes to the console and to logs/app.log.
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")
# LOG_TO_FILE=false keeps the log on the console only (Cloud Run collects the console; its disk is memory).
LOG_TO_FILE = _bool("LOG_TO_FILE", True)

# PostgreSQL (async, asyncpg). Contains the user and password: never log it.
DATABASE_URL = os.environ.get("DATABASE_URL", "")
DB_POOL_MIN_SIZE = _int("DB_POOL_MIN_SIZE", 1)
DB_POOL_MAX_SIZE = _int("DB_POOL_MAX_SIZE", 10)
# Longest a single query may run, and longest a request waits for a free connection from the pool.
DB_COMMAND_TIMEOUT_SECONDS = _int("DB_COMMAND_TIMEOUT_SECONDS", 10)
DB_ACQUIRE_TIMEOUT_SECONDS = _int("DB_ACQUIRE_TIMEOUT_SECONDS", 5)

# Login. The browser keeps a random session token in an HttpOnly cookie; the database keeps only its hash.
# SESSION_COOKIE_SECURE must be true once the app is served over HTTPS (browsers refuse it on plain http except on
# localhost, so it is off by default for development).
SESSION_DAYS = _int("SESSION_DAYS", 7)
SESSION_COOKIE_NAME = os.environ.get("SESSION_COOKIE_NAME", "bolo_session")
SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", False)

# Gemini on the Gemini Enterprise Agent Platform (formerly Vertex AI). Uses the logged-in Google credentials.
GOOGLE_CLOUD_PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
GOOGLE_CLOUD_LOCATION = os.environ.get("GOOGLE_CLOUD_LOCATION", "asia-south1")
GOOGLE_GENAI_USE_ENTERPRISE = os.environ.get("GOOGLE_GENAI_USE_ENTERPRISE", "TRUE")

# Voice agent (Gemini Live through ADK run_live).
LIVE_MODEL = os.environ.get("LIVE_MODEL", "gemini-3.8-live")
LIVE_VOICE_NAME = os.environ.get("LIVE_VOICE_NAME", "Kore")

# --- Tally (A) ---
# TallyPrime's XML API. It has no password, so it is only ever called from the PC that runs Tally (the Bolo Connector
# sits there). TALLY_COMPANY is the exact company name; when it is empty Tally uses the company that is open.
# TALLY_PERIOD_FROM / TALLY_PERIOD_TO (YYYY-MM-DD) are the financial year that order look-ups cover.
TALLY_URL = os.environ.get("TALLY_URL", "http://localhost:9000")
TALLY_COMPANY = os.environ.get("TALLY_COMPANY", "")
TALLY_TIMEOUT_SECONDS = _int("TALLY_TIMEOUT_SECONDS", 30)
TALLY_SALES_LEDGER = os.environ.get("TALLY_SALES_LEDGER", "Sales Account")
TALLY_PERIOD_FROM = os.environ.get("TALLY_PERIOD_FROM", "2026-04-01")
TALLY_PERIOD_TO = os.environ.get("TALLY_PERIOD_TO", "2027-03-31")

# --- Bolo Connector (A) ---
# The script on the Windows PC that runs Tally dials OUT to /ws/connector with this key, so Tally is never opened to a
# network. TALLY_VIA_CONNECTOR=true makes the backend reach Tally through that connection (production); false calls
# TALLY_URL directly (backend and Tally on one machine). The key is a secret of at least CONNECTOR_KEY_MIN_LENGTH
# characters (python -c "import secrets; print(secrets.token_urlsafe(48))"); the connector uses the same value as
# BOLO_DEVICE_KEY. While it is empty or too short every connector is refused. One key serves one Tally (one
# distributor) for now.
TALLY_VIA_CONNECTOR = _bool("TALLY_VIA_CONNECTOR", False)
CONNECTOR_DEVICE_KEY = os.environ.get("CONNECTOR_DEVICE_KEY", "")
CONNECTOR_KEY_MIN_LENGTH = 32

# --- Approvals (A) ---
# An order over the shop's credit limit waits for the owner. APPROVAL_WAIT_SECONDS is how long the owner has (and how
# long the voice call waits for him); APPROVAL_POLL_SECONDS is how often the waiting call looks at the decision.
APPROVAL_WAIT_SECONDS = _int("APPROVAL_WAIT_SECONDS", 600)
APPROVAL_POLL_SECONDS = _int("APPROVAL_POLL_SECONDS", 2)

# --- WhatsApp (B) ---
# The order confirmation to the retailer goes through the waauto gateway (https://waauto.qd.je), which sends it over
# Meta's WhatsApp Business Platform. WAAUTO_API_KEY is secret: never log it, never commit it.
# A template is addressed by name AND language code, and both must match the approved template exactly. The Hindi
# and English templates have different names.
# WHATSAPP_RECIPIENT_OVERRIDE (+country code, digits only after it): when set, EVERY confirmation goes to this number
# instead of the shop's own. For the prototype demo only. It stays in .env (a phone number is never committed).
WAAUTO_BASE_URL = os.environ.get("WAAUTO_BASE_URL", "https://waauto.qd.je/api/v1")
WAAUTO_API_KEY = os.environ.get("WAAUTO_API_KEY", "")
WHATSAPP_TEMPLATE_NAME_EN = os.environ.get("WHATSAPP_TEMPLATE_NAME_EN", "order_cmf_bolo")
WHATSAPP_TEMPLATE_NAME_HI = os.environ.get("WHATSAPP_TEMPLATE_NAME_HI", "hi_cmf_bolo_order")
WHATSAPP_LANGUAGE_CODE_EN = os.environ.get("WHATSAPP_LANGUAGE_CODE_EN", "en")
WHATSAPP_LANGUAGE_CODE_HI = os.environ.get("WHATSAPP_LANGUAGE_CODE_HI", "en")
WHATSAPP_RECIPIENT_OVERRIDE = os.environ.get("WHATSAPP_RECIPIENT_OVERRIDE", "").strip()
WHATSAPP_TIMEOUT_SECONDS = _int("WHATSAPP_TIMEOUT_SECONDS", 10)

# --- Outbox (A) ---
# The jobs that follow a saved order (today the WhatsApp confirmation) are run by a worker inside the app.
# OUTBOX_WORKER_ENABLED=false turns it off (for example on a second instance). OUTBOX_POLL_SECONDS is how often it looks
# for jobs that are due. A job whose attempt began more than OUTBOX_LEASE_SECONDS ago and never ended (the process died)
# is taken again. A handler that runs longer than OUTBOX_HANDLER_TIMEOUT_SECONDS counts as a failed attempt; keep it
# well under the lease.
OUTBOX_WORKER_ENABLED = _bool("OUTBOX_WORKER_ENABLED", True)
OUTBOX_POLL_SECONDS = _int("OUTBOX_POLL_SECONDS", 2)
OUTBOX_LEASE_SECONDS = _int("OUTBOX_LEASE_SECONDS", 120)
OUTBOX_HANDLER_TIMEOUT_SECONDS = _int("OUTBOX_HANDLER_TIMEOUT_SECONDS", 60)

# --- Tally voucher date (A) ---
# The date an order is given in Tally. Empty means today (what a licensed TallyPrime wants). TallyPrime EDU (the free
# educational mode) only takes vouchers dated the 1st, 2nd or last day of a month and refuses any other day, so for an
# EDU demo set this to one of those days, as YYYY-MM-DD (for example 2026-12-02). Orders, the price in force and the
# "already an order today" warning then all use this date.
TALLY_VOUCHER_DATE = os.environ.get("TALLY_VOUCHER_DATE", "").strip()


# --- Deployment (A) ---
# ALLOWED_ORIGINS: the website addresses that may use the login cookie and open the voice websocket, comma separated
# (for example https://bolo-order-abc123-el.a.run.app). Empty means the local development addresses.
# FRONTEND_DIST: the built web app (frontend/dist) that the API serves on its own address. Missing folder: not served.
def _addresses(name: str) -> list[str]:
    """A comma separated setting as a list of web addresses: spaces, empty items and a closing slash are dropped."""
    return [a.strip().rstrip("/") for a in os.environ.get(name, "").split(",") if a.strip()]


ALLOWED_ORIGINS = _addresses("ALLOWED_ORIGINS")
FRONTEND_DIST = Path(os.environ.get("FRONTEND_DIST", "").strip() or BACKEND_DIR.parent / "frontend" / "dist")

# --- Cloud Tasks (A) ---
# A job of the outbox is pushed to POST {PUBLIC_BASE_URL}/internal/outbox/dispatch by a Cloud Tasks queue, which
# signs the call as CLOUD_TASKS_SERVICE_ACCOUNT (an OIDC token whose audience is PUBLIC_BASE_URL, the service's own
# run.app address).
# All three of queue, service account and PUBLIC_BASE_URL must be set, else the in-app worker alone runs the jobs.
# With Cloud Tasks on, the worker is only the safety net that finds a job whose task was lost: it looks every
# OUTBOX_SWEEP_SECONDS instead of every OUTBOX_POLL_SECONDS.
CLOUD_TASKS_QUEUE = os.environ.get("CLOUD_TASKS_QUEUE", "").strip()
CLOUD_TASKS_LOCATION = os.environ.get("CLOUD_TASKS_LOCATION", "asia-south1").strip()
CLOUD_TASKS_SERVICE_ACCOUNT = os.environ.get("CLOUD_TASKS_SERVICE_ACCOUNT", "").strip()
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
OUTBOX_SWEEP_SECONDS = _int("OUTBOX_SWEEP_SECONDS", 30)


def cloud_tasks_enabled() -> bool:
    """True when jobs are pushed through Cloud Tasks. Read at the call, so a test can change the settings."""
    return bool(GOOGLE_CLOUD_PROJECT and CLOUD_TASKS_QUEUE and CLOUD_TASKS_SERVICE_ACCOUNT and PUBLIC_BASE_URL)


# --- Cost math (A) ---
# Google's price of Gemini 3.8 Live in US dollars per 1,000,000 tokens (paid tier, standard;
# aistudio.google.com/docs/pricing, read 2026-12-06): text in 0.75, audio in 3.00, text out 4.50 (thinking tokens are
# billed as text out), audio out 12.00.
# USD_INR is the exchange rate of the deck (93.5, Nov 2026). The manual-entry figures are the deck's vendor model: a
# clerk needs 5 minutes per order at Rs 150 an hour (Rs 12.5 an order). The deck's estimate of the AI cost is
# Rs 5.8 to 9.6 an order; it is shown next to the measured figure so the two can be compared.
GEMINI_USD_PER_M_TEXT_IN = _float("GEMINI_USD_PER_M_TEXT_IN", 0.75)
GEMINI_USD_PER_M_AUDIO_IN = _float("GEMINI_USD_PER_M_AUDIO_IN", 3.00)
GEMINI_USD_PER_M_TEXT_OUT = _float("GEMINI_USD_PER_M_TEXT_OUT", 4.50)
GEMINI_USD_PER_M_AUDIO_OUT = _float("GEMINI_USD_PER_M_AUDIO_OUT", 12.00)
USD_INR = _float("USD_INR", 93.5)
MANUAL_MINUTES_PER_ORDER = _float("MANUAL_MINUTES_PER_ORDER", 5.0)
STAFF_INR_PER_HOUR = _float("STAFF_INR_PER_HOUR", 150.0)
DECK_COST_PER_ORDER_INR_LOW = _float("DECK_COST_PER_ORDER_INR_LOW", 5.8)
DECK_COST_PER_ORDER_INR_HIGH = _float("DECK_COST_PER_ORDER_INR_HIGH", 9.6)
