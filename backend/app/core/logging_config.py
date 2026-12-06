"""Logging: warnings and errors only, to console and a rotating file.

File: <STORAGE_DIR>/logs/app.log (5 MB x 5 files). Level is configurable with
LOG_LEVEL (default WARNING). Secrets/passwords/tokens are never logged.
"""

from __future__ import annotations

import logging
import logging.handlers

from app.core.config import get_settings

FORMAT = "%(asctime)s %(levelname)-7s [%(name)s] %(message)s"
_configured = False


def setup_logging() -> None:
    global _configured
    if _configured:
        return
    s = get_settings()
    level = getattr(logging, s.log_level.upper(), logging.WARNING)
    log_dir = s.storage_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    fmt = logging.Formatter(FORMAT)
    file_handler = logging.handlers.RotatingFileHandler(
        log_dir / "app.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    file_handler.setFormatter(fmt)
    file_handler.setLevel(level)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    console.setLevel(level)

    root = logging.getLogger()
    root.setLevel(level)
    root.addHandler(file_handler)
    root.addHandler(console)
    # Third-party chatter: only real problems.
    for noisy in ("uvicorn.access", "sqlalchemy", "httpx", "lightgbm", "shap", "numba", "urllib3"):
        logging.getLogger(noisy).setLevel(max(level, logging.WARNING))
    logging.captureWarnings(True)
    _configured = True
