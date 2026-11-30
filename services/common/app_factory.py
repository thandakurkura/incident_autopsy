"""Shared FastAPI application factory for simulated microservices."""

import os

from fastapi import FastAPI


def create_service_app(service_name: str, default_version: str = "v1.0.0") -> FastAPI:
    """Create a FastAPI app with a standard /health endpoint."""
    resolved_name = os.getenv("SERVICE_NAME", service_name)
    resolved_version = os.getenv("SERVICE_VERSION", default_version)

    app = FastAPI(title=f"Incident Autopsy - {resolved_name}", version=resolved_version)
    app.state.service_name = resolved_name
    app.state.version = resolved_version

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {
            "status": "ok",
            "service": app.state.service_name,
            "version": app.state.version,
        }

    return app
