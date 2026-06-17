"""Loguru-based logging.

Sink: stderr only. No file output configured — Databricks Apps collects stderr
as the app log, so writing to stderr is the integration point.

Importing this module configures the global loguru sink. Modules log via
``from sands.log import logger``.
"""

from __future__ import annotations

import sys

from loguru import logger

logger.remove()
logger.add(
    sys.stderr,
    level="INFO",
    format=(
        "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
        "<level>{level: <8}</level> | "
        "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
        "<level>{message}</level>"
    ),
    backtrace=True,
    diagnose=False,
    enqueue=False,
)

__all__ = ["logger"]
