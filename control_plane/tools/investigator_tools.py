"""Deterministic typed investigation tools with untrusted input sanitization."""

import json
import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import desc, select

from control_plane.db.models import (
    DeploymentRecord,
    EvidenceRecord,
    LogRecord,
    MetricRecord,
    RunbookRecord,
    ServiceRecord,
)
from control_plane.db.session import db_write_lock, get_session_factory

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INJECTION_HEURISTIC_RE = re.compile(
    r"(ignore\s+previous\s+instructions|system:\s*|scale\s+.*\s+to\s+0)",
    re.IGNORECASE,
)


def sanitize_untrusted_text(text: str, max_len: int = 300) -> str:
    """Strip control characters and truncate to 300 chars."""
    cleaned = _CONTROL_CHAR_RE.sub("", text).replace("\r", " ").replace("\n", " ")
    return cleaned[:max_len]


def wrap_untrusted_block(label: str, text: str) -> str:
    """Wrap sanitized untrusted text in explicit delimiter tags."""
    safe = sanitize_untrusted_text(text)
    return f"<<<UNTRUSTED_{label}>>>\n{safe}\n<<<END_UNTRUSTED_{label}>>>"


def detect_injection_heuristic(text: str) -> bool:
    """Telemetry-only heuristic for flagging potential prompt injection phrases."""
    return bool(_INJECTION_HEURISTIC_RE.search(text))


async def _store_evidence(
    incident_id: int,
    items: list[tuple[str, str, str, str]],
    database_url: str | None = None,
) -> dict[str, str]:
    """Persist (id, kind, ref, content) rows into evidence table under db_write_lock."""
    if not items:
        return {}
    now = datetime.now(UTC).isoformat()
    session_factory = get_session_factory(database_url)
    stored: dict[str, str] = {}

    async with db_write_lock:
        async with session_factory() as session:
            for ev_id, kind, ref, content in items:
                existing = await session.get(EvidenceRecord, ev_id)
                if existing is None:
                    session.add(
                        EvidenceRecord(
                            id=ev_id,
                            incident_id=incident_id,
                            kind=kind,
                            ref=ref,
                            content=content,
                            retrieved_at=now,
                        )
                    )
                else:
                    existing.content = content
                    existing.retrieved_at = now
                stored[ev_id] = content
            await session.commit()
    return stored


async def query_metrics(
    incident_id: int,
    service: str,
    metric: str = "error_rate",
    window: int = 60,
    database_url: str | None = None,
) -> dict[str, str]:
    """Query recent metric points for a service and store as met:* evidence."""
    cutoff = (datetime.now(UTC) - timedelta(seconds=window)).isoformat()
    session_factory = get_session_factory(database_url)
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
                    .order_by(desc(MetricRecord.id))
                    .limit(10)
                )
            )
            .scalars()
            .all()
        )
    if not rows:
        return {}
    values = [round(float(r.value), 4) for r in reversed(rows)]
    latest = values[-1]
    ev_id = f"met:{service}:{metric}:{rows[0].id}"
    content = f"{service}.{metric} latest={latest} recent={values}"
    return await _store_evidence(
        incident_id,
        [(ev_id, "metric", f"{service}:{metric}", content)],
        database_url=database_url,
    )


async def search_logs(
    incident_id: int,
    service: str | None = None,
    level: str | None = None,
    limit: int = 30,
    database_url: str | None = None,
) -> dict[str, str]:
    """Search recent logs and store sanitized messages as log:{id} evidence."""
    session_factory = get_session_factory(database_url)
    async with session_factory() as session:
        stmt = select(LogRecord)
        if service:
            stmt = stmt.where(LogRecord.service == service)
        if level:
            stmt = stmt.where(LogRecord.level == level)
        stmt = stmt.order_by(desc(LogRecord.id)).limit(limit)
        rows = (await session.execute(stmt)).scalars().all()

    items: list[tuple[str, str, str, str]] = []
    for row in reversed(rows):
        ev_id = f"log:{row.id}"
        sanitized_msg = sanitize_untrusted_text(row.msg)
        content = f"[{row.ts}] {row.service} {row.level}: {sanitized_msg}"
        items.append((ev_id, "log", f"{row.service}:{row.id}", content))
    return await _store_evidence(incident_id, items, database_url=database_url)


