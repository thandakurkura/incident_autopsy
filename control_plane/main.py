"""FastAPI entrypoint for the Incident Autopsy control plane."""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from control_plane.config import get_settings
from control_plane.db.models import SystemState
from control_plane.db.session import get_session_factory, init_db


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await init_db()
    yield


app = FastAPI(title="Incident Autopsy Control Plane", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health() -> dict[str, str | bool]:
    settings = get_settings()
    kill_switch = False
    session_factory = get_session_factory()
    async with session_factory() as session:
        record = await session.get(SystemState, "kill_switch")
        if record is not None:
            kill_switch = record.value == "1"

    return {
        "status": "ok",
        "kill_switch": kill_switch,
        "replay_mode": settings.replay_mode,
    }
