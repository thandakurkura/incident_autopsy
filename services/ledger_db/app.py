"""FastAPI application for ledger-db with twin semaphore isolation."""

import asyncio
import random
import time

from fastapi import HTTPException, Request

from services.common.app_factory import create_service_app, is_shadow_request

PROD_SEMAPHORE = asyncio.Semaphore(20)
SHADOW_SEMAPHORE = asyncio.Semaphore(20)

app = create_service_app("ledger-db", default_version="v1.2.0")


@app.post("/query")
async def execute_query(request: Request) -> dict[str, str | bool]:
    runtime = app.state.runtime
    shadow = is_shadow_request(request.headers)
    sem = SHADOW_SEMAPHORE if shadow else PROD_SEMAPHORE
    rng = random.Random(42)

    start = time.perf_counter()
    is_error = False
    try:
        async with sem:
            if not shadow:
                runtime.pool_in_use += 1
            try:
                base_delay_ms = float(runtime.fault_params.get("latency_ms", 12.0))
                if runtime.fault_type == "latency":
                    delay_ms = base_delay_ms
                else:
                    delay_ms = 8.0 + rng.uniform(1.0, 6.0)
                await asyncio.sleep(delay_ms / 1000.0)

                if runtime.fault_type == "error":
                    err_prob = float(runtime.fault_params.get("error_rate", 0.5))
                    if rng.random() < err_prob:
                        is_error = True
                        raise HTTPException(status_code=500, detail="ledger-db query failure")
            finally:
                if not shadow:
                    runtime.pool_in_use = max(0, runtime.pool_in_use - 1)
    finally:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        if not shadow:
            runtime.metrics.record(elapsed_ms, is_error)
            if is_error:
                runtime.logs.emit("ERROR", "ledger-db query failed")

    return {"ok": True, "shadow": shadow}
