"""Shared pytest fixtures for Incident Autopsy blind contract tests."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Return the repository root directory."""
    return Path(__file__).resolve().parent.parent


@pytest.fixture()
def isolated_db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Provide an isolated temporary SQLite path via DATABASE_URL."""
    db_file = tmp_path / "test_autopsy.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    return db_file


@pytest.fixture()
def resolve_db_path(repo_root: Path, isolated_db_path: Path):
    """Return a callable that resolves the SQLite database file created on startup."""

    def _resolve() -> Path:
        if isolated_db_path.exists():
            return isolated_db_path
        env_url = os.environ.get("DATABASE_URL", "")
        if env_url.startswith("sqlite"):
            raw_path = env_url.split(":///", maxsplit=1)[-1]
            candidate = Path(raw_path)
            if not candidate.is_absolute():
                candidate = repo_root / candidate
            if candidate.exists():
                return candidate
        return repo_root / "data" / "autopsy.db"

    return _resolve
