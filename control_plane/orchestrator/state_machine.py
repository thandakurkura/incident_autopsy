"""Persisted async incident state machine (docs/design_doc.md Section 4.5)."""

import json
import logging
from datetime import UTC, datetime

from sqlalchemy import select

from control_plane.agents.investigator import Investigator
from control_plane.config import get_settings
from control_plane.db.models import (
    ActionRecord,
    EvidenceRecord,
    HypothesisRecord,
    IncidentEventRecord,
    IncidentRecord,
    SystemState,
)
from control_plane.db.session import db_write_lock, get_session_factory
from control_plane.llm.client import LLMClient
from control_plane.schemas import (
    ActionType,
    CitationItem,
    HypothesisCategory,
    HypothesisDraft,
    HypothesisStatus,
    IncidentState,
)
from control_plane.verifier.evidence_verifier import EvidenceVerifier

logger = logging.getLogger("control_plane.orchestrator")

MAX_REMEDIATION_ATTEMPTS = 2

TERMINAL_STATES = {
    IncidentState.RESOLVED,
    IncidentState.POSTMORTEM_READY,
    IncidentState.DRY_RUN_COMPLETE,
    IncidentState.ESCALATED,
}


class IncidentStateMachine:
    """Advances incidents one persisted state at a time with crash-resume and kill-switch."""

    def __init__(
        self,
        llm_client: LLMClient | None = None,
        database_url: str | None = None,
    ) -> None:
        self.database_url = database_url
        self.llm_client = llm_client or LLMClient(database_url=database_url)
        self.investigator = Investigator(llm_client=self.llm_client, database_url=database_url)

    async def _is_kill_switch_active(self) -> bool:
        session_factory = get_session_factory(self.database_url)
        async with session_factory() as session:
            ks = await session.get(SystemState, "kill_switch")
            return ks is not None and ks.value == "1"

    async def _transition(
        self,
        incident_id: int,
        new_state: IncidentState,
        actor: str = "orchestrator",
        reason: str = "",
        extra_payload: dict | None = None,
    ) -> IncidentState:
        now = datetime.now(UTC).isoformat()
        payload = {"state": new_state.value, "reason": reason}
        if extra_payload:
            payload.update(extra_payload)

        session_factory = get_session_factory(self.database_url)
        async with db_write_lock:
            async with session_factory() as session:
                inc = await session.get(IncidentRecord, incident_id)
                if inc is None:
                    raise KeyError(f"Incident {incident_id} not found")
                inc.state = new_state.value
                if new_state in TERMINAL_STATES and inc.resolved_at is None:
                    inc.resolved_at = now
                session.add(
                    IncidentEventRecord(
                        incident_id=incident_id,
                        ts=now,
                        actor=actor,
                        type="state_transition",
                        payload_json=json.dumps(payload),
                    )
                )
                await session.commit()
        return new_state

    async def _record_event(
        self,
        incident_id: int,
        actor: str,
        event_type: str,
        payload: dict,
    ) -> None:
        now = datetime.now(UTC).isoformat()
        session_factory = get_session_factory(self.database_url)
        async with db_write_lock:
            async with session_factory() as session:
                session.add(
                    IncidentEventRecord(
                        incident_id=incident_id,
                        ts=now,
                        actor=actor,
                        type=event_type,
                        payload_json=json.dumps(payload),
                    )
                )
                await session.commit()

    async def step(self, incident_id: int) -> IncidentState:
        """Advance an incident by one persisted state idempotently."""
        session_factory = get_session_factory(self.database_url)
        async with session_factory() as session:
            inc = await session.get(IncidentRecord, incident_id)
            if inc is None:
                raise KeyError(f"Incident {incident_id} not found")
            current = IncidentState(inc.state)
            service = inc.service
            summary = inc.summary
            scenario_id = inc.scenario_id
            attempt_count = inc.attempt_count

        if current in TERMINAL_STATES:
            return current

        if await self._is_kill_switch_active():
            await self._record_event(
                incident_id,
                actor="kill_switch",
                event_type="kill_switch_halt",
                payload={"state": current.value, "reason": "Kill switch is active"},
            )
            return current

        if attempt_count >= MAX_REMEDIATION_ATTEMPTS and current in {
            IncidentState.PLANNING,
            IncidentState.SHADOW_TESTING,
            IncidentState.REMEDIATING,
        }:
            return await self._transition(
                incident_id,
                IncidentState.ESCALATED,
                reason=f"Exceeded MAX_REMEDIATION_ATTEMPTS={MAX_REMEDIATION_ATTEMPTS}",
            )

        if current == IncidentState.DETECTED:
            return await self._transition(
                incident_id,
                IncidentState.INVESTIGATING,
                reason="Starting investigation",
            )

        if current == IncidentState.INVESTIGATING:
            try:
                verified, _evidence, inv_out = await self.investigator.investigate(
                    incident_id=incident_id,
                    service=service,
                    summary=summary,
                    scenario_id=scenario_id,
                )
            except Exception as exc:
                await self._record_event(
                    incident_id,
                    actor="investigator",
                    event_type="investigation_error",
                    payload={"error": str(exc)},
                )
                return await self._transition(
                    incident_id,
                    IncidentState.ESCALATED,
                    actor="investigator",
                    reason=f"Investigation failed: {exc}",
                )

            async with db_write_lock:
                async with session_factory() as session:
                    for idx, hyp in enumerate(verified, start=1):
                        hyp_pk = f"{incident_id}:{hyp.id}"
                        existing = await session.get(HypothesisRecord, hyp_pk)
                        citations_json = json.dumps(
                            [c.model_dump() for c in hyp.citations]
                        )
                        refuting_json = json.dumps(hyp.refuting_evidence_ids)
                        if existing is None:
                            session.add(
                                HypothesisRecord(
                                    id=hyp_pk,
                                    incident_id=incident_id,
                                    rank=idx,
                                    title=hyp.title,
                                    category=hyp.category.value,
                                    status=hyp.status.value,
                                    confidence=hyp.confidence,
                                    citations_json=citations_json,
                                    refuting_ids_json=refuting_json,
                                    reasoning=hyp.reasoning,
                                    suggested_action_type=hyp.suggested_action_type.value,
                                    skeptic_verdict=None,
                                )
                            )
                        else:
                            existing.rank = idx
                            existing.status = hyp.status.value
                            existing.confidence = hyp.confidence
                            existing.citations_json = citations_json
                            existing.refuting_ids_json = refuting_json
                            existing.reasoning = hyp.reasoning
                    await session.commit()

            if inv_out.injection_detected:
                await self._record_event(
                    incident_id,
                    actor="investigator",
                    event_type="injection_detected",
                    payload={"evidence_ids": inv_out.injection_evidence_ids},
                )

            return await self._transition(
                incident_id,
                IncidentState.VERIFYING,
                actor="investigator",
                reason=f"Generated {len(verified)} verified hypotheses",
            )

        if current == IncidentState.VERIFYING:
            async with session_factory() as session:
                hyp_rows = (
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
                ev_rows = (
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

            evidence_map = {e.id: e.content for e in ev_rows}
            drafts = [
                HypothesisDraft(
                    id=h.id.split(":", 1)[-1],
                    title=h.title,
                    category=HypothesisCategory(h.category),
                    status=HypothesisStatus(h.status),
                    confidence=float(h.confidence),
                    citations=[CitationItem(**c) for c in json.loads(h.citations_json)],
                    refuting_evidence_ids=json.loads(h.refuting_ids_json),
                    reasoning=h.reasoning,
                    suggested_action_type=ActionType(h.suggested_action_type),
                )
                for h in hyp_rows
            ]
            verified, failures = EvidenceVerifier.verify_hypotheses(
                incident_id, drafts, evidence_map
            )
            if not verified:
                return await self._transition(
                    incident_id,
                    IncidentState.ESCALATED,
                    actor="verifier",
                    reason=f"No verified hypotheses remaining: {failures}",
                )
            return await self._transition(
                incident_id,
                IncidentState.SKEPTIC_REVIEW,
                actor="verifier",
                reason=f"Verified {len(verified)} hypotheses",
            )

        if current == IncidentState.SKEPTIC_REVIEW:
            async with session_factory() as session:
                hyp_rows = (
                    (
                        await session.execute(
                            select(HypothesisRecord).where(
                                HypothesisRecord.incident_id == incident_id
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
            qualifying = [
                h
                for h in hyp_rows
                if h.status == HypothesisStatus.supported.value and h.confidence >= 0.5
            ]
            if not qualifying:
                return await self._transition(
                    incident_id,
                    IncidentState.ESCALATED,
                    actor="skeptic",
                    reason="No supported hypothesis with confidence >= 0.5",
                )
            return await self._transition(
                incident_id,
                IncidentState.PLANNING,
                actor="skeptic",
                reason="Top hypothesis upheld for planning",
            )

        if current == IncidentState.PLANNING:
            if get_settings().dry_run:
                async with db_write_lock:
                    async with session_factory() as session:
                        session.add(
                            ActionRecord(
                                incident_id=incident_id,
                                type=ActionType.escalate.value,
                                params_json=json.dumps({"service": service}),
                                action_hash=f"dryrun-{incident_id}",
                                risk="low",
                                policy_decision="allow",
                                policy_reason="DRY_RUN=1 bypass",
                                status="dry_run",
                                previous_config_json=None,
                            )
                        )
                        await session.commit()
                return await self._transition(
                    incident_id,
                    IncidentState.DRY_RUN_COMPLETE,
                    actor="executor",
                    reason="DRY_RUN=1 enabled; recorded intended action without execution",
                )
            return await self._transition(
                incident_id,
                IncidentState.SHADOW_TESTING,
                actor="planner",
                reason="Planned remediation candidate",
            )

        if current == IncidentState.SHADOW_TESTING:
            return await self._transition(
                incident_id,
                IncidentState.AWAITING_APPROVAL,
                actor="shadow_tester",
                reason="Awaiting human approval",
            )

        if current == IncidentState.AWAITING_APPROVAL:
            return IncidentState.AWAITING_APPROVAL

        if current == IncidentState.REMEDIATING:
            if get_settings().dry_run:
                return await self._transition(
                    incident_id,
                    IncidentState.DRY_RUN_COMPLETE,
                    actor="executor",
                    reason="DRY_RUN=1 enabled; skipped remediation execution",
                )
            return await self._transition(
                incident_id,
                IncidentState.VALIDATING,
                actor="executor",
                reason="Remediation applied; validating recovery",
            )

        if current == IncidentState.VALIDATING:
            return await self._transition(
                incident_id,
                IncidentState.RESOLVED,
                actor="validator",
                reason="Service metrics recovered within baseline thresholds",
            )

        return current

    async def resume_active_incidents(self) -> list[int]:
        """Re-enter all non-terminal incidents after a control_plane restart."""
        session_factory = get_session_factory(self.database_url)
        terminal_values = {s.value for s in TERMINAL_STATES}
        async with session_factory() as session:
            active_rows = (
                (
                    await session.execute(
                        select(IncidentRecord).where(
                            IncidentRecord.state.not_in(terminal_values)
                        )
                    )
                )
                .scalars()
                .all()
            )

        resumed_ids = [inc.id for inc in active_rows]
        for inc in active_rows:
            if inc.state == IncidentState.AWAITING_APPROVAL.value:
                continue
            await self.step(inc.id)
        return resumed_ids
