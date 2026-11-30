"""Adversarial Skeptic agent: challenges top hypothesis and verifies counter-citations."""

import json

from control_plane.llm.client import LLMClient
from control_plane.schemas import (
    ActionType,
    HypothesisCategory,
    HypothesisDraft,
    HypothesisStatus,
    SkepticOutput,
)
from control_plane.verifier.evidence_verifier import EvidenceVerifier

SYSTEM_PROMPT = (
    "You are an adversarial SRE Skeptic. Challenge the top hypothesis using ALL gathered "
    "evidence. Check whether symptoms preceded the deployment, whether config diffs touch the "
    "failing component, or if a downstream dependency or traffic spike explains the anomaly. "
    "Return SkepticOutput JSON with exact evidence_id and excerpt values for counter_citations."
)


class Skeptic:
    """Evaluates the top hypothesis against all gathered evidence with citation verification."""

    def __init__(
        self,
        llm_client: LLMClient | None = None,
        database_url: str | None = None,
    ) -> None:
        self.database_url = database_url
        self.llm_client = llm_client or LLMClient(database_url=database_url)

    async def review(
        self,
        incident_id: int,
        top_hypothesis: HypothesisDraft,
        evidence: dict[str, str],
        scenario_id: str | None = None,
        step_index: int = 0,
    ) -> tuple[SkepticOutput, list[str]]:
        """Challenge top_hypothesis and verify counter_citations via EvidenceVerifier."""
        user_prompt = (
            f"Top Hypothesis: {top_hypothesis.model_dump_json()}\n"
            f"All Gathered Evidence: {json.dumps(evidence)}"
        )
        raw = await self.llm_client.complete_json(
            agent="skeptic",
            system=SYSTEM_PROMPT,
            user=user_prompt,
            schema=SkepticOutput,
            scenario_id=scenario_id,
            step_index=step_index,
        )
        output = SkepticOutput.model_validate(raw)

        failures: list[str] = []
        if output.counter_citations:
            probe = HypothesisDraft(
                id=output.target_hypothesis_id,
                title="skeptic-counter",
                category=HypothesisCategory.unknown,
                status=HypothesisStatus.supported,
                confidence=1.0,
                citations=output.counter_citations,
                refuting_evidence_ids=[],
                reasoning="skeptic counter-evidence",
                suggested_action_type=ActionType.escalate,
            )
            verified, failures = EvidenceVerifier.verify_hypotheses(
                incident_id, [probe], evidence
            )
            if not verified:
                output = SkepticOutput(
                    target_hypothesis_id=output.target_hypothesis_id,
                    verdict=output.verdict,
                    counter_citations=[],
                    alternative_explanation=output.alternative_explanation,
                )

        return output, failures
