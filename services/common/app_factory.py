"""Shared FastAPI application factory and admin endpoints for simulated microservices."""

from collections.abc import Callable
from dataclasses import dataclass, field
import os

from fastapi import FastAPI
from pydantic import BaseModel

from services.common.logging_utils import LogBuffer
from services.common.metrics_store import MetricsStore


class ConfigPayload(BaseModel):
    version: str
    env: dict[str, str] = {}


class FaultPayload(BaseModel):
    fault_type: str
    params: dict = {}


class StatePayload(BaseModel):
    memory_mb: float


@dataclass
class ServiceRuntime:
    """Mutable runtime state shared across service routes."""

    service_name: str
    version: str
    env: dict[str, str] = field(default_factory=dict)
    memory_mb: float = 120.0
    pool_in_use: int = 0
    pool_size: int = 20
    replicas: int = 1
    fault_type: str = "none"
    fault_params: dict = field(default_factory=dict)
    metrics: MetricsStore = field(default_factory=MetricsStore)
    logs: LogBuffer = field(init=False)
    on_config_change: Callable[["ServiceRuntime"], None] | None = None
    on_restart: Callable[["ServiceRuntime"], None] | None = None

    def __post_init__(self) -> None:
        self.logs = LogBuffer(service_name=self.service_name)


def is_shadow_request(headers: dict[str, str] | object) -> bool:
    """Return True if X-Shadow-Traffic: true header is present (case-insensitive)."""
    getter = getattr(headers, "get", None)
    if getter is None:
        return False
    val = getter("x-shadow-traffic") or getter("X-Shadow-Traffic") or ""
    return str(val).strip().lower() == "true"


def create_service_app(
    service_name: str,
    default_version: str = "v1.0.0",
    default_env: dict[str, str] | None = None,
    on_config_change: Callable[[ServiceRuntime], None] | None = None,
    on_restart: Callable[[ServiceRuntime], None] | None = None,
) -> FastAPI:
    """Create a FastAPI app with standard /health, /metrics, and /admin/* endpoints."""
    resolved_name = os.getenv("SERVICE_NAME", service_name)
    resolved_version = os.getenv("SERVICE_VERSION", default_version)

    runtime = ServiceRuntime(
        service_name=resolved_name,
        version=resolved_version,
        env=dict(default_env or {}),
        on_config_change=on_config_change,
        on_restart=on_restart,
    )
    if on_config_change is not None:
        on_config_change(runtime)

    app = FastAPI(title=f"Incident Autopsy - {resolved_name}", version=resolved_version)
    app.state.service_name = resolved_name
    app.state.version = resolved_version
    app.state.runtime = runtime

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {
            "status": "ok",
            "service": runtime.service_name,
            "version": runtime.version,
        }

    @app.get("/metrics")
    async def metrics() -> dict[str, float | int | str]:
        return {
            "rps": runtime.metrics.rps(),
            "error_rate": runtime.metrics.error_rate(),
            "p50_ms": runtime.metrics.percentile(50),
            "p95_ms": runtime.metrics.percentile(95),
            "memory_mb": round(runtime.memory_mb, 2),
            "pool_in_use": runtime.pool_in_use,
            "pool_size": runtime.pool_size,
            "replicas": runtime.replicas,
            "version": runtime.version,
        }

    @app.post("/admin/config")
    async def admin_config(payload: ConfigPayload) -> dict:
        runtime.version = payload.version
        app.state.version = payload.version
        runtime.env.update({str(k): str(v) for k, v in payload.env.items()})
        if runtime.on_config_change is not None:
            runtime.on_config_change(runtime)
        runtime.logs.emit(
            "INFO",
            f"Config applied: version={runtime.version} env={runtime.env}",
            fields={"version": runtime.version, "env": runtime.env},
        )
        return {
            "applied": True,
            "version": runtime.version,
            "env": dict(runtime.env),
        }

    @app.post("/admin/restart")
    async def admin_restart() -> dict:
        runtime.memory_mb = 120.0
        runtime.pool_in_use = 0
        if runtime.fault_type == "memory_leak":
            runtime.fault_type = "none"
            runtime.fault_params = {}
        runtime.metrics.reset()
        if runtime.on_restart is not None:
            runtime.on_restart(runtime)
        runtime.logs.emit("INFO", f"Service {runtime.service_name} restarted; memory_mb=120.0")
        return {"restarted": True, "memory_mb": runtime.memory_mb}

    @app.post("/admin/fault")
    async def admin_fault(payload: FaultPayload) -> dict[str, bool]:
        if payload.fault_type in ("none", "clear", ""):
            runtime.fault_type = "none"
            runtime.fault_params = {}
            runtime.logs.emit("INFO", f"Fault cleared on {runtime.service_name}")
            return {"fault_active": False}
        runtime.fault_type = payload.fault_type
        runtime.fault_params = dict(payload.params)
        runtime.logs.emit(
            "WARN",
            f"Fault injected: {payload.fault_type}",
            fields={"fault_type": payload.fault_type, "params": payload.params},
        )
        return {"fault_active": True}

    @app.post("/admin/state")
    async def admin_state(payload: StatePayload) -> dict:
        runtime.memory_mb = float(payload.memory_mb)
        return {"updated": True, "memory_mb": runtime.memory_mb}

    @app.get("/admin/logs")
    async def admin_logs(since_seq: int = 0, limit: int = 200) -> dict[str, list[dict]]:
        return {"logs": runtime.logs.since(since_seq=since_seq, limit=limit)}

    return app
