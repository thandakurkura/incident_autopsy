"""Isolated Shadow Tester (docs/prd.md Section 4.4 & design_doc.md Section 5.1)."""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import httpx

from control_plane.config import get_settings
from control_plane.db.models import ActionRecord, IncidentEventRecord, ShadowTestRecord
from control_plane.db.session import db_write_lock, get_session_factory
from control_plane.env_controller.controller import EnvController
from control_plane.schemas import ActionProposal, ShadowMetrics, ShadowTestResult


def evaluate_shadow_metrics(before: ShadowMetrics, after: ShadowMetrics) -> tuple[bool, str]:
    """Check Shadow Tester pass criteria against before/after metrics."""
    err_abs_ok = after.error_rate < 0.02
    err_rel_ok = after.error_rate <= 0.5 * before.error_rate
    lat_ok = after.p95_ms <= before.p95_ms * 1.05
    passed = err_abs_ok and err_rel_ok and lat_ok
    if passed:
        return True, (
            f"Shadow test passed: error_rate {before.error_rate:.3f}->{after.error_rate:.3f}, "
            f"p95_ms {before.p95_ms:.1f}->{after.p95_ms:.1f}"
        )
    reasons: list[str] = []
    if not err_abs_ok:
        reasons.append(f"after.error_rate={after.error_rate:.3f} >= 0.02")
    if not err_rel_ok:
        reasons.append(
            f"after.error_rate={after.error_rate:.3f} > 0.5 * before={before.error_rate:.3f}"
        )
    if not lat_ok:
        reasons.append(
            f"after.p95_ms={after.p95_ms:.1f} > 1.05 * before={before.p95_ms:.1f}"
        )
    return False, f"Shadow test failed: {'; '.join(reasons)}"


class ShadowTester:
    """Clones live config & volatile state to shadow twin and replays recorded traffic."""

    def __init__(
        self,
        env_controller: EnvController | None = None,
        database_url: str | None = None,
    ) -> None:
        self.database_url = database_url
        self.env_controller = env_controller or EnvController(database_url=database_url)

    async def _emit_progress(
        self,
        incident_id: int,
        phase: str,
        payload: dict,
        on_progress: Callable[[dict], Awaitable[None]] | None = None,
    ) -> None:
        event_payload = {"phase": phase, **payload}
        now = datetime.now(UTC).isoformat()
        session_factory = get_session_factory(self.database_url)
        async with db_write_lock:
            async with session_factory() as session:
                session.add(
                    IncidentEventRecord(
                        incident_id=incident_id,
                        ts=now,
                        actor="shadow_tester",
                        type="shadow_progress",
                        payload_json=json.dumps(event_payload),
                    )
                )
                await session.commit()
        if on_progress is not None:
            await on_progress(event_payload)

    async def _replay_batch(
        self,
        client: httpx.AsyncClient,
        shadow_url: str,
        requests_batch: list[dict],
    ) -> ShadowMetrics:
        latencies: list[float] = []
        errors = 0
        start = time.perf_counter()
        headers = {"X-Shadow-Traffic": "true"}

        async def _send_one(req: dict) -> None:
            nonlocal errors
            method = str(req.get("method", "POST")).upper()
            path = str(req.get("path", "/pay"))
            payload = req.get("payload", {"amount": 42.0, "currency": "USD"})
            t0 = time.perf_counter()
            try:
                resp = await client.request(
                    method,
                    f"{shadow_url}{path}",
                    json=payload,
                    headers=headers,
                )
                if resp.status_code >= 500:
                    errors += 1
            except httpx.HTTPError:
                errors += 1
            latencies.append((time.perf_counter() - t0) * 1000.0)

        await asyncio.gather(*[_send_one(r) for r in requests_batch])
        total_sec = max(0.05, time.perf_counter() - start)
        count = max(1, len(requests_batch))
        ordered = sorted(latencies) if latencies else [0.0]
        p95_idx = min(len(ordered) - 1, max(0, int(0.95 * (len(ordered) - 1))))

        memory_mb = 120.0
        try:
            m_resp = await client.get(f"{shadow_url}/metrics")
            if m_resp.status_code == 200:
                memory_mb = float(m_resp.json().get("memory_mb", 120.0))
        except httpx.HTTPError:
            pass

        return ShadowMetrics(
            rps=round(count / total_sec, 2),
            error_rate=round(errors / count, 4),
            p95_ms=round(ordered[p95_idx], 2),
            memory_mb=round(memory_mb, 2),
        )

    async def run_shadow_test(
        self,
        incident_id: int,
        action_id: int,
        proposal: ActionProposal,
        on_progress: Callable[[dict], Awaitable[None]] | None = None,
    ) -> ShadowTestResult:
        """Clone state to payment-api-shadow, replay before/after, and persist results."""
        settings = get_settings()
        prod_url = settings.payment_api_url
        shadow_url = settings.payment_shadow_url

        live_cfg = await self.env_controller.get_current_config("payment-api", shadow=False)
        live_memory = float(live_cfg.get("memory_mb", 120.0))

        async with httpx.AsyncClient(timeout=3.0) as client:
            await client.post(
                f"{shadow_url}/admin/config",
                json={"version": live_cfg["version"], "env": live_cfg["env"]},
            )
            await client.post(
                f"{shadow_url}/admin/state",
                json={"memory_mb": live_memory},
            )

            rec_resp = await client.get(f"{prod_url}/admin/recent-requests", params={"limit": 500})
            recent = (
                rec_resp.json().get("requests", []) if rec_resp.status_code == 200 else []
            )
            batch = recent[-25:] if recent else [
                {"method": "POST", "path": "/pay", "payload": {"amount": 42.0}}
                for _ in range(10)
            ]

            await self._emit_progress(
                incident_id, "before_replay", {"count": len(batch)}, on_progress
            )
            before = await self._replay_batch(client, shadow_url, batch)

            await self.env_controller.apply_action(proposal, shadow=True)

            await self._emit_progress(
                incident_id,
                "after_replay",
                {"action": proposal.action_type.value, "count": len(batch)},
                on_progress,
            )
            after = await self._replay_batch(client, shadow_url, batch)

        passed, reason = evaluate_shadow_metrics(before, after)
        now = datetime.now(UTC).isoformat()
        session_factory = get_session_factory(self.database_url)
        async with db_write_lock:
            async with session_factory() as session:
                session.add(
                    ShadowTestRecord(
                        action_id=action_id,
                        before_json=before.model_dump_json(),
                        after_json=after.model_dump_json(),
                        passed=1 if passed else 0,
                        created_at=now,
                    )
                )
                act = await session.get(ActionRecord, action_id)
                if act is not None:
                    act.status = "shadow_passed" if passed else "shadow_failed"
                await session.commit()

        await self._emit_progress(
            incident_id,
            "completed",
            {"passed": passed, "reason": reason},
            on_progress,
        )
        return ShadowTestResult(passed=passed, before=before, after=after, reason=reason)
