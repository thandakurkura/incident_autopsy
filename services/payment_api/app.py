"""FastAPI application for payment-api with pool multiplier, ring buffer, and fault modes."""

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from datetime import UTC, datetime
import os
import time
import uuid

from fastapi import HTTPException, Request
import httpx

from services.common.app_factory import ServiceRuntime, create_service_app, is_shadow_request

DEFAULT_ENV = {
    "DB_POOL_SIZE": "20",
    "REPLICAS": "1",
    "FRAUD_TIMEOUT_MS": "1000",
    "FRAUD_CIRCUIT_BREAKER": "off",
}

RECENT_REQUESTS: deque[dict] = deque(maxlen=500)
_POOL_SEMAPHORE: asyncio.Semaphore = asyncio.Semaphore(20)
_HTTP_CLIENT: httpx.AsyncClient | None = None


def _sync_pool_config(runtime: ServiceRuntime) -> None:
    global _POOL_SEMAPHORE
    db_pool_size = max(1, int(runtime.env.get("DB_POOL_SIZE", "20")))
    replicas = max(1, int(runtime.env.get("REPLICAS", "1")))
    effective_pool = db_pool_size * replicas
    runtime.replicas = replicas
    runtime.pool_size = effective_pool
    _POOL_SEMAPHORE = asyncio.Semaphore(effective_pool)


def _on_restart(runtime: ServiceRuntime) -> None:
    _sync_pool_config(runtime)


@asynccontextmanager
async def _lifespan(_app):
    global _HTTP_CLIENT
    _HTTP_CLIENT = httpx.AsyncClient(timeout=5.0)
    try:
        yield
    finally:
        if _HTTP_CLIENT is not None:
            await _HTTP_CLIENT.aclose()
            _HTTP_CLIENT = None


app = create_service_app(
    "payment-api",
    default_version="v1.3.2",
    default_env=DEFAULT_ENV,
    on_config_change=_sync_pool_config,
    on_restart=_on_restart,
)
app.router.lifespan_context = _lifespan


@app.get("/admin/recent-requests")
async def recent_requests(limit: int = 500) -> dict[str, list[dict]]:
    bounded = max(1, min(500, limit))
    items = list(RECENT_REQUESTS)[-bounded:]
    return {"requests": items}


async def _handle_payment(request: Request) -> dict:
    runtime: ServiceRuntime = app.state.runtime
    shadow = is_shadow_request(request.headers)
    trace_id = uuid.uuid4().hex[:12]

    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            payload = {"raw": payload}
    except Exception:
        payload = {}

    if not shadow:
        RECENT_REQUESTS.append(
            {
                "ts": datetime.now(UTC).isoformat(),
                "method": request.method,
                "path": request.url.path,
                "payload": payload,
            }
        )

    start = time.perf_counter()
    is_error = False
    try:
        if runtime.fault_type == "memory_leak" and not shadow:
            leak_step = float(runtime.fault_params.get("leak_mb_per_req", 30.0))
            runtime.memory_mb = min(512.0, runtime.memory_mb + leak_step)

        if runtime.memory_mb >= 480.0:
            is_error = True
            runtime.logs.emit(
                "ERROR",
                f"OOMError: memory_mb={runtime.memory_mb:.1f} exceeded 480.0 MB threshold",
                trace_id=trace_id,
                fields={"memory_mb": runtime.memory_mb},
            )
            raise HTTPException(status_code=503, detail="Out of memory")

        acquired = False
        try:
            await asyncio.wait_for(_POOL_SEMAPHORE.acquire(), timeout=0.08)
            acquired = True
        except TimeoutError as exc:
            is_error = True
            runtime.logs.emit(
                "ERROR",
                f"DB connection pool exhausted: pool_in_use={runtime.pool_in_use} "
                f"pool_size={runtime.pool_size}",
                trace_id=trace_id,
                fields={"pool_in_use": runtime.pool_in_use, "pool_size": runtime.pool_size},
            )
            raise HTTPException(status_code=503, detail="DB connection pool exhausted") from exc

        try:
            if not shadow:
                runtime.pool_in_use += 1

            headers = {"X-Shadow-Traffic": "true"} if shadow else {}
            fraud_url = os.getenv("FRAUD_SVC_URL", "http://localhost:8002")
            ledger_url = os.getenv("LEDGER_DB_URL", "http://localhost:8003")
            circuit_breaker = runtime.env.get("FRAUD_CIRCUIT_BREAKER", "off").lower() == "on"
            fraud_timeout_s = max(0.05, int(runtime.env.get("FRAUD_TIMEOUT_MS", "1000")) / 1000.0)

            client = _HTTP_CLIENT or httpx.AsyncClient(timeout=5.0)
            close_local = _HTTP_CLIENT is None
            try:
                if not circuit_breaker:
                    try:
                        resp = await client.post(
                            f"{fraud_url}/check",
                            json=payload,
                            headers=headers,
                            timeout=fraud_timeout_s,
                        )
                        if resp.status_code >= 500:
                            is_error = True
                            raise HTTPException(status_code=502, detail="fraud-svc error")
                    except httpx.TimeoutException as exc:
                        is_error = True
                        runtime.logs.emit(
                            "ERROR",
                            f"fraud-svc timeout after {int(fraud_timeout_s * 1000)}ms",
                            trace_id=trace_id,
                        )
                        raise HTTPException(status_code=504, detail="fraud-svc timeout") from exc
                    except httpx.HTTPError:
                        # Dependency may be offline in isolated unit tests; degrade gracefully.
                        pass

                try:
                    db_resp = await client.post(
                        f"{ledger_url}/query",
                        json={"op": "insert_payment", "trace_id": trace_id},
                        headers=headers,
                        timeout=2.0,
                    )
                    if db_resp.status_code >= 500:
                        is_error = True
                        raise HTTPException(status_code=502, detail="ledger-db error")
                except httpx.HTTPError:
                    # Keep pool slot occupied briefly to simulate DB roundtrip in isolated mode.
                    await asyncio.sleep(0.05)

                if runtime.pool_size <= 4:
                    await asyncio.sleep(0.12)
            finally:
                if close_local:
                    await client.aclose()
        finally:
            if acquired:
                if not shadow:
                    runtime.pool_in_use = max(0, runtime.pool_in_use - 1)
                _POOL_SEMAPHORE.release()

        if not shadow:
            runtime.logs.emit("INFO", f"Payment processed trace_id={trace_id}", trace_id=trace_id)
        return {"status": "ok", "trace_id": trace_id, "shadow": shadow}
    finally:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        if not shadow:
            runtime.metrics.record(elapsed_ms, is_error)


@app.post("/pay")
async def pay(request: Request) -> dict:
    return await _handle_payment(request)


@app.post("/payments")
async def payments(request: Request) -> dict:
    return await _handle_payment(request)
