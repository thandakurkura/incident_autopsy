"""Batched log ingestion from simulated services into single-writer SQLite."""

import asyncio
import logging

import httpx

from control_plane.collector.scraper import service_urls
from control_plane.db.models import LogRecord
from control_plane.db.session import db_write_lock, get_session_factory

logger = logging.getLogger("control_plane.collector.log_ingest")

_LAST_SEQ: dict[str, int] = {}


async def ingest_logs_once(
    client: httpx.AsyncClient | None = None,
    database_url: str | None = None,
) -> int:
    """Fetch new logs from all services and batch-insert into SQLite."""
    urls = service_urls()
    collected: list[dict] = []
    own_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=2.0)

    try:
        for svc_name, (_role, base_url) in urls.items():
            since = _LAST_SEQ.get(svc_name, 0)
            try:
                resp = await client.get(
                    f"{base_url}/admin/logs",
                    params={"since_seq": since, "limit": 200},
                )
                if resp.status_code == 200:
                    entries = resp.json().get("logs", [])
                    for entry in entries:
                        seq = int(entry.get("seq", 0))
                        if seq > _LAST_SEQ.get(svc_name, 0):
                            _LAST_SEQ[svc_name] = seq
                        collected.append(entry)
            except httpx.HTTPError:
                continue
    finally:
        if own_client:
            await client.aclose()

    if not collected:
        return 0

    session_factory = get_session_factory(database_url)
    async with db_write_lock:
        async with session_factory() as session:
            for item in collected:
                session.add(
                    LogRecord(
                        ts=str(item["ts"]),
                        service=str(item["service"]),
                        level=str(item["level"]),
                        trace_id=str(item.get("trace_id", "")),
                        msg=str(item["msg"]),
                        fields_json=str(item.get("fields_json", "{}")),
                    )
                )
            await session.commit()

    return len(collected)


def reset_log_cursors() -> None:
    """Reset per-service sequence cursors."""
    _LAST_SEQ.clear()


async def log_ingest_loop(stop_event: asyncio.Event | None = None) -> None:
    """Continuously ingest logs every 2 seconds."""
    async with httpx.AsyncClient(timeout=2.0) as client:
        while stop_event is None or not stop_event.is_set():
            try:
                await ingest_logs_once(client=client)
            except Exception as exc:
                logger.warning("Log ingest error: %s", exc)
            await asyncio.sleep(2.0)
