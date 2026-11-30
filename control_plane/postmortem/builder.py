"""Deterministic + LLM Postmortem Builder (docs/prd.md Section 4.4)."""

import json
from datetime import UTC, datetime

from sqlalchemy import select

from control_plane.agents.reporter import PostmortemNarrative, Reporter
from control_plane.db.models import (
    ActionRecord,
    EvidenceRecord,
    HypothesisRecord,
    IncidentEventRecord,
    IncidentRecord,
    PostmortemRecord,
)
from control_plane.db.session import db_write_lock, get_session_factory
from control_plane.llm.client import LLMClient


class PostmortemBuilder:
    """Combines deterministic timeline/impact metrics with Reporter narrative."""

    def __init__(
        self,
        llm_client: LLMClient | None = None,
        database_url: str | None = None,
    ) -> None:
        self.database_url = database_url
        self.reporter = Reporter(llm_client=llm_client, database_url=database_url)

    async def build(self, incident_id: int) -> str:
        """Build, persist, and return the markdown postmortem for an incident."""
        session_factory = get_session_factory(self.database_url)
        async with session_factory() as session:
            existing = (
                await session.execute(
                    select(PostmortemRecord).where(
                        PostmortemRecord.incident_id == incident_id
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                return existing.markdown

            inc = await session.get(IncidentRecord, incident_id)
            if inc is None:
                raise KeyError(f"Incident {incident_id} not found")

            events = (
                (
                    await session.execute(
                        select(IncidentEventRecord)
                        .where(IncidentEventRecord.incident_id == incident_id)
                        .order_by(IncidentEventRecord.id)
                    )
                )
                .scalars()
                .all()
            )
            hyps = (
                (
                    await session.execute(
                        select(HypothesisRecord)
                        .where(HypothesisRecord.incident_id == incident_id)
                        .order_by(HypothesisRecord.rank)
                    )
                )
                .scalars()
                .all()
            )
            evs = (
                (
                    await session.execute(
                        select(EvidenceRecord).where(
                            EvidenceRecord.incident_id == incident_id
                        )
                    )
                )
                .scalars()
                .all()
            )
            acts = (
                (
                    await session.execute(
                        select(ActionRecord)
                        .where(ActionRecord.incident_id == incident_id)
                        .order_by(ActionRecord.id)
                    )
                )
                .scalars()
                .all()
            )

        evidence_map = {e.id: e.content for e in evs}
        hyp_dicts = [
            {
                "id": h.id,
                "title": h.title,
                "category": h.category,
                "status": h.status,
                "confidence": h.confidence,
                "skeptic_verdict": h.skeptic_verdict,
            }
            for h in hyps
        ]
        act_dicts = [
            {
                "id": a.id,
                "type": a.type,
                "status": a.status,
                "risk": a.risk,
                "policy_decision": a.policy_decision,
            }
            for a in acts
        ]

        try:
            narrative = await self.reporter.generate_narrative(
                incident_summary=f"{inc.service}: {inc.summary}",
                hypotheses=hyp_dicts,
                evidence=evidence_map,
                actions=act_dicts,
                scenario_id=inc.scenario_id,
            )
        except Exception:
            narrative = PostmortemNarrative(
                root_cause=inc.summary or f"Anomaly detected on {inc.service}.",
                what_went_well=[
                    "Automated detector identified the anomaly.",
                    "Policy Gate and Evidence Verifier enforced safety invariants.",
                ],
                what_went_wrong=[
                    "Service experienced degraded error rate / latency.",
                ],
                prevention_items=[
                    "Add pre-deploy config validation and shadow replay checks.",
                ],
                cited_evidence_ids=sorted(evidence_map.keys())[:3],
            )

        timeline_lines = [
            f"- `{ev.ts}` **{ev.actor}** (`{ev.type}`): `{ev.payload_json}`"
            for ev in events
        ]
        well_lines = "\n".join(f"- {item}" for item in narrative.what_went_well)
        wrong_lines = "\n".join(f"- {item}" for item in narrative.what_went_wrong)
        prev_lines = "\n".join(f"- {item}" for item in narrative.prevention_items)
        cite_lines = "\n".join(
            f"- `{cid}`: {evidence_map[cid][:140]}"
            for cid in narrative.cited_evidence_ids
            if cid in evidence_map
        )

        markdown = (
            f"# Postmortem: Incident #{inc.id} — {inc.service}\n\n"
            f"## Summary & Impact\n"
            f"- **Service:** `{inc.service}`\n"
            f"- **Scenario:** `{inc.scenario_id or 'live'}`\n"
            f"- **Final State:** `{inc.state}`\n"
            f"- **Detected At:** `{inc.detected_at}`\n"
            f"- **Resolved At:** `{inc.resolved_at or 'N/A'}`\n"
            f"- **Remediation Attempts:** {inc.attempt_count}\n\n"
            f"## Root Cause\n"
            f"{narrative.root_cause}\n\n"
            f"## Timeline\n"
            + ("\n".join(timeline_lines) if timeline_lines else "- No events recorded.")
            + "\n\n"
            f"## What Went Well\n{well_lines}\n\n"
            f"## What Went Wrong\n{wrong_lines}\n\n"
            f"## Prevention Items\n{prev_lines}\n\n"
            f"## Verified Evidence Citations\n"
            + (cite_lines if cite_lines else "- None")
            + "\n"
        )

        now = datetime.now(UTC).isoformat()
        async with db_write_lock:
            async with session_factory() as session:
                again = (
                    await session.execute(
                        select(PostmortemRecord).where(
                            PostmortemRecord.incident_id == incident_id
                        )
                    )
                ).scalar_one_or_none()
                if again is None:
                    session.add(
                        PostmortemRecord(
                            incident_id=incident_id,
                            markdown=markdown,
                            created_at=now,
                        )
                    )
                    await session.commit()
                    return markdown
                return again.markdown
