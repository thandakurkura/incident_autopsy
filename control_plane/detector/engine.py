"""Deterministic rolling-window anomaly detector (docs/design_doc.md Section 4.3)."""

import asyncio
from datetime import UTC, datetime
import json
import logging

from sqlalchemy import desc, select

from control_plane.config import get_settings
from control_plane.db.models import (
    IncidentEventRecord,
    IncidentRecord,
    MetricRecord,
    ServiceRecord,
)
from control_plane.db.session import db_write_lock, get_session_factory
from control_plane.schemas import IncidentState

logger = logging.getLogger("control_plane.detector")

TERMINAL_STATES = {
    IncidentState.RESOLVED.value,
    IncidentState.POSTMORTEM_READY.value,
    IncidentState.DRY_RUN_COMPLETE.value,
    IncidentState.ESCALATED.value,
}


class Detector:
    """Evaluates rolling metric windows against frozen baselines."""

    @staticmethod
    def evaluate_window(
        service: str,
        windows: list[dict],
        baseline: dict,
        active_incident: bool,
    ) -> dict | None:
        """Return an incident trigger dict if the last 3 consecutive windows breach thresholds."""
        if active_incident:
            return None
        if not baseline.get("baseline_ready", False):
            return None
        if len(windows) < 3:
            return None

        last_three = windows[-3:]
        baseline_p95 = float(baseline.get("p95_ms", 0.0))

        high_err = all(float(w.get("error_rate", 0.0)) > 0.05 for w in last_three)
        high_lat = baseline_p95 > 0.0 and all(
            float(w.get("p95_ms", 0.0)) > 3.0 * baseline_p95 for w in last_three
        )

        if not (high_err or high_lat):
            return None

        latest = last_three[-1]
        reasons: list[str] = []
        if high_err:
            reasons.append(f"error_rate={float(latest.get('error_rate', 0.0)):.3f} > 0.05")
        if high_lat:
            reasons.append(
                f"p95_ms={float(latest.get('p95_ms', 0.0)):.1f} > 3x baseline ({baseline_p95:.1f})"
            )

        return {
            "service": service,
            "severity": "high",
            "reason": "; ".join(reasons),
            "error_rate": float(latest.get("error_rate", 0.0)),
            "p95_ms": float(latest.get("p95_ms", 0.0)),
        }


async def run_detector_once(
    active_scenario_id: str | None = None,
    database_url: str | None = None,
) -> list[int]:
    """Evaluate all services once and create DETECTED incidents when triggered."""
    created_ids: list[int] = []
    session_factory = get_session_factory(database_url)
    detector = Detector()

    async with db_write_lock:
        async with session_factory() as session:
            services = (await session.execute(select(ServiceRecord))).scalars().all()
            active_incidents = (
                (
                    await session.execute(
                        select(IncidentRecord).where(
                            IncidentRecord.state.not_in(TERMINAL_STATES)
                        )
                    )
                )
                .scalars()
                .all()
            )
            active_by_service = {inc.service for inc in active_incidents}

            for svc in services:
                err_rows = (
                    (
                        await session.execute(
                            select(MetricRecord.value)
                            .where(
                                MetricRecord.service == svc.name,
                                MetricRecord.name == "error_rate",
                            )
                            .order_by(desc(MetricRecord.id))
                            .limit(3)
                        )
                    )
                    .scalars()
                    .all()
                )
                p95_rows = (
                    (
                        await session.execute(
                            select(MetricRecord.value)
                            .where(
                                MetricRecord.service == svc.name,
                                MetricRecord.name == "p95_ms",
                            )
                            .order_by(desc(MetricRecord.id))
                            .limit(3)
                        )
                    )
                    .scalars()
                    .all()
                )

                count = min(len(err_rows), len(p95_rows))
                if count < 3:
                    continue

                windows = [
                    {
                        "error_rate": float(err_rows[i]),
                        "p95_ms": float(p95_rows[i]),
                    }
                    for i in range(count - 1, -1, -1)
                ]
                baseline = {
                    "error_rate": float(svc.baseline_err),
                    "p95_ms": float(svc.baseline_p95),
                    "baseline_ready": bool(svc.baseline_ready),
                }

                trigger = detector.evaluate_window(
                    service=svc.name,
                    windows=windows,
                    baseline=baseline,
                    active_incident=svc.name in active_by_service,
                )
                if trigger is not None:
                    now = datetime.now(UTC).isoformat()
                    incident = IncidentRecord(
                        service=svc.name,
                        state=IncidentState.DETECTED.value,
                        severity=trigger["severity"],
                        scenario_id=active_scenario_id,
                        detected_at=now,
                        resolved_at=None,
                        summary=trigger["reason"],
                        attempt_count=0,
                        tried_action_hashes_json="[]",
                        reinvestigate_count=0,
                    )
                    session.add(incident)
                    await session.flush()
                    session.add(
                        IncidentEventRecord(
                            incident_id=incident.id,
                            ts=now,
                            actor="detector",
                            type="state_transition",
                            payload_json=json.dumps(
                                {
                                    "state": IncidentState.DETECTED.value,
                                    "reason": trigger["reason"],
                                }
                            ),
                        )
                    )
                    created_ids.append(incident.id)
                    active_by_service.add(svc.name)

            await session.commit()

    return created_ids


async def detector_loop(
    get_scenario_id=None,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Run detector evaluation every 5 / TIME_SCALE seconds."""
    while stop_event is None or not stop_event.is_set():
        settings = get_settings()
        interval = max(0.2, 5.0 / max(0.1, settings.time_scale))
        scenario_id = get_scenario_id() if get_scenario_id is not None else None
        try:
            await run_detector_once(active_scenario_id=scenario_id)
        except Exception as exc:
            logger.warning("Detector loop error: %s", exc)
        await asyncio.sleep(interval)
