"""
Small helpers used by every layer.
"""

import types
import uuid


class HiddenErrorDetail(Exception):
    """Stands in for an error whose text may contain personal data (see safe_exc_info)."""


def safe_exc_info(exc: BaseException) -> tuple[type[BaseException], BaseException, types.TracebackType | None]:
    """
    exc_info for logging an error that may carry personal data: the full stack trace, without the error text.

    The database driver repeats the values of the failed statement in its messages (a unique-violation error
    quotes the whole key, a check failure quotes the row), which here can mean shop names, phone numbers and
    order contents. So the stack is kept, but the message is replaced by the exception type name and, when the
    driver gives one, the SQLSTATE code.

    Usage:
        logger.error("request_id: '%s' Failed to save the order", request_id, exc_info=safe_exc_info(e))
    """
    detail = type(exc).__name__
    sqlstate = getattr(exc, "sqlstate", None)  # asyncpg.PostgresError carries the 5-character SQLSTATE
    if sqlstate:
        detail += f" (SQLSTATE {sqlstate})"
    hidden = HiddenErrorDetail(f"{detail} - message hidden because it can contain personal data")
    return (HiddenErrorDetail, hidden, exc.__traceback__)


def request_id_from_header(header_value: str | None) -> str:
    """
    The request id of a request that comes from the web app. The app sends one in the X-Request-ID header (a UUID), so
    a call can be followed from the browser into the logs. No header, or anything that is not a UUID, gets a new one.
    """
    try:
        return str(uuid.UUID(header_value)) if header_value else str(uuid.uuid4())
    except ValueError:
        return str(uuid.uuid4())
