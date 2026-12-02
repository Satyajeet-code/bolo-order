"""
Small helpers used by every layer.
"""

import types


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
