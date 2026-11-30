"""Structured logging utilities and in-memory log buffer for simulated microservices."""

from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
import logging
import uuid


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
    trace_id: str | None = None,
    fields: dict | None = None,
) -> dict:
    """Build a structured log dictionary."""
    return {
        "ts": datetime.now(UTC).isoformat(),
        "service": service,
        "level": level,
        "trace_id": trace_id or uuid.uuid4().hex[:12],
        "msg": msg,
        "fields_json": json.dumps(fields or {}),
    }


@dataclass
class LogBuffer:
    """In-memory ring buffer of structured logs exposed via /admin/logs."""

    service_name: str
    maxlen: int = 500
    _seq: int = 0
    _entries: deque[dict] = field(default_factory=lambda: deque(maxlen=500))

    def emit(
        self,
        level: str,
        msg: str,
        trace_id: str | None = None,
        fields: dict | None = None,
    ) -> dict:
        self._seq += 1
        entry = format_log_entry(
            service=self.service_name,
            level=level,
            msg=msg,
            trace_id=trace_id,
            fields=fields,
        )
        entry["seq"] = self._seq
        self._entries.append(entry)
        return entry

    def since(self, since_seq: int = 0, limit: int = 200) -> list[dict]:
        items = [e for e in self._entries if e["seq"] > since_seq]
        return items[-limit:]

    def clear(self) -> None:
        self._entries.clear()
