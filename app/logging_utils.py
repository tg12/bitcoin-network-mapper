"""Shared logging configuration for the mapper stack."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from app.settings import Settings


def configure_logging(settings: Settings, logger_name: str) -> logging.Logger:
    """Configure console and file logging for the mapper stack."""
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    root_logger = logging.getLogger()
    if root_logger.handlers:
        logger = logging.getLogger(logger_name)
        logger.setLevel(level)
        return logger

    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings.app_log_path.parent.mkdir(parents=True, exist_ok=True)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)

    file_handler = RotatingFileHandler(
        settings.app_log_path,
        maxBytes=5_000_000,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)

    root_logger.setLevel(level)
    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)

    logger = logging.getLogger(logger_name)
    logger.setLevel(level)
    return logger
