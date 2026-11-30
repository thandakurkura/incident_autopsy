"""Unified LLMClient supporting REPLAY_MODE=1, repair retries, and recording."""

from pydantic import BaseModel, ValidationError

from control_plane.config import get_settings
from control_plane.llm.gemini_adapter import GeminiAdapter
from control_plane.llm.replay_adapter import ReplayAdapter


class LLMClient:
    """Swappable LLM client for Investigator, Skeptic, Planner, and Reporter."""

    def __init__(
        self,
        gemini_adapter: GeminiAdapter | None = None,
        replay_adapter: ReplayAdapter | None = None,
        database_url: str | None = None,
        max_repair_retries: int = 2,
        timeout_sec: float = 30.0,
    ) -> None:
        self.database_url = database_url
        self.gemini_adapter = gemini_adapter or GeminiAdapter()
        self.replay_adapter = replay_adapter or ReplayAdapter(database_url=database_url)
        self.max_repair_retries = max_repair_retries
        self.timeout_sec = timeout_sec

    async def complete_json(
        self,
        agent: str,
        system: str,
        user: str,
        schema: type[BaseModel],
        scenario_id: str | None = None,
        step_index: int | None = None,
    ) -> BaseModel:
        """Return a validated Pydantic model from ReplayAdapter or Gemini with repair retries."""
        settings = get_settings()
        if settings.replay_mode:
            return await self.replay_adapter.complete_json(
                agent=agent,
                system=system,
                user=user,
                schema=schema,
                scenario_id=scenario_id,
                step_index=step_index,
            )

        last_err: Exception | None = None
        current_user = user
        for attempt in range(self.max_repair_retries + 1):
            try:
                result = await self.gemini_adapter.complete_json(
                    system=system,
                    user=current_user,
                    schema=schema,
                    timeout_sec=self.timeout_sec,
                )
                await self.replay_adapter.record(
                    agent=agent,
                    system=system,
                    user=user,
                    output=result,
                    scenario_id=scenario_id,
                    step_index=step_index,
                    database_url=self.database_url,
                )
                return result
            except (ValidationError, ValueError, TimeoutError) as exc:
                last_err = exc
                if attempt >= self.max_repair_retries:
                    break
                current_user = (
                    f"{user}\n\nPrevious response failed schema validation: {exc}. "
                    "Return valid JSON strictly matching the schema."
                )

        raise RuntimeError(
            f"LLMClient failed for agent={agent!r} after "
            f"{self.max_repair_retries + 1} attempts: {last_err}"
        )
