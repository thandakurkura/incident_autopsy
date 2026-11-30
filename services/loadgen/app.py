"""FastAPI application for loadgen with /admin/load synthetic traffic generator."""

import asyncio
import os
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from pydantic import BaseModel

from services.common.app_factory import create_service_app


class LoadPayload(BaseModel):
    rps: int
    duration_sec: int | None = None


_LOAD_STATE = {
    "rps": 5,
    "expires_at": None,
}
_WORKER_TASK: asyncio.Task | None = None


async def _traffic_loop(app: FastAPI) -> None:
    target_url = os.getenv("TARGET_URL", "http://localhost:8001")
    async with httpx.AsyncClient(timeout=2.0) as client:
        while True:
            expires_at = _LOAD_STATE["expires_at"]
            if expires_at is not None and time.monotonic() >= expires_at:
                _LOAD_STATE["rps"] = 5
                _LOAD_STATE["expires_at"] = None

            rps = max(0, int(_LOAD_STATE["rps"]))
            if rps == 0:
                await asyncio.sleep(0.25)
                continue

            batch_start = time.perf_counter()
            tasks = [
                client.post(f"{target_url}/pay", json={"amount": 42.0, "currency": "USD"})
                for _ in range(rps)
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for res in results:
                is_err = isinstance(res, Exception) or getattr(res, "status_code", 500) >= 500
                app.state.runtime.metrics.record(25.0, is_err)

            elapsed = time.perf_counter() - batch_start
            await asyncio.sleep(max(0.05, 1.0 - elapsed))


@asynccontextmanager
async def _lifespan(app: FastAPI):
    global _WORKER_TASK
    _WORKER_TASK = asyncio.create_task(_traffic_loop(app))
    try:
        yield
    finally:
        if _WORKER_TASK is not None:
            _WORKER_TASK.cancel()
            try:
                await _WORKER_TASK
            except asyncio.CancelledError:
                pass
            _WORKER_TASK = None


app = create_service_app("loadgen", default_version="v1.0.0")
app.router.lifespan_context = _lifespan


@app.post("/admin/load")
async def admin_load(payload: LoadPayload) -> dict[str, int]:
    rps = max(0, int(payload.rps))
    _LOAD_STATE["rps"] = rps
    if payload.duration_sec is not None and payload.duration_sec > 0:
        _LOAD_STATE["expires_at"] = time.monotonic() + payload.duration_sec
    else:
        _LOAD_STATE["expires_at"] = None
    app.state.runtime.logs.emit("INFO", f"Loadgen RPS set to {rps}")
    return {"rps": rps}
