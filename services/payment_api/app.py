"""FastAPI application for payment-api (Phase 0 scaffold)."""

from services.common.app_factory import create_service_app

app = create_service_app("payment-api", default_version="v1.3.2")
