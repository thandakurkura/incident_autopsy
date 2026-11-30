"""Periodic metric scraper pulling /metrics from simulated services into SQLite."""

import asyncio
from datetime import UTC, datetime
import logging

import httpx
from sqlalchemy import select

from control_plane.config import get_settings
from control_plane.db.models import IncidentRecord, MetricRecord, ServiceRecord
from control_plane.db.session import db_write_lock, get_session_factory
from control_plane.schemas import IncidentState

logger = logging.getLogger("control_plane.collector.scraper")

METRIC_KEYS = (
    "rps",
    "error_rate",
    "p50_ms",
    "p95_ms",
    "memory_mb",
    "pool_in_use",
    "pool_size",
    "replicas",
)

TERMINAL_STATES = {
    IncidentState.RESOLVED.value,
    IncidentState.POSTMORTEM_READY.value,
    IncidentState.DRY_RUN_COMPLETE.value,
    IncidentState.ESCALATED.value,
}


def service_urls() -> dict[str, tuple[str, str]]:
    """Return mapping of service_name -> (role, base_url)."""
    settings = get_settings()
    return {
        "payment-api": ("payment_api", settings.payment_api_url),
        "fraud-svc": ("fraud_svc", settings.fraud_svc_url),
        "ledger-db": ("ledger_db", settings.ledger_db_url),
    }


async def scrape_once(
    client: httpx.AsyncClient | None = None,
    database_url: str | None = None,
) -> dict[str, dict]:
    """Scrape /metrics from all core services and persist to SQLite."""
    urls = service_urls()
    results: dict[str, dict] = {}
    own_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=2.0)

    try:
        for svc_name, (_role, base_url) in urls.items():
            try:
                resp = await client.get(f"{base_url}/metrics")
                if resp.status_code == 200:
                    results[svc_name] = resp.json()
            except httpx.HTTPError:
                continue
    finally:
        if own_client:
            await client.aclose()

    if not results:
        return results

    now = datetime.now(UTC).isoformat()
    session_factory = get_session_factory(database_url)

    async with db_write_lock:
        async with session_factory() as session:
            active_services = set(
                (
                    await session.execute(
                        select(IncidentRecord.service).where(
                            IncidentRecord.state.not_in(TERMINAL_STATES)
                        )
                    )
                )
                .scalars()
                .all()
            )

            for svc_name, payload in results.items():
                for key in METRIC_KEYS:
                    if key in payload:
                        session.add(
                            MetricRecord(
                                ts=now,
                                service=svc_name,
                                name=key,
                                value=float(payload[key]),
                            )
                        )

                svc_row = await session.get(ServiceRecord, svc_name)
                err = float(payload.get("error_rate", 0.0))
                p95 = float(payload.get("p95_ms", 0.0))
                status = "degraded" if err > 0.05 else "healthy"
                role = urls[svc_name][0]

                if svc_row is None:
                    session.add(
                        ServiceRecord(
                            name=svc_name,
                            role=role,
                            status=status,
                            baseline_err=0.005,
                            baseline_p95=max(25.0, p95) if err <= 0.02 else 45.0,
                            baseline_ready=1,
                        )
                    )
                else:
                    svc_row.status = status
                    # Frozen baseline protection: never update baselines during errors or active incident.
                    if (
                        err <= 0.02
                        and svc_name not in active_services
                        and svc_row.baseline_ready == 1
                        and p95 > 0.0
                    ):
                        svc_row.baseline_err = round(0.8 * svc_row.baseline_err + 0.2 * err, 5)

            await session.commit()

    return results


async def scraper_loop(stop_event: asyncio.Event | None = None) -> None:
    """Continuously scrape service metrics every 2 seconds."""
    async with httpx.AsyncClient(timeout=2.0) as client:
        while stop_event is None or not stop_event.is_set():
            try:
                await scrape_once(client=client)
            except Exception as exc:
                logger.warning("Metric scrape error: %s", exc)
            await asyncio.sleep(2.0)
