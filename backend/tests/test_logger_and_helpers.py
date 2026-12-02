import logging

import asyncpg

from utils.helpers import HiddenErrorDetail, safe_exc_info
from utils.logger import AppLogger


def test_logger_is_named_after_the_file():
    logger = AppLogger.get_logger("/anywhere/services/order_service.py")
    assert logger.name == "order_service"
    assert isinstance(logger, logging.Logger)


def test_safe_exc_info_hides_the_error_text_but_keeps_the_type_and_sqlstate():
    secret = "Key (phone)=(+919876543210) already exists."
    error = asyncpg.UniqueViolationError(secret)

    exc_type, exc_value, _ = safe_exc_info(error)

    assert exc_type is HiddenErrorDetail
    text = str(exc_value)
    assert "UniqueViolationError" in text
    assert "23505" in text  # the SQLSTATE of a unique violation
    assert "9876543210" not in text


def test_safe_exc_info_works_for_a_plain_exception():
    _, exc_value, _ = safe_exc_info(ValueError("order for Sharma General Store"))
    assert "ValueError" in str(exc_value)
    assert "Sharma" not in str(exc_value)
