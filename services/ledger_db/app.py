"""FastAPI application for ledger-db (Phase 0 scaffold)."""

from services.common.app_factory import create_service_app

app = create_service_app("ledger-db", default_version="v1.2.0")
