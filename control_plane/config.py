"""Configuration settings loaded from environment variables."""

import os

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for the control plane."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    replay_mode: bool = False
    dry_run: bool = False
    time_scale: float = 1.0
    validation_window_sec: int = 30
    demo_token: str = "demo-secret"
    database_url: str = "sqlite+aiosqlite:///./data/autopsy.db"

    payment_api_url: str = "http://localhost:8001"
    fraud_svc_url: str = "http://localhost:8002"
    ledger_db_url: str = "http://localhost:8003"
    loadgen_url: str = "http://localhost:8004"
    payment_shadow_url: str = "http://localhost:8005"

    @model_validator(mode="after")
    def _default_offline_replay(self) -> "Settings":
        os.makedirs("data", exist_ok=True)
        if not self.gemini_api_key.strip():
            self.replay_mode = True
        return self


def get_settings() -> Settings:
    """Return fresh application settings from the current environment."""
    return Settings()
