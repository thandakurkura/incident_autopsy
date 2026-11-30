"""Deterministic post-remediation recovery Validator (docs/design_doc.md Section 4.4)."""

import asyncio
import time

import httpx

from control_plane.config import get_settings
from control_plane.db.models import ServiceRecord
from control_plane.db.session import get_session_factory
from control_plane.env_controller.controller import EnvController


class Validator:
    """Validates continuous service health recovery after remediation."""

    @staticmethod
    def is_sample_healthy(
        sample: dict,
        baseline: dict,
        memory_limit_mb: float = 512.0,
    ) -> bool:
        """Return True iff sample satisfies error, latency, and memory thresholds."""
        err_ok = float(sample["error_rate"]) <= max(0.01, 1.5 * float(baseline["error_rate"]))
        p95_ok = float(sample["p95_ms"]) <= max(
            float(baseline["p95_ms"]) + 25.0,
            1.5 * float(baseline["p95_ms"]),
        )
        mem_ok = float(sample["memory_mb"]) < 0.8 * float(memory_limit_mb)
        return err_ok and p95_ok and mem_ok

    def __init__(self, database_url: str | None = None) -> None:
        self.database_url = database_url

    async def validate_service(self, service: str) -> bool:
        """Wait settle grace period, then verify continuous health over validation window."""
        settings = get_settings()
        scale = max(0.1, settings.time_scale)
        settle_sec = 5.0 / scale
        window_sec = max(0.2, settings.validation_window_sec / scale)
        timeout_sec = max(window_sec + 1.0, 90.0 / scale)
        poll_interval = max(0.1, min(2.0, 2.0 / scale))

        await asyncio.sleep(settle_sec)

        session_factory = get_session_factory(self.database_url)
        async with session_factory() as session:
            svc = await session.get(ServiceRecord, service)
            baseline = {
                "error_rate": float(svc.baseline_err) if svc else 0.005,
                "p95_ms": float(svc.baseline_p95) if svc else 45.0,
            }

        svc_url = EnvController.service_url(service)
        deadline = time.monotonic() + timeout_sec
        healthy_since: float | None = None

        async with httpx.AsyncClient(timeout=2.0) as client:
            while time.monotonic() < deadline:
                sample: dict | None = None
                try:
                    resp = await client.get(f"{svc_url}/metrics")
                    if resp.status_code == 200:
                        sample = resp.json()
                except httpx.HTTPError:
                    sample = None

                if sample is not None and self.is_sample_healthy(sample, baseline):
                    now = time.monotonic()
                    if healthy_since is None:
                        healthy_since = now
                    if (now - healthy_since) >= window_sec:
                        return True
                else:
                    healthy_since = None

                await asyncio.sleep(poll_interval)

        return False
