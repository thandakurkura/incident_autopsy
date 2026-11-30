"""FastAPI application for fraud-svc (Phase 0 scaffold)."""

from services.common.app_factory import create_service_app

app = create_service_app("fraud-svc", default_version="v1.1.0")
