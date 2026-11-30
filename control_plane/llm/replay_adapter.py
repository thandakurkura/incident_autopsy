"""Deterministic offline replay adapter backed by SQLite llm_recordings."""

import hashlib
import json
from datetime import UTC, datetime

from pydantic import BaseModel
from sqlalchemy import select

from control_plane.db.models import LlmRecordingRecord
from control_plane.db.session import db_write_lock, get_session_factory


class ReplayAdapter:
    """Resolves recorded LLM JSON outputs by (scenario_id, agent, step_index) or input_hash."""

    def __init__(self, database_url: str | None = None) -> None:
        self.database_url = database_url

    @staticmethod
    def canonicalize_input(agent: str, system: str, user: str) -> str:
        """Compute deterministic SHA-256 hash of canonicalized prompt inputs."""
        payload = json.dumps(
            {
                "agent": agent.strip(),
                "system": system.strip(),
                "user": user.strip(),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    async def lookup(
        self,
        agent: str,
        system: str,
        user: str,
        schema: type[BaseModel],
        scenario_id: str | None = None,
        step_index: int | None = None,
        database_url: str | None = None,
    ) -> BaseModel | None:
        """Look up a recorded response by (scenario_id, agent, step_index) then input_hash."""
        db_url = database_url or self.database_url
        session_factory = get_session_factory(db_url)
        input_hash = self.canonicalize_input(agent, system, user)

        async with session_factory() as session:
            row: LlmRecordingRecord | None = None
            if scenario_id is not None and step_index is not None:
                stmt = select(LlmRecordingRecord).where(
                    LlmRecordingRecord.scenario_id == scenario_id,
                    LlmRecordingRecord.agent == agent,
                    LlmRecordingRecord.step_index == step_index,
                )
                row = (await session.execute(stmt)).scalars().first()

            if row is None:
                stmt = select(LlmRecordingRecord).where(
                    LlmRecordingRecord.agent == agent,
                    LlmRecordingRecord.input_hash == input_hash,
                )
                row = (await session.execute(stmt)).scalars().first()

            if row is None:
                return None

            return schema.model_validate_json(row.output_json)

    async def record(
        self,
        agent: str,
        system: str,
        user: str,
        output: BaseModel,
        scenario_id: str | None = None,
        step_index: int | None = None,
        database_url: str | None = None,
    ) -> str:
        """Persist a validated LLM response into llm_recordings."""
        db_url = database_url or self.database_url
        session_factory = get_session_factory(db_url)
        input_hash = self.canonicalize_input(agent, system, user)
        step_part = str(step_index) if step_index is not None else input_hash[:12]
        key = f"{scenario_id or 'none'}:{agent}:{step_part}"
        now = datetime.now(UTC).isoformat()
        output_json = output.model_dump_json()

        async with db_write_lock:
            async with session_factory() as session:
                existing = await session.get(LlmRecordingRecord, key)
                if existing is None:
                    session.add(
                        LlmRecordingRecord(
                            key=key,
                            scenario_id=scenario_id,
                            agent=agent,
                            step_index=step_index,
                            input_hash=input_hash,
                            output_json=output_json,
                            created_at=now,
                        )
                    )
                else:
                    existing.input_hash = input_hash
                    existing.output_json = output_json
                    existing.created_at = now
                await session.commit()
        return key

    async def complete_json(
        self,
        agent: str,
        system: str,
        user: str,
        schema: type[BaseModel],
        scenario_id: str | None = None,
        step_index: int | None = None,
    ) -> BaseModel:
        """Resolve a recorded JSON output or raise LookupError on cache miss."""
        result = await self.lookup(
            agent=agent,
            system=system,
            user=user,
            schema=schema,
            scenario_id=scenario_id,
            step_index=step_index,
        )
        if result is None:
            raise LookupError(
                f"No llm_recording found for agent={agent!r}, "
                f"scenario_id={scenario_id!r}, step_index={step_index!r}"
            )
        return result
