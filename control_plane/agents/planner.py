"""Planner agent: proposes primary and fallback allowlisted remediation actions."""

import hashlib
import json

from control_plane.llm.client import LLMClient
from control_plane.schemas import ActionProposal, HypothesisDraft, PlannerOutput

SYSTEM_PROMPT = (
    "You are an SRE Remediation Planner. Given the top verified hypothesis, available "
    "deployment versions, and blacklisted action hashes, propose a primary and a fallback "
    "ActionProposal matching PlannerOutput. Use only allowlisted actions (rollback, restart, "
    "scale, set_config, escalate) and never propose an action whose hash is blacklisted."
)


def compute_action_hash(proposal: ActionProposal) -> str:
    """Compute a deterministic hash for an ActionProposal to enforce retry blacklisting."""
    payload = {
        "action_type": proposal.action_type.value,
        "service": proposal.service,
        "target_version": proposal.target_version,
        "replicas": proposal.replicas,
        "config_key": proposal.config_key,
        "config_value": proposal.config_value,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class Planner:
    """Proposes primary and fallback remediation actions via LLMClient."""

    def __init__(
        self,
        llm_client: LLMClient | None = None,
        database_url: str | None = None,
    ) -> None:
        self.database_url = database_url
        self.llm_client = llm_client or LLMClient(database_url=database_url)

    async def plan(
        self,
        service: str,
        hypotheses: list[HypothesisDraft],
        deployment_versions: list[str],
        tried_action_hashes: list[str],
        scenario_id: str | None = None,
        step_index: int = 0,
    ) -> PlannerOutput:
        """Generate a PlannerOutput avoiding blacklisted action hashes."""
        hyp_summary = [
            {
                "id": h.id,
                "title": h.title,
                "category": h.category.value,
                "status": h.status.value,
                "confidence": h.confidence,
                "suggested_action_type": h.suggested_action_type.value,
                "reasoning": h.reasoning,
            }
            for h in hypotheses
        ]
        user_prompt = (
            f"Service: {service}\n"
            f"Available deployment versions: {json.dumps(deployment_versions)}\n"
            f"Blacklisted action hashes (do not repeat): {json.dumps(tried_action_hashes)}\n"
            f"Verified hypotheses: {json.dumps(hyp_summary)}"
        )

        raw = await self.llm_client.complete_json(
            agent="planner",
            system=SYSTEM_PROMPT,
            user=user_prompt,
            schema=PlannerOutput,
            scenario_id=scenario_id,
            step_index=step_index,
        )
        output = PlannerOutput.model_validate(raw)

        tried_set = set(tried_action_hashes)
        primary_hash = compute_action_hash(output.primary)
        fallback_hash = compute_action_hash(output.fallback)
        if primary_hash in tried_set and fallback_hash not in tried_set:
            output = PlannerOutput(primary=output.fallback, fallback=output.primary)
        return output
