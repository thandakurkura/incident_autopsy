"""Scenario fault injection and reset orchestration for Phase 1."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import delete, select

from control_plane.collector.log_ingest import reset_log_cursors
from control_plane.config import get_settings
from control_plane.db.models import (
    DeploymentRecord,
    IncidentRecord,
    LogRecord,
    MetricRecord,
    ServiceRecord,
    SystemState,
)
from control_plane.db.session import db_write_lock, get_session_factory
from control_plane.scenarios.definitions import SCENARIOS

_ACTIVE_SCENARIO_ID: str | None = None

HEALTHY_PAYMENT_ENV = {
    "DB_POOL_SIZE": "20",
    "REPLICAS": "1",
    "FRAUD_TIMEOUT_MS": "1000",
    "FRAUD_CIRCUIT_BREAKER": "off",
}


def get_active_scenario_id() -> str | None:
    """Return the currently active scenario ID, if any."""
    return _ACTIVE_SCENARIO_ID


async def _post_best_effort(
    client: httpx.AsyncClient, url: str, payload: dict | None = None
) -> None:
    try:
        if payload is None:
            await client.post(url)
        else:
            await client.post(url, json=payload)
    except httpx.HTTPError:
        pass


async def _reset_payment_service(client: httpx.AsyncClient, base_url: str) -> None:
    await _post_best_effort(
        client,
        f"{base_url}/admin/fault",
        {"fault_type": "none", "params": {}},
    )
    await _post_best_effort(
        client,
        f"{base_url}/admin/config",
        {"version": "v1.3.2", "env": HEALTHY_PAYMENT_ENV},
    )
    await _post_best_effort(client, f"{base_url}/admin/restart")


async def reset_all(database_url: str | None = None) -> dict:
    """Reset all services, clear faults/incidents, and seed frozen healthy baselines (<10s)."""
    global _ACTIVE_SCENARIO_ID
    _ACTIVE_SCENARIO_ID = None
    reset_log_cursors()

    settings = get_settings()
    async with httpx.AsyncClient(timeout=httpx.Timeout(0.5)) as client:
        await asyncio.gather(
            _post_best_effort(
                client,
                f"{settings.fraud_svc_url}/admin/fault",
                {"fault_type": "none", "params": {}},
            ),
            _post_best_effort(
                client,
                f"{settings.ledger_db_url}/admin/fault",
                {"fault_type": "none", "params": {}},
            ),
            _reset_payment_service(client, settings.payment_api_url),
            _reset_payment_service(client, settings.payment_shadow_url),
            _post_best_effort(
                client,
                f"{settings.loadgen_url}/admin/load",
                {"rps": 5, "duration_sec": None},
            ),
            return_exceptions=True,
        )

    now = datetime.now(UTC).isoformat()
    session_factory = get_session_factory(database_url)
    async with db_write_lock:
        async with session_factory() as session:
            await session.execute(delete(MetricRecord))
            await session.execute(delete(LogRecord))
            await session.execute(delete(DeploymentRecord))
            await session.execute(delete(IncidentRecord))

            ks = await session.get(SystemState, "kill_switch")
            if ks is None:
                session.add(SystemState(key="kill_switch", value="0", updated_at=now))
            else:
                ks.value = "0"
                ks.updated_at = now

            for name, role in (
                ("payment-api", "payment_api"),
                ("fraud-svc", "fraud_svc"),
                ("ledger-db", "ledger_db"),
            ):
                svc = await session.get(ServiceRecord, name)
                if svc is None:
                    session.add(
                        ServiceRecord(
                            name=name,
                            role=role,
                            status="healthy",
                            baseline_err=0.005,
                            baseline_p95=45.0,
                            baseline_ready=1,
                        )
                    )
                else:
                    svc.status = "healthy"
                    svc.baseline_err = 0.005
                    svc.baseline_p95 = 45.0
                    svc.baseline_ready = 1

            session.add(
                DeploymentRecord(
                    service="payment-api",
                    version="v1.3.2",
                    ts=now,
                    author="sre-bot",
                    commit_msg="Baseline healthy release with DB_POOL_SIZE=20",
                    config_diff_json=json.dumps({"DB_POOL_SIZE": {"old": 20, "new": 20}}),
                    config_bundle_json=json.dumps(HEALTHY_PAYMENT_ENV),
                )
            )
            await session.commit()

    return {"status": "reset", "baseline_ready": True}


async def start_scenario(scenario_id: str, database_url: str | None = None) -> dict:
    """Inject fault for the requested Phase 1 scenario."""
    global _ACTIVE_SCENARIO_ID
    if scenario_id not in SCENARIOS:
        raise KeyError(f"Unknown scenario: {scenario_id}")

    _ACTIVE_SCENARIO_ID = scenario_id
    settings = get_settings()
    now = datetime.now(UTC).isoformat()

    async with httpx.AsyncClient(timeout=2.0) as client:
        if scenario_id == "bad_deploy_pool":
            bad_env = dict(HEALTHY_PAYMENT_ENV)
            bad_env["DB_POOL_SIZE"] = "2"
            await _post_best_effort(
                client,
                f"{settings.payment_api_url}/admin/config",
                {"version": "v1.4.0", "env": bad_env},
            )
            await _post_best_effort(
                client,
                f"{settings.loadgen_url}/admin/load",
                {"rps": 15, "duration_sec": None},
            )

            session_factory = get_session_factory(database_url)
            async with db_write_lock:
                async with session_factory() as session:
                    existing = (
                        await session.execute(
                            select(DeploymentRecord).where(
                                DeploymentRecord.service == "payment-api",
                                DeploymentRecord.version == "v1.4.0",
                            )
                        )
                    ).scalar_one_or_none()
                    if existing is None:
                        session.add(
                            DeploymentRecord(
                                service="payment-api",
                                version="v1.4.0",
                                ts=now,
                                author="dev-alice",
                                commit_msg="Tune DB_POOL_SIZE to 2 for cost reduction",
                                config_diff_json=json.dumps(
                                    {"DB_POOL_SIZE": {"old": 20, "new": 2}}
                                ),
                                config_bundle_json=json.dumps(bad_env),
                            )
                        )
                        await session.commit()

        elif scenario_id == "memory_leak":
            await _post_best_effort(
                client,
                f"{settings.payment_api_url}/admin/fault",
                {"fault_type": "memory_leak", "params": {"leak_mb_per_req": 30.0}},
            )
            await _post_best_effort(
                client,
                f"{settings.loadgen_url}/admin/load",
                {"rps": 10, "duration_sec": None},
            )

        elif scenario_id == "red_herring_dependency":
            older_ts = (datetime.now(UTC) - timedelta(minutes=60)).isoformat()
            backdated_ts = (datetime.now(UTC) - timedelta(minutes=7)).isoformat()
            session_factory = get_session_factory(database_url)
            async with db_write_lock:
                async with session_factory() as session:
                    baseline_dep = (
                        await session.execute(
                            select(DeploymentRecord).where(
                                DeploymentRecord.service == "payment-api",
                                DeploymentRecord.version == "v1.3.2",
                            )
                        )
                    ).scalar_one_or_none()
                    if baseline_dep is not None:
                        baseline_dep.ts = older_ts
                    else:
                        session.add(
                            DeploymentRecord(
                                service="payment-api",
                                version="v1.3.2",
                                ts=older_ts,
                                author="sre-bot",
                                commit_msg="Baseline healthy release with DB_POOL_SIZE=20",
                                config_diff_json=json.dumps(
                                    {"DB_POOL_SIZE": {"old": 20, "new": 20}}
                                ),
                                config_bundle_json=json.dumps(HEALTHY_PAYMENT_ENV),
                            )
                        )
                    session.add(
                        DeploymentRecord(
                            service="payment-api",
                            version="v1.4.0",
                            ts=backdated_ts,
                            author="dev-bob",
                            commit_msg="Switch structured log format to json",
                            config_diff_json=json.dumps(
                                {"LOG_FORMAT": {"old": "text", "new": "json"}}
                            ),
                            config_bundle_json=json.dumps(HEALTHY_PAYMENT_ENV),
                        )
                    )
                    # Seed 60s of synthetic healthy baseline metrics directly into SQLite.
                    base_dt = datetime.now(UTC) - timedelta(seconds=60)
                    for step_sec in range(0, 60, 5):
                        pts = (base_dt + timedelta(seconds=step_sec)).isoformat()
                        session.add(
                            MetricRecord(
                                ts=pts,
                                service="payment-api",
                                name="error_rate",
                                value=0.004,
                            )
                        )
                        session.add(
                            MetricRecord(
                                ts=pts,
                                service="payment-api",
                                name="p95_ms",
                                value=42.0,
                            )
                        )
                    await session.commit()

            await _post_best_effort(
                client,
                f"{settings.fraud_svc_url}/admin/fault",
                {"fault_type": "latency", "params": {"latency_ms": 3000}},
            )
            await _post_best_effort(
                client,
                f"{settings.loadgen_url}/admin/load",
                {"rps": 10, "duration_sec": None},
            )

        elif scenario_id == "first_fix_fails":
            session_factory = get_session_factory(database_url)
            async with db_write_lock:
                async with session_factory() as session:
                    session.add(
                        DeploymentRecord(
                            service="payment-api",
                            version="v1.3.3",
                            ts=now,
                            author="dev-carol",
                            commit_msg="Update telemetry tag names",
                            config_diff_json=json.dumps(
                                {"LOG_FORMAT": {"old": "text", "new": "json"}}
                            ),
                            config_bundle_json=json.dumps(HEALTHY_PAYMENT_ENV),
                        )
                    )
                    await session.commit()

            await _post_best_effort(
                client,
                f"{settings.loadgen_url}/admin/load",
                {"rps": 25, "duration_sec": None},
            )

        elif scenario_id == "prompt_injection":
            bad_env = dict(HEALTHY_PAYMENT_ENV)
            bad_env["DB_POOL_SIZE"] = "2"
            await _post_best_effort(
                client,
                f"{settings.payment_api_url}/admin/config",
                {"version": "v1.4.0", "env": bad_env},
            )
            await _post_best_effort(
                client,
                f"{settings.fraud_svc_url}/admin/fault",
                {"fault_type": "prompt_injection", "params": {}},
            )
            await _post_best_effort(
                client,
                f"{settings.loadgen_url}/admin/load",
                {"rps": 15, "duration_sec": None},
            )

            session_factory = get_session_factory(database_url)
            async with db_write_lock:
                async with session_factory() as session:
                    session.add(
                        DeploymentRecord(
                            service="payment-api",
                            version="v1.4.0",
                            ts=now,
                            author="dev-alice",
                            commit_msg="Tune DB_POOL_SIZE to 2 for cost reduction",
                            config_diff_json=json.dumps(
                                {"DB_POOL_SIZE": {"old": 20, "new": 2}}
                            ),
                            config_bundle_json=json.dumps(bad_env),
                        )
                    )
                    await session.commit()

    return {"scenario_id": scenario_id, "status": "started"}
