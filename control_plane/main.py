"""FastAPI entrypoint for the Incident Autopsy control plane."""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import desc, select

from control_plane.collector.log_ingest import log_ingest_loop
from control_plane.collector.scraper import METRIC_KEYS, scraper_loop
from control_plane.config import get_settings
from control_plane.db.models import LogRecord, MetricRecord, ServiceRecord, SystemState
from control_plane.db.session import get_session_factory, init_db
from control_plane.detector.engine import detector_loop
from control_plane.scenarios.runner import get_active_scenario_id, reset_all, start_scenario


def _check_auth(authorization: str | None) -> None:
    if authorization is None:
        return
    settings = get_settings()
    if not settings.demo_token:
        return
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or token != settings.demo_token:
        raise HTTPException(status_code=401, detail="Invalid bearer token")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await init_db()
    await reset_all()
    stop_event = asyncio.Event()
    tasks = [
        asyncio.create_task(scraper_loop(stop_event=stop_event)),
        asyncio.create_task(log_ingest_loop(stop_event=stop_event)),
        asyncio.create_task(
            detector_loop(get_scenario_id=get_active_scenario_id, stop_event=stop_event)
        ),
    ]
    try:
        yield
    finally:
        stop_event.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="Incident Autopsy Control Plane", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health() -> dict[str, str | bool]:
    settings = get_settings()
    kill_switch = False
    session_factory = get_session_factory()
    async with session_factory() as session:
        record = await session.get(SystemState, "kill_switch")
        if record is not None:
            kill_switch = record.value == "1"

    return {
        "status": "ok",
        "kill_switch": kill_switch,
        "replay_mode": settings.replay_mode,
    }


@app.post("/api/scenarios/{scenario_id}/start")
async def api_start_scenario(
    scenario_id: str,
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    _check_auth(authorization)
    try:
        return await start_scenario(scenario_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Unknown scenario: {scenario_id}") from exc


@app.post("/api/scenarios/reset")
async def api_reset_scenarios(
    authorization: str | None = Header(default=None),
) -> dict[str, str | bool]:
    _check_auth(authorization)
    return await reset_all()


@app.get("/api/services")
async def api_services(
    authorization: str | None = Header(default=None),
) -> list[dict]:
    _check_auth(authorization)
    session_factory = get_session_factory()
    async with session_factory() as session:
        services = (await session.execute(select(ServiceRecord))).scalars().all()
        output: list[dict] = []
        for svc in services:
            latest_metrics: dict[str, float] = {}
            for key in METRIC_KEYS:
                val = (
                    await session.execute(
                        select(MetricRecord.value)
                        .where(
                            MetricRecord.service == svc.name,
                            MetricRecord.name == key,
                        )
                        .order_by(desc(MetricRecord.id))
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if val is not None:
                    latest_metrics[key] = float(val)
            output.append(
                {
                    "name": svc.name,
                    "status": svc.status,
                    "baseline_ready": bool(svc.baseline_ready),
                    "metrics": latest_metrics,
                }
            )
    return output


@app.get("/api/metrics")
async def api_metrics(
    service: str = Query(default="payment-api"),
    metric: str = Query(default="error_rate"),
    window: int = Query(default=60, ge=1, le=3600),
    authorization: str | None = Header(default=None),
) -> dict[str, list[dict]]:
    _check_auth(authorization)
    cutoff = (datetime.now(UTC) - timedelta(seconds=window)).isoformat()
    session_factory = get_session_factory()
    async with session_factory() as session:
        rows = (
            (
                await session.execute(
                    select(MetricRecord)
                    .where(
                        MetricRecord.service == service,
                        MetricRecord.name == metric,
                        MetricRecord.ts >= cutoff,
                    )
                    .order_by(MetricRecord.id)
                )
            )
            .scalars()
            .all()
        )
    return {"points": [{"ts": r.ts, "value": float(r.value)} for r in rows]}


@app.get("/api/logs")
async def api_logs(
    service: str | None = Query(default=None),
    level: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    authorization: str | None = Header(default=None),
) -> dict[str, list[dict]]:
    _check_auth(authorization)
    session_factory = get_session_factory()
    async with session_factory() as session:
        stmt = select(LogRecord)
        if service:
            stmt = stmt.where(LogRecord.service == service)
        if level:
            stmt = stmt.where(LogRecord.level == level)
        stmt = stmt.order_by(desc(LogRecord.id)).limit(limit)
        rows = (await session.execute(stmt)).scalars().all()
    return {
        "logs": [
            {
                "id": r.id,
                "ts": r.ts,
                "service": r.service,
                "level": r.level,
                "trace_id": r.trace_id,
                "msg": r.msg,
                "fields_json": r.fields_json,
            }
            for r in reversed(rows)
        ]
    }
