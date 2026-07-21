"""Structured JSON logging.

Logs go to stdout so Docker/journald can collect them; no file rotation is
needed inside the container.
"""

from __future__ import annotations

import logging
import sys

import structlog

# Substrings that must never reach the logs in cleartext.
_SECRET_KEYS = {"token", "bot_token", "telegram_bot_token", "password", "api_key", "authorization"}


def _redact_secrets(_logger: object, _name: str, event_dict: dict) -> dict:
    """Replace any value whose key looks secret, and scrub bot tokens in URLs."""
    for key in list(event_dict):
        if key.lower() in _SECRET_KEYS:
            event_dict[key] = "***redacted***"

    url = event_dict.get("url")
    if isinstance(url, str) and "/bot" in url:
        import re

        event_dict["url"] = re.sub(r"/bot[0-9]+:[A-Za-z0-9_-]+", "/bot***redacted***", url)
    return event_dict


def configure_logging(level: str = "INFO", json_logs: bool = True) -> None:
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level.upper())

    # APScheduler is chatty at INFO on every job submission.
    logging.getLogger("apscheduler.executors.default").setLevel("WARNING")
    logging.getLogger("httpx").setLevel("WARNING")
    logging.getLogger("httpcore").setLevel("WARNING")

    renderer = structlog.processors.JSONRenderer() if json_logs else structlog.dev.ConsoleRenderer()
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _redact_secrets,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level.upper())),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
