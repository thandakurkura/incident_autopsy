"""FastAPI entrypoint for the Incident Autopsy control plane."""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import desc, select

from control_plane.collector.log_ingest import log_ingest_loop
from control_plane.collector.scraper import METRIC_KEYS, scraper_loop
from control_plane.config import get_settings
from control_plane.db.models import (
    ActionRecord,
    ApprovalRecord,
    EvalRunRecord,
    EvidenceRecord,
    HypothesisRecord,
    IncidentEventRecord,
    IncidentRecord,
    LogRecord,
    MetricRecord,
    PostmortemRecord,
    ServiceRecord,
    ShadowTestRecord,
    SystemState,
)
from control_plane.db.session import db_write_lock, get_session_factory, init_db
from control_plane.detector.engine import detector_loop
from control_plane.orchestrator.state_machine import (
    MAX_REMEDIATION_ATTEMPTS,
    TERMINAL_STATES,
    IncidentStateMachine,
)
from control_plane.policy.gate import CONFIRMATION_PHRASE
from control_plane.scenarios.runner import get_active_scenario_id, reset_all, start_scenario
from control_plane.schemas import IncidentState, RiskTier

TERMINAL_STATE_VALUES = {s.value for s in TERMINAL_STATES}
_ORCHESTRATOR_SKIP_STATES = TERMINAL_STATE_VALUES | {IncidentState.AWAITING_APPROVAL.value}
_logger = logging.getLogger("control_plane.main")