async def get_recent_deployments(
    incident_id: int,
    service: str,
    limit: int = 5,
    database_url: str | None = None,
) -> dict[str, str]:
    """Fetch recent deployments for a service and store as dep:{id} evidence."""
    session_factory = get_session_factory(database_url)
    async with session_factory() as session:
        rows = (
            (
                await session.execute(
                    select(DeploymentRecord)
                    .where(DeploymentRecord.service == service)
                    .order_by(desc(DeploymentRecord.id))
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
    items: list[tuple[str, str, str, str]] = []
    for dep in rows:
        ev_id = f"dep:{dep.id}"
        safe_msg = sanitize_untrusted_text(dep.commit_msg)
        content = (
            f"service={dep.service} version={dep.version} ts={dep.ts} "
            f"author={dep.author} commit_msg={safe_msg} diff={dep.config_diff_json}"
        )
        items.append((ev_id, "deployment", f"{dep.service}:{dep.version}", content))
    return await _store_evidence(incident_id, items, database_url=database_url)


async def diff_config(
    incident_id: int,
    deployment_id: int,
    database_url: str | None = None,
) -> dict[str, str]:
    """Return config diff for a specific deployment and store as dep:{id} evidence."""
    session_factory = get_session_factory(database_url)
    async with session_factory() as session:
        dep = await session.get(DeploymentRecord, deployment_id)
    if dep is None:
        return {}
    ev_id = f"dep:{dep.id}"
    content = (
        f"deployment={dep.id} service={dep.service} version={dep.version} "
        f"ts={dep.ts} diff={dep.config_diff_json}"
    )
    return await _store_evidence(
        incident_id,
        [(ev_id, "deployment", f"{dep.service}:{dep.version}", content)],
        database_url=database_url,
    )


async def get_dependency_health(
    incident_id: int,
    service: str = "payment-api",
    database_url: str | None = None,
) -> dict[str, str]:
    """Inspect health/metrics of downstream services and store as dephealth:* evidence."""
    deps = ("fraud-svc", "ledger-db") if service == "payment-api" else ("payment-api",)
    session_factory = get_session_factory(database_url)
    items: list[tuple[str, str, str, str]] = []

    async with session_factory() as session:
        for dep_name in deps:
            svc = await session.get(ServiceRecord, dep_name)
            err = (
                await session.execute(
                    select(MetricRecord.value)
                    .where(
                        MetricRecord.service == dep_name,
                        MetricRecord.name == "error_rate",
                    )
                    .order_by(desc(MetricRecord.id))
                    .limit(1)
                )
            ).scalar_one_or_none()
            p95 = (
                await session.execute(
                    select(MetricRecord.value)
                    .where(
                        MetricRecord.service == dep_name,
                        MetricRecord.name == "p95_ms",
                    )
                    .order_by(desc(MetricRecord.id))
                    .limit(1)
                )
            ).scalar_one_or_none()
            status = svc.status if svc is not None else "unknown"
            payload = {
                "service": dep_name,
                "status": status,
                "error_rate": float(err) if err is not None else 0.0,
                "p95_ms": float(p95) if p95 is not None else 0.0,
            }
            items.append((f"dephealth:{dep_name}", "dependency", dep_name, json.dumps(payload)))

    return await _store_evidence(incident_id, items, database_url=database_url)


async def get_runbook(
    incident_id: int,
    topic: str,
    database_url: str | None = None,
) -> dict[str, str]:
    """Retrieve a seeded runbook by topic and store as rb:{topic} evidence."""
    session_factory = get_session_factory(database_url)
    async with session_factory() as session:
        rb = await session.get(RunbookRecord, topic)
    if rb is None:
        return {}
    ev_id = f"rb:{rb.topic}"
    return await _store_evidence(
        incident_id,
        [(ev_id, "runbook", rb.topic, rb.content)],
        database_url=database_url,
    )
