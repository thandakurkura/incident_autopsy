"""Reporter agent: generates evidence-cited postmortem narrative with citation post-check."""

import json
import re

from pydantic import BaseModel

from control_plane.llm.client import LLMClient

SYSTEM_PROMPT = (
    "You are an SRE Postmortem Reporter. Summarize the incident root cause, what went well, "
    "what went wrong, and concrete prevention items using ONLY the provided verified evidence_ids. "
    "Never invent or cite unverified evidence IDs."
)

_BRACKET_CITE_RE = re.compile(r"\[([a-z]+:[^\]]+)\]")


class PostmortemNarrative(BaseModel):
    root_cause: str
    what_went_well: list[str]
    what_went_wrong: list[str]
    prevention_items: list[str]
    cited_evidence_ids: list[str]


def strip_unknown_citations(
    narrative: PostmortemNarrative, valid_evidence_ids: set[str]
) -> PostmortemNarrative:
    """Remove any citation IDs not present in valid_evidence_ids."""

    def _clean_text(text: str) -> str:
        def _repl(match: re.Match[str]) -> str:
            ev_id = match.group(1)
            return match.group(0) if ev_id in valid_evidence_ids else ""

        return " ".join(_BRACKET_CITE_RE.sub(_repl, text).split())

    cleaned_ids = [eid for eid in narrative.cited_evidence_ids if eid in valid_evidence_ids]
    return PostmortemNarrative(
        root_cause=_clean_text(narrative.root_cause),
        what_went_well=[_clean_text(item) for item in narrative.what_went_well],
        what_went_wrong=[_clean_text(item) for item in narrative.what_went_wrong],
        prevention_items=[_clean_text(item) for item in narrative.prevention_items],
        cited_evidence_ids=cleaned_ids,
    )


class Reporter:
    """Generates postmortem narrative via LLMClient and strips unverified citations."""

    def __init__(
        self,
        llm_client: LLMClient | None = None,
        database_url: str | None = None,
    ) -> None:
        self.database_url = database_url
        self.llm_client = llm_client or LLMClient(database_url=database_url)

    async def generate_narrative(
        self,
        incident_summary: str,
        hypotheses: list[dict],
        evidence: dict[str, str],
        actions: list[dict],
        scenario_id: str | None = None,
    ) -> PostmortemNarrative:
        """Call LLMClient for postmortem narrative and strip any unknown citation IDs."""
        user_prompt = (
            f"Incident: {incident_summary}\n"
            f"Hypotheses: {json.dumps(hypotheses)}\n"
            f"Actions: {json.dumps(actions)}\n"
            f"Verified Evidence IDs: {json.dumps(sorted(evidence.keys()))}\n"
            f"Evidence Content: {json.dumps(evidence)}"
        )
        raw = await self.llm_client.complete_json(
            agent="reporter",
            system=SYSTEM_PROMPT,
            user=user_prompt,
            schema=PostmortemNarrative,
            scenario_id=scenario_id,
            step_index=0,
        )
        narrative = PostmortemNarrative.model_validate(raw)
        return strip_unknown_citations(narrative, set(evidence.keys()))
