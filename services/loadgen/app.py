"""FastAPI application for loadgen (Phase 0 scaffold)."""

from services.common.app_factory import create_service_app

app = create_service_app("loadgen", default_version="v1.0.0")
