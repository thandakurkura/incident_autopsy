"""Google Gemini adapter using the google-genai SDK."""

import asyncio

from pydantic import BaseModel

from control_plane.config import get_settings


class GeminiAdapter:
    """Calls Gemini structured output with a 30s timeout."""

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        self.api_key = api_key
        self.model = model

    async def complete_json(
        self,
        system: str,
        user: str,
        schema: type[BaseModel],
        timeout_sec: float = 30.0,
    ) -> BaseModel:
        """Call Gemini and validate JSON output against the given Pydantic schema."""
        settings = get_settings()
        api_key = self.api_key or settings.gemini_api_key
        model = self.model or settings.gemini_model
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")

        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key)

        def _sync_call() -> str:
            response = client.models.generate_content(
                model=model,
                contents=user,
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    response_mime_type="application/json",
                    response_schema=schema,
                    temperature=0.1,
                ),
            )
            return response.text or ""

        raw_text = await asyncio.wait_for(asyncio.to_thread(_sync_call), timeout=timeout_sec)
        return schema.model_validate_json(raw_text)
