"""
Centralized Logger Class

The same logger as the salespro leadspro backend: one class, and a logger named after the file that asks for it.

Format:
    %(asctime)s | %(levelname)-8s | %(message)s | %(name)s | %(funcName)s:%(lineno)d

Example line:
    2026-12-02 12:31:24,165 | INFO     | request_id: 'b6574748' Order created: BO-1043 | order_service | create:120

Usage in every route / controller / service / repository file:
    from utils.logger import AppLogger
    logger = AppLogger.get_logger(__file__)

Request id:
    Routes, controllers and services carry `request_id` down the layers and start their messages with
    `request_id: '%s'`, so a whole request can be followed by searching for its id.

Output: the console and logs/app.log (in the backend folder, whatever folder the app is started from).
LOG_LEVEL comes from config.py (default INFO).

What is never logged: passwords, tokens, API keys, the database URL, phone numbers, spoken text, order contents.
"""

import logging
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parents[1]


class AppLogger:
    """
    Centralized logger class for the application.
    Handles all logging configuration.
    """

    _configured = False

    @classmethod
    def configure(cls, log_level: str | None = None, log_dir: str | None = None) -> None:
        """
        Configure the global logging settings once.

        Args:
            log_level (str): Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL). Default: LOG_LEVEL of config.py
            log_dir (str): Directory to store log files. Default: the logs folder of the backend
        """
        if cls._configured:
            return

        # Imported here, not at the top: config.py loads backend/.env, which must happen before LOG_LEVEL is read.
        import config

        level_name = (log_level or config.LOG_LEVEL or "INFO").upper()
        directory = Path(log_dir) if log_dir else _BACKEND_DIR / "logs"

        handlers: list[logging.Handler] = [logging.StreamHandler()]
        if config.LOG_TO_FILE:
            directory.mkdir(parents=True, exist_ok=True)
            handlers.append(logging.FileHandler(directory / "app.log", encoding="utf-8"))

        # Simple log format
        log_format = "%(asctime)s | %(levelname)-8s | %(message)s | %(name)s | %(funcName)s:%(lineno)d"

        # Configure logging
        logging.basicConfig(
            level=getattr(logging, level_name, logging.INFO),
            format=log_format,
            handlers=handlers,
        )

        cls._configured = True

    @classmethod
    def get_logger(cls, file_path: str) -> logging.Logger:
        """
        Get a logger for a specific file.

        Args:
            file_path (str): File path (use __file__)

        Returns:
            logging.Logger: Configured logger
        """
        # Ensure logging is configured
        if not cls._configured:
            cls.configure()

        # Extract filename as logger name
        filename = Path(file_path).stem
        return logging.getLogger(filename)
