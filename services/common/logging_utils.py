"""Structured logging utilities for simulated microservices."""

import json
import logging
from datetime import UTC, datetime


def get_service_logger(service_name: str) -> logging.Logger:
    """Return a logger configured for structured service output."""
    logger = logging.getLogger(f"incident_autopsy.{service_name}")
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger


def format_log_entry(
    service: str,
    level: str,
    msg: str,
    trace_id: str = "00000000",
    fields: dict | None = None,
) -> dict:
    """Build a structured log dictionary."""
    return {
        "ts": datetime.now(UTC).isoformat(),
        "service": service,
        "level": level,
        "trace_id": trace_id,
        "msg": msg,
        "fields_json": json.dumps(fields or {}),
    }