async def _orchestrator_loop(stop_event: asyncio.Event) -> None:
    state_machine = IncidentStateMachine()
    session_factory = get_session_factory()
    while not stop_event.is_set():
        try:
            async with session_factory() as session:
                active = (
                    (
                        await session.execute(
                            select(IncidentRecord).where(
                                IncidentRecord.state.not_in(_ORCHESTRATOR_SKIP_STATES)
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
            for inc in active:
                if stop_event.is_set():
                    break
                try:
                    await state_machine.step(inc.id)
                except Exception as exc:
                    _logger.warning("Orchestrator step failed for incident %s: %s", inc.id, exc)
        except Exception as exc:
            _logger.warning("Orchestrator loop error: %s", exc)
        await asyncio.sleep(1.0)


def _check_auth(authorization: str | None, token_param: str | None = None) -> None:
    settings = get_settings()
    if not settings.demo_token:
        return
    if token_param is not None:
        if token_param != settings.demo_token:
            raise HTTPException(status_code=401, detail="Invalid token")
        return
    if authorization is None:
        return
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or token != settings.demo_token:
        raise HTTPException(status_code=401, detail="Invalid bearer token")


async def _set_kill_switch(value: str) -> bool:
    now = datetime.now(UTC).isoformat()
    session_factory = get_session_factory()
    async with db_write_lock:
        async with session_factory() as session:
            ks = await session.get(SystemState, "kill_switch")
            if ks is None:
                session.add(SystemState(key="kill_switch", value=value, updated_at=now))
            else:
                ks.value = value
                ks.updated_at = now
            await session.commit()
    return value == "1"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await init_db()
    await reset_all()
    await IncidentStateMachine().resume_active_incidents()
    stop_event = asyncio.Event()
    tasks = [
        asyncio.create_task(scraper_loop(stop_event=stop_event)),
        asyncio.create_task(log_ingest_loop(stop_event=stop_event)),
        asyncio.create_task(
            detector_loop(get_scenario_id=get_active_scenario_id, stop_event=stop_event)
        ),
        asyncio.create_task(_orchestrator_loop(stop_event=stop_event)),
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


def _serialize_incident(inc: IncidentRecord) -> dict:
    return {
        "id": inc.id,
        "service": inc.service,
        "state": inc.state,
        "severity": inc.severity,
        "scenario_id": inc.scenario_id,
        "detected_at": inc.detected_at,
        "resolved_at": inc.resolved_at,
        "summary": inc.summary,
        "attempt_count": inc.attempt_count,
        "tried_action_hashes": json.loads(inc.tried_action_hashes_json),
        "reinvestigate_count": inc.reinvestigate_count,
    }


@app.get("/api/incidents")
async def api_incidents(
    authorization: str | None = Header(default=None),
) -> dict[str, list[dict]]:
    _check_auth(authorization)
    session_factory = get_session_factory()
    async with session_factory() as session:
        rows = (
            (await session.execute(select(IncidentRecord).order_by(desc(IncidentRecord.id))))
            .scalars()
            .all()
        )
    return {"incidents": [_serialize_incident(r) for r in rows]}


@app.get("/api/incidents/{incident_id}")
async def api_incident_detail(
    incident_id: int,
    authorization: str | None = Header(default=None),
) -> dict:
    _check_auth(authorization)
    session_factory = get_session_factory()
    async with session_factory() as session:
        inc = await session.get(IncidentRecord, incident_id)
        if inc is None:
            raise HTTPException(status_code=404, detail="Incident not found")

        hyps = (
            (
                await session.execute(
                    select(HypothesisRecord)
                    .where(HypothesisRecord.incident_id == incident_id)
                    .order_by(HypothesisRecord.rank)
                )
            )
            .scalars()
            .all()
        )
        evs = (
            (
                await session.execute(
                    select(EvidenceRecord).where(EvidenceRecord.incident_id == incident_id)
                )
            )
            .scalars()
            .all()
        )
        acts = (
            (
                await session.execute(
                    select(ActionRecord)
                    .where(ActionRecord.incident_id == incident_id)
                    .order_by(ActionRecord.id)
                )
            )
            .scalars()
            .all()
        )
        action_ids = [a.id for a in acts]
        shadows: list[ShadowTestRecord] = []
        approvals: list[ApprovalRecord] = []
        if action_ids:
            shadows = (
                (
                    await session.execute(
                        select(ShadowTestRecord).where(
                            ShadowTestRecord.action_id.in_(action_ids)
                        )
                    )
                )
                .scalars()
                .all()
            )
            approvals = (
                (
                    await session.execute(
                        select(ApprovalRecord).where(ApprovalRecord.action_id.in_(action_ids))
                    )
                )
                .scalars()
                .all()
            )

    return {
        "incident": _serialize_incident(inc),
        "hypotheses": [
            {
                "id": h.id,
                "rank": h.rank,
                "title": h.title,
                "category": h.category,
                "status": h.status,
                "confidence": h.confidence,
                "citations": json.loads(h.citations_json),
                "refuting_evidence_ids": json.loads(h.refuting_ids_json),
                "reasoning": h.reasoning,
                "suggested_action_type": h.suggested_action_type,
                "skeptic_verdict": h.skeptic_verdict,
            }
            for h in hyps
        ],
        "evidence": [
            {
                "id": e.id,
                "kind": e.kind,
                "ref": e.ref,
                "content": e.content,
                "retrieved_at": e.retrieved_at,
            }
            for e in evs
        ],
        "actions": [
            {
                "id": a.id,
                "type": a.type,
                "params": json.loads(a.params_json),
                "action_hash": a.action_hash,
                "risk": a.risk,
                "policy_decision": a.policy_decision,
                "policy_reason": a.policy_reason,
                "status": a.status,
            }
            for a in acts
        ],
        "shadow_tests": [
            {
                "id": s.id,
                "action_id": s.action_id,
                "before": json.loads(s.before_json),
                "after": json.loads(s.after_json),
                "passed": bool(s.passed),
                "created_at": s.created_at,
            }
            for s in shadows
        ],
        "approvals": [
            {
                "id": ap.id,
                "action_id": ap.action_id,
                "decision": ap.decision,
                "approver": ap.approver,
                "reason": ap.reason,
                "ts": ap.ts,
            }
            for ap in approvals
        ],
    }


class ApproveRequest(BaseModel):
    approver: str
    confirmation_phrase: str | None = None


class RejectRequest(BaseModel):
    approver: str
    reason: str


@app.post("/api/incidents/{incident_id}/approve")
async def api_approve_incident(
    incident_id: int,
    payload: ApproveRequest,
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    _check_auth(authorization)
    now = datetime.now(UTC).isoformat()
    session_factory = get_session_factory()

    async with db_write_lock:
        async with session_factory() as session:
            inc = await session.get(IncidentRecord, incident_id)
            if inc is None:
                raise HTTPException(status_code=404, detail="Incident not found")
            if inc.state != IncidentState.AWAITING_APPROVAL.value:
                raise HTTPException(
                    status_code=409,
                    detail=f"Incident is in state {inc.state}, expected AWAITING_APPROVAL",
                )

            action = (
                (
                    await session.execute(
                        select(ActionRecord)
                        .where(
                            ActionRecord.incident_id == incident_id,
                            ActionRecord.status.in_(("proposed", "shadow_passed")),
                        )
                        .order_by(desc(ActionRecord.id))
                        .limit(1)
                    )
                )
                .scalars()
                .first()
            )
            if action is None:
                raise HTTPException(status_code=404, detail="No pending action found")

            if (
                action.risk == RiskTier.high.value
                and payload.confirmation_phrase != CONFIRMATION_PHRASE
            ):
                raise HTTPException(
                    status_code=400,
                    detail=f"High-risk action requires confirmation_phrase={CONFIRMATION_PHRASE!r}",
                )

            action.status = "approved"
            session.add(
                ApprovalRecord(
                    action_id=action.id,
                    decision="approved",
                    approver=payload.approver,
                    reason=None,
                    ts=now,
                )
            )
            inc.state = IncidentState.REMEDIATING.value
            session.add(
                IncidentEventRecord(
                    incident_id=incident_id,
                    ts=now,
                    actor=payload.approver,
                    type="state_transition",
                    payload_json=json.dumps(
                        {
                            "state": IncidentState.REMEDIATING.value,
                            "reason": f"Approved by {payload.approver}",
                        }
                    ),
                )
            )
            await session.commit()

    return {"state": IncidentState.REMEDIATING.value}


@app.post("/api/incidents/{incident_id}/reject")
async def api_reject_incident(
    incident_id: int,
    payload: RejectRequest,
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    _check_auth(authorization)
    now = datetime.now(UTC).isoformat()
    session_factory = get_session_factory()

    async with db_write_lock:
        async with session_factory() as session:
            inc = await session.get(IncidentRecord, incident_id)
            if inc is None:
                raise HTTPException(status_code=404, detail="Incident not found")
            if inc.state != IncidentState.AWAITING_APPROVAL.value:
                raise HTTPException(
                    status_code=409,
                    detail=f"Incident is in state {inc.state}, expected AWAITING_APPROVAL",
                )

            action = (
                (
                    await session.execute(
                        select(ActionRecord)
                        .where(
                            ActionRecord.incident_id == incident_id,
                            ActionRecord.status.in_(("proposed", "shadow_passed")),
                        )
                        .order_by(desc(ActionRecord.id))
                        .limit(1)
                    )
                )
                .scalars()
                .first()
            )
            if action is not None:
                action.status = "rejected"
                session.add(
                    ApprovalRecord(
                        action_id=action.id,
                        decision="rejected",
                        approver=payload.approver,
                        reason=payload.reason,
                        ts=now,
                    )
                )
                hashes = json.loads(inc.tried_action_hashes_json)
                if action.action_hash not in hashes:
                    hashes.append(action.action_hash)
                inc.tried_action_hashes_json = json.dumps(hashes)

            inc.attempt_count += 1
            next_state = (
                IncidentState.ESCALATED
                if inc.attempt_count >= MAX_REMEDIATION_ATTEMPTS
                else IncidentState.PLANNING
            )
            inc.state = next_state.value
            if next_state == IncidentState.ESCALATED and inc.resolved_at is None:
                inc.resolved_at = now
            session.add(
                IncidentEventRecord(
                    incident_id=incident_id,
                    ts=now,
                    actor=payload.approver,
                    type="state_transition",
                    payload_json=json.dumps(
                        {
                            "state": next_state.value,
                            "reason": f"Rejected by {payload.approver}: {payload.reason}",
                        }
                    ),
                )
            )
            await session.commit()

    return {"state": next_state.value}


@app.get("/api/incidents/{incident_id}/stream")
async def api_incident_stream(
    incident_id: int,
    request: Request,
    last_event_id: int | None = Query(default=None),
    token: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
    header_last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    _check_auth(authorization, token_param=token)
    cursor = 0
    if header_last_event_id is not None and header_last_event_id.isdigit():
        cursor = int(header_last_event_id)
    elif last_event_id is not None:
        cursor = int(last_event_id)

    session_factory = get_session_factory()
    async with session_factory() as session:
        inc = await session.get(IncidentRecord, incident_id)
        if inc is None:
            raise HTTPException(status_code=404, detail="Incident not found")

    async def _event_generator():
        nonlocal cursor
        while True:
            async with session_factory() as session:
                inc_row = await session.get(IncidentRecord, incident_id)
                rows = (
                    (
                        await session.execute(
                            select(IncidentEventRecord)
                            .where(
                                IncidentEventRecord.incident_id == incident_id,
                                IncidentEventRecord.id > cursor,
                            )
                            .order_by(IncidentEventRecord.id)
                        )
                    )
                    .scalars()
                    .all()
                )
                for ev in rows:
                    cursor = ev.id
                    data = json.dumps(
                        {
                            "id": ev.id,
                            "incident_id": ev.incident_id,
                            "ts": ev.ts,
                            "actor": ev.actor,
                            "type": ev.type,
                            "payload": json.loads(ev.payload_json),
                        }
                    )
                    yield f"id: {ev.id}\nevent: {ev.type}\ndata: {data}\n\n"

                if inc_row is not None and inc_row.state in TERMINAL_STATE_VALUES:
                    break

            if await request.is_disconnected():
                break
            await asyncio.sleep(0.25)

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )


@app.post("/api/kill-switch")
async def api_kill_switch(
    authorization: str | None = Header(default=None),
) -> dict[str, bool]:
    _check_auth(authorization)
    ks = await _set_kill_switch("1")
    return {"kill_switch": ks}


@app.post("/api/kill-switch/reset")
async def api_kill_switch_reset(
    authorization: str | None = Header(default=None),
) -> dict[str, bool]:
    _check_auth(authorization)
    ks = await _set_kill_switch("0")
    return {"kill_switch": ks}


@app.get("/api/debug/state")
async def api_debug_state(
    authorization: str | None = Header(default=None),
) -> dict:
    _check_auth(authorization)
    settings = get_settings()
    session_factory = get_session_factory()
    async with session_factory() as session:
        ks = await session.get(SystemState, "kill_switch")
        active = (
            (
                await session.execute(
                    select(IncidentRecord).where(
                        IncidentRecord.state.not_in(TERMINAL_STATE_VALUES)
                    )
                )
            )
            .scalars()
            .all()
        )
    return {
        "active_incidents": [_serialize_incident(inc) for inc in active],
        "kill_switch": ks is not None and ks.value == "1",
        "TIME_SCALE": settings.time_scale,
        "DRY_RUN": settings.dry_run,
        "REPLAY_MODE": settings.replay_mode,
    }


@app.get("/api/incidents/{incident_id}/postmortem")
async def api_incident_postmortem(
    incident_id: int,
    authorization: str | None = Header(default=None),
) -> dict[str, int | str]:
    _check_auth(authorization)
    session_factory = get_session_factory()
    async with session_factory() as session:
        pm = (
            await session.execute(
                select(PostmortemRecord).where(PostmortemRecord.incident_id == incident_id)
            )
        ).scalar_one_or_none()
        if pm is None:
            raise HTTPException(status_code=404, detail="Postmortem not ready")
        return {"incident_id": incident_id, "markdown": pm.markdown}


class EvalRunRequest(BaseModel):
    runs: int = 3
    scenarios: list[str] = ["all"]


@app.post("/api/eval/run", status_code=202)
async def api_eval_run(
    payload: EvalRunRequest,
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    _check_auth(authorization)
    from eval.run import run_eval

    asyncio.create_task(run_eval(runs=payload.runs, scenarios=payload.scenarios))
    return {"status": "started"}


@app.get("/api/eval/results")
async def api_eval_results(
    authorization: str | None = Header(default=None),
) -> dict:
    _check_auth(authorization)
    from eval.run import RESULTS_JSON_PATH

    if RESULTS_JSON_PATH.exists():
        data = json.loads(RESULTS_JSON_PATH.read_text(encoding="utf-8"))
        return {"runs": data.get("runs", []), "summary": data.get("summary", {})}

    session_factory = get_session_factory()
    async with session_factory() as session:
        rows = (await session.execute(select(EvalRunRecord))).scalars().all()
    parsed = [json.loads(r.metrics_json) for r in rows]
    return {"runs": parsed, "summary": {}}


_FRONTEND_OUT = Path(__file__).resolve().parent.parent / "frontend" / "out"
if _FRONTEND_OUT.is_dir():
    app.mount("/", StaticFiles(directory=str(_FRONTEND_OUT), html=True), name="frontend")
