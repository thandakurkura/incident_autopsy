"""Async SQLite session management with WAL mode and single-writer lock."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from control_plane.config import get_settings
from control_plane.db.models import Base, RunbookRecord, SystemState

db_write_lock = asyncio.Lock()

_engine_cache: dict[str, AsyncEngine] = {}
_session_factory_cache: dict[str, async_sessionmaker[AsyncSession]] = {}

RUNBOOKS_DIR = Path(__file__).resolve().parent.parent / "runbooks"


def _configure_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def _ensure_sqlite_dir(database_url: str) -> None:
    prefix = "sqlite+aiosqlite:///"
    if database_url.startswith(prefix):
        db_path_str = database_url[len(prefix) :]
        if db_path_str and db_path_str != ":memory:":
            Path(db_path_str).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)


def get_engine(database_url: str | None = None) -> AsyncEngine:
    """Return an AsyncEngine configured for SQLite WAL mode."""
    url = database_url or get_settings().database_url
    if url not in _engine_cache:
        _ensure_sqlite_dir(url)
        engine = create_async_engine(url, future=True)
        event.listen(engine.sync_engine, "connect", _configure_sqlite_pragmas)
        _engine_cache[url] = engine
    return _engine_cache[url]


def get_session_factory(database_url: str | None = None) -> async_sessionmaker[AsyncSession]:
    """Return an async_sessionmaker bound to the configured engine."""
    url = database_url or get_settings().database_url
    if url not in _session_factory_cache:
        engine = get_engine(url)
        _session_factory_cache[url] = async_sessionmaker(
            engine, class_=AsyncSession, expire_on_commit=False
        )
    return _session_factory_cache[url]


def _extract_runbook_title(content: str, fallback_topic: str) -> str:
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip()
    return fallback_topic.replace("_", " ").title()


async def init_db(database_url: str | None = None) -> None:
    """Create all tables, initialize system_state, and seed runbooks."""
    engine = get_engine(database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = get_session_factory(database_url)
    now = datetime.now(UTC).isoformat()

    async with db_write_lock:
        async with session_factory() as session:
            existing_ks = await session.get(SystemState, "kill_switch")
            if existing_ks is None:
                session.add(SystemState(key="kill_switch", value="0", updated_at=now))

            if RUNBOOKS_DIR.exists():
                existing_topics = set(
                    (await session.execute(select(RunbookRecord.topic))).scalars().all()
                )
                for md_path in sorted(RUNBOOKS_DIR.glob("*.md")):
                    topic = md_path.stem
                    content = md_path.read_text(encoding="utf-8")
                    title = _extract_runbook_title(content, topic)
                    if topic in existing_topics:
                        record = await session.get(RunbookRecord, topic)
                        if record is not None:
                            record.title = title
                            record.content = content
                    else:
                        session.add(RunbookRecord(topic=topic, title=title, content=content))

            await session.commit()

    if get_settings().replay_mode:
        from control_plane.llm.golden import seed_golden_recordings

        await seed_golden_recordings(database_url=database_url)
