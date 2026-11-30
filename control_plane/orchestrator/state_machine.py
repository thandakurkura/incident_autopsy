"""Persisted async incident state machine (docs/design_doc.md Section 4.5)."""

import json
import logging
from datetime import UTC, datetime

from sqlalchemy import desc, select

from control_plane.agents.investigator import Investigator
from control_plane.agents.planner import Planner, compute_action_hash
from control_plane.agents.skeptic import Skeptic
from control_plane.config import get_settings
from control_plane.db.models import (
    ActionRecord,
    DeploymentRecord,
    EvidenceRecord,
    HypothesisRecord,
    IncidentEventRecord,
    IncidentRecord,
    MetricRecord,
    SystemState,
)
from control_plane.db.session import db_write_lock, get_session_factory
from control_plane.env_controller.controller import EnvController
from control_plane.executor.runner import Executor, KillSwitchActiveError
from control_plane.llm.client import LLMClient
from control_plane.policy.gate import PolicyGate
from control_plane.schemas import (
    ActionProposal,
    ActionType,
    CitationItem,
    HypothesisCategory,
    HypothesisDraft,
    HypothesisStatus,
    IncidentState,
    PolicyVerdict,
    SkepticVerdict,
)
from control_plane.shadow.tester import ShadowTester
from control_plane.validator.checker import Validator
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
        validator: Validator | None = None,
        executor: Executor | None = None,
        env_controller: EnvController | None = None,
        shadow_tester: ShadowTester | None = None,
    ) -> None:
        self.database_url = database_url
        self.llm_client = llm_client or LLMClient(database_url=database_url)
        self.investigator = Investigator(llm_client=self.llm_client, database_url=database_url)
        self.skeptic = Skeptic(llm_client=self.llm_client, database_url=database_url)
        self.planner = Planner(llm_client=self.llm_client, database_url=database_url)
        self.env_controller = env_controller or EnvController(database_url=database_url)
        self.executor = executor or Executor(
            env_controller=self.env_controller, database_url=database_url
        )
        self.shadow_tester = shadow_tester or ShadowTester(
            env_controller=self.env_controller, database_url=database_url
        )
        self.validator = validator or Validator(database_url=database_url)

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

    async def _build_policy_context(self, service: str) -> dict:
        session_factory = get_session_factory(self.database_url)
        async with session_factory() as session:
            dep_rows = (
                (
                    await session.execute(
                        select(DeploymentRecord).where(DeploymentRecord.service == service)
                    )
                )
                .scalars()
                .all()
            )
            versions = {d.version for d in dep_rows}

            metrics_map: dict[str, float] = {}
            metric_keys = (
                "error_rate",
                "p95_ms",
                "memory_mb",
                "pool_in_use",
                "pool_size",
                "replicas",
            )
            for key in metric_keys:
                val = (
                    await session.execute(
                        select(MetricRecord.value)
                        .where(MetricRecord.service == service, MetricRecord.name == key)
                        .order_by(desc(MetricRecord.id))
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if val is not None:
                    metrics_map[key] = float(val)

        current_replicas = int(metrics_map.get("replicas", 1))
        return {
            "known_services": {"payment-api", "fraud-svc", "ledger-db"},
            "deployment_versions": {service: versions},
            "current_replicas": {service: current_replicas},
            "current_metrics": {service: metrics_map},
        }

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
            tried_hashes: list[str] = json.loads(inc.tried_action_hashes_json)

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
                        citations_json = json.dumps([c.model_dump() for c in hyp.citations])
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
                inc_row = await session.get(IncidentRecord, incident_id)
                reinvestigate_count = inc_row.reinvestigate_count if inc_row else 0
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
            supported_rows = [
                h for h in hyp_rows if h.status == HypothesisStatus.supported.value
            ]

            if supported_rows:
                top_row = supported_rows[0]
                top_draft = HypothesisDraft(
                    id=top_row.id.split(":", 1)[-1],
                    title=top_row.title,
                    category=HypothesisCategory(top_row.category),
                    status=HypothesisStatus(top_row.status),
                    confidence=float(top_row.confidence),
                    citations=[CitationItem(**c) for c in json.loads(top_row.citations_json)],
                    refuting_evidence_ids=json.loads(top_row.refuting_ids_json),
                    reasoning=top_row.reasoning,
                    suggested_action_type=ActionType(top_row.suggested_action_type),
                )
                try:
                    skeptic_out, _ = await self.skeptic.review(
                        incident_id=incident_id,
                        top_hypothesis=top_draft,
                        evidence=evidence_map,
                        scenario_id=scenario_id,
                        step_index=reinvestigate_count,
                    )
                    async with db_write_lock:
                        async with session_factory() as session:
                            target = await session.get(HypothesisRecord, top_row.id)
                            if target is not None:
                                target.skeptic_verdict = skeptic_out.verdict.value
                                if skeptic_out.verdict == SkepticVerdict.refuted:
                                    target.status = HypothesisStatus.refuted.value
                            if skeptic_out.verdict == SkepticVerdict.refuted:
                                remaining = (
                                    (
                                        await session.execute(
                                            select(HypothesisRecord)
                                            .where(
                                                HypothesisRecord.incident_id == incident_id,
                                                HypothesisRecord.status
                                                == HypothesisStatus.supported.value,
                                            )
                                            .order_by(desc(HypothesisRecord.confidence))
                                        )
                                    )
                                    .scalars()
                                    .all()
                                )
                                for new_rank, rem in enumerate(remaining, start=1):
                                    rem.rank = new_rank
                            await session.commit()
                except Exception as exc:
                    logger.warning(
                        "Skeptic review error (continuing with confidence gate): %s", exc
                    )

            async with session_factory() as session:
                refreshed = (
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
                inc_row = await session.get(IncidentRecord, incident_id)
                reinvestigate_count = inc_row.reinvestigate_count if inc_row else 1

            qualifying = [
                h
                for h in refreshed
                if h.status == HypothesisStatus.supported.value and h.confidence >= 0.5
            ]
            if qualifying:
                return await self._transition(
                    incident_id,
                    IncidentState.PLANNING,
                    actor="skeptic",
                    reason="Top hypothesis upheld for planning",
                )

            if reinvestigate_count < 1:
                async with db_write_lock:
                    async with session_factory() as session:
                        inc_row = await session.get(IncidentRecord, incident_id)
                        if inc_row is not None:
                            inc_row.reinvestigate_count += 1
                        await session.commit()
                bounded_inv = Investigator(
                    llm_client=self.llm_client,
                    database_url=self.database_url,
                    max_tool_calls=3,
                )
                try:
                    re_verified, _, _ = await bounded_inv.investigate(
                        incident_id=incident_id,
                        service=service,
                        summary=summary,
                        scenario_id=scenario_id,
                    )
                    async with db_write_lock:
                        async with session_factory() as session:
                            for idx, hyp in enumerate(re_verified, start=1):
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
                    return await self._transition(
                        incident_id,
                        IncidentState.VERIFYING,
                        actor="skeptic",
                        reason="Bounded re-investigation (3 tool calls) triggered",
                    )
                except Exception:
                    pass

            return await self._transition(
                incident_id,
                IncidentState.ESCALATED,
                actor="skeptic",
                reason="No supported hypothesis with confidence >= 0.5 after Skeptic review",
            )

        if current == IncidentState.PLANNING:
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
            context = await self._build_policy_context(service)
            versions = sorted(context["deployment_versions"].get(service, set()))

            try:
                plan_out = await self.planner.plan(
                    service=service,
                    hypotheses=drafts,
                    deployment_versions=versions,
                    tried_action_hashes=tried_hashes,
                    scenario_id=scenario_id,
                    step_index=attempt_count,
                )
            except Exception as exc:
                return await self._transition(
                    incident_id,
                    IncidentState.ESCALATED,
                    actor="planner",
                    reason=f"Planner failed: {exc}",
                )

            chosen: ActionProposal | None = None
            chosen_policy = None
            for candidate in (plan_out.primary, plan_out.fallback):
                cand_hash = compute_action_hash(candidate)
                if cand_hash in tried_hashes:
                    continue
                policy = PolicyGate.evaluate(candidate, context)
                async with db_write_lock:
                    async with session_factory() as session:
                        session.add(
                            ActionRecord(
                                incident_id=incident_id,
                                type=candidate.action_type.value,
                                params_json=candidate.model_dump_json(),
                                action_hash=cand_hash,
                                risk=policy.risk.value,
                                policy_decision=policy.decision.value,
                                policy_reason=policy.reason,
                                status=(
                                    "proposed"
                                    if policy.decision == PolicyVerdict.allow
                                    else "denied"
                                ),
                                previous_config_json=None,
                            )
                        )
                        await session.commit()
                if policy.decision == PolicyVerdict.allow:
                    chosen = candidate
                    chosen_policy = policy
                    break

            if chosen is None or chosen_policy is None:
                return await self._transition(
                    incident_id,
                    IncidentState.ESCALATED,
                    actor="policy_gate",
                    reason="All proposed actions denied by PolicyGate or blacklisted",
                )

            if get_settings().dry_run:
                async with db_write_lock:
                    async with session_factory() as session:
                        latest = (
                            (
                                await session.execute(
                                    select(ActionRecord)
                                    .where(
                                        ActionRecord.incident_id == incident_id,
                                        ActionRecord.status == "proposed",
                                    )
                                    .order_by(desc(ActionRecord.id))
                                    .limit(1)
                                )
                            )
                            .scalars()
                            .first()
                        )
                        if latest is not None:
                            latest.status = "dry_run"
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
                reason=f"Proposed {chosen.action_type.value} on {chosen.service}",
            )

        if current == IncidentState.SHADOW_TESTING:
            async with session_factory() as session:
                action = (
                    (
                        await session.execute(
                            select(ActionRecord)
                            .where(
                                ActionRecord.incident_id == incident_id,
                                ActionRecord.status == "proposed",
                            )
                            .order_by(desc(ActionRecord.id))
                            .limit(1)
                        )
                    )
                    .scalars()
                    .first()
                )
            if action is None:
                return await self._transition(
                    incident_id,
                    IncidentState.ESCALATED,
                    actor="shadow_tester",
                    reason="No proposed action available for shadow testing",
                )

            params = json.loads(action.params_json)
            proposal = ActionProposal(
                action_type=ActionType(action.type),
                service=str(params.get("service", service)),
                target_version=params.get("target_version"),
                replicas=params.get("replicas"),
                config_key=params.get("config_key"),
                config_value=params.get("config_value"),
                reason=params.get("reason"),
                rationale=str(params.get("rationale", "")),
                expected_effect=str(params.get("expected_effect", "")),
                rollback_plan=str(params.get("rollback_plan", "")),
            )
            shadow_result = await self.shadow_tester.run_shadow_test(
                incident_id=incident_id,
                action_id=action.id,
                proposal=proposal,
            )
            if shadow_result.passed:
                return await self._transition(
                    incident_id,
                    IncidentState.AWAITING_APPROVAL,
                    actor="shadow_tester",
                    reason=shadow_result.reason,
                )

            async with db_write_lock:
                async with session_factory() as session:
                    inc_row = await session.get(IncidentRecord, incident_id)
                    if inc_row is not None:
                        inc_row.attempt_count += 1
                        hashes = json.loads(inc_row.tried_action_hashes_json)
                        if action.action_hash not in hashes:
                            hashes.append(action.action_hash)
                        inc_row.tried_action_hashes_json = json.dumps(hashes)
                        new_attempts = inc_row.attempt_count
                    else:
                        new_attempts = MAX_REMEDIATION_ATTEMPTS
                    await session.commit()

            next_state = (
                IncidentState.ESCALATED
                if new_attempts >= MAX_REMEDIATION_ATTEMPTS
                else IncidentState.PLANNING
            )
            return await self._transition(
                incident_id,
                next_state,
                actor="shadow_tester",
                reason=shadow_result.reason,
            )

        if current == IncidentState.AWAITING_APPROVAL:
            return IncidentState.AWAITING_APPROVAL

        if current == IncidentState.REMEDIATING:
            async with session_factory() as session:
                action = (
                    (
                        await session.execute(
                            select(ActionRecord)
                            .where(
                                ActionRecord.incident_id == incident_id,
                                ActionRecord.status.in_(
                                    ("approved", "shadow_passed", "proposed")
                                ),
                            )
                            .order_by(desc(ActionRecord.id))
                            .limit(1)
                        )
                    )
                    .scalars()
                    .first()
                )
            if action is None:
                return await self._transition(
                    incident_id,
                    IncidentState.ESCALATED,
                    actor="executor",
                    reason="No executable action found",
                )

            try:
                executed = await self.executor.execute(action.id)
            except KillSwitchActiveError:
                await self._record_event(
                    incident_id,
                    actor="kill_switch",
                    event_type="kill_switch_halt",
                    payload={"state": current.value, "reason": "Kill switch active"},
                )
                return current

            if executed.status == "dry_run":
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
                reason=f"Executed action {executed.id} ({executed.type})",
            )

        if current == IncidentState.VALIDATING:
            healthy = await self.validator.validate_service(service)
            if healthy:
                return await self._transition(
                    incident_id,
                    IncidentState.RESOLVED,
                    actor="validator",
                    reason="Service metrics recovered within baseline thresholds",
                )

            # Validation failed: undo previous_config_json and apply Retry Gate.
            async with session_factory() as session:
                executed = (
                    (
                        await session.execute(
                            select(ActionRecord)
                            .where(
                                ActionRecord.incident_id == incident_id,
                                ActionRecord.status == "executed",
                            )
                            .order_by(desc(ActionRecord.id))
                            .limit(1)
                        )
                    )
                    .scalars()
                    .first()
                )

            if executed is not None and executed.previous_config_json:
                prev_cfg = json.loads(executed.previous_config_json)
                await self.env_controller.undo_action(service, prev_cfg)

            async with db_write_lock:
                async with session_factory() as session:
                    inc = await session.get(IncidentRecord, incident_id)
                    if inc is not None:
                        inc.attempt_count += 1
                        hashes = json.loads(inc.tried_action_hashes_json)
                        if executed is not None and executed.action_hash not in hashes:
                            hashes.append(executed.action_hash)
                        inc.tried_action_hashes_json = json.dumps(hashes)
                        new_attempts = inc.attempt_count
                    else:
                        new_attempts = MAX_REMEDIATION_ATTEMPTS
                    if executed is not None:
                        act = await session.get(ActionRecord, executed.id)
                        if act is not None:
                            act.status = "undone"
                    await session.commit()

            next_state = (
                IncidentState.ESCALATED
                if new_attempts >= MAX_REMEDIATION_ATTEMPTS
                else IncidentState.PLANNING
            )
            return await self._transition(
                incident_id,
                next_state,
                actor="validator",
                reason="Validation failed; rolled back previous config and updated Retry Gate",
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
