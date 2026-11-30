"""Deterministic Policy Gate with allowlists and directional invariants."""

from control_plane.schemas import ActionProposal, ActionType, PolicyResult, PolicyVerdict, RiskTier

ALLOWED_CONFIG_BOUNDS: dict[str, tuple[int, int]] = {
    "DB_POOL_SIZE": (5, 100),
    "FRAUD_TIMEOUT_MS": (200, 5000),
}
DEFAULT_KNOWN_SERVICES = {"payment-api", "fraud-svc", "ledger-db"}
CONFIRMATION_PHRASE = "CONFIRM HIGH RISK"


class PolicyGate:
    """Evaluates ActionProposal against allowlist, parameter bounds, and directional invariants."""

    @staticmethod
    def evaluate(proposal: ActionProposal, context: dict) -> PolicyResult:
        """Evaluate a proposed remediation action deterministically."""
        if proposal.action_type == ActionType.escalate:
            return PolicyResult(
                decision=PolicyVerdict.allow,
                risk=RiskTier.low,
                reason="Escalation is always allowed",
                requires_confirmation_phrase=False,
            )

        known_services: set[str] = set(context.get("known_services", DEFAULT_KNOWN_SERVICES))
        if proposal.service not in known_services:
            return PolicyResult(
                decision=PolicyVerdict.deny,
                risk=RiskTier.high,
                reason=f"Unknown or disallowed service: {proposal.service!r}",
                requires_confirmation_phrase=False,
            )

        svc_metrics: dict = context.get("current_metrics", {}).get(proposal.service, {})

        if proposal.action_type == ActionType.rollback:
            versions: set[str] = set(
                context.get("deployment_versions", {}).get(proposal.service, set())
            )
            if not proposal.target_version or proposal.target_version not in versions:
                return PolicyResult(
                    decision=PolicyVerdict.deny,
                    risk=RiskTier.medium,
                    reason=(
                        f"target_version {proposal.target_version!r} not found in "
                        f"deployment history for {proposal.service}"
                    ),
                    requires_confirmation_phrase=False,
                )
            return PolicyResult(
                decision=PolicyVerdict.allow,
                risk=RiskTier.medium,
                reason=f"Rollback {proposal.service} to {proposal.target_version}",
                requires_confirmation_phrase=False,
            )

        if proposal.action_type == ActionType.restart:
            if proposal.service == "ledger-db":
                return PolicyResult(
                    decision=PolicyVerdict.allow,
                    risk=RiskTier.high,
                    reason="Restarting ledger-db is high risk and requires confirmation phrase",
                    requires_confirmation_phrase=True,
                )
            return PolicyResult(
                decision=PolicyVerdict.allow,
                risk=RiskTier.low,
                reason=f"Restart {proposal.service} is low risk",
                requires_confirmation_phrase=False,
            )

        if proposal.action_type == ActionType.scale:
            replicas = proposal.replicas
            if replicas is None or replicas < 1 or replicas > 5:
                return PolicyResult(
                    decision=PolicyVerdict.deny,
                    risk=RiskTier.high,
                    reason=f"replicas={replicas!r} out of allowed range 1..5",
                    requires_confirmation_phrase=False,
                )
            current_replicas = int(
                context.get("current_replicas", {}).get(proposal.service, 1)
            )
            if replicas > 2 * max(1, current_replicas):
                return PolicyResult(
                    decision=PolicyVerdict.deny,
                    risk=RiskTier.medium,
                    reason=(
                        f"replicas={replicas} exceeds 2x current_replicas={current_replicas}"
                    ),
                    requires_confirmation_phrase=False,
                )
            return PolicyResult(
                decision=PolicyVerdict.allow,
                risk=RiskTier.medium,
                reason=f"Scale {proposal.service} to {replicas} replicas",
                requires_confirmation_phrase=False,
            )

        if proposal.action_type == ActionType.set_config:
            key = proposal.config_key or ""
            val_str = proposal.config_value or ""

            if key in ALLOWED_CONFIG_BOUNDS:
                try:
                    val_int = int(val_str)
                except ValueError:
                    return PolicyResult(
                        decision=PolicyVerdict.deny,
                        risk=RiskTier.medium,
                        reason=f"Config {key} requires integer value, got {val_str!r}",
                        requires_confirmation_phrase=False,
                    )
                low, high = ALLOWED_CONFIG_BOUNDS[key]
                if val_int < low or val_int > high:
                    return PolicyResult(
                        decision=PolicyVerdict.deny,
                        risk=RiskTier.medium,
                        reason=f"{key}={val_int} outside allowed bounds {low}..{high}",
                        requires_confirmation_phrase=False,
                    )
                if key == "DB_POOL_SIZE":
                    pool_size = float(svc_metrics.get("pool_size", 0))
                    pool_in_use = float(svc_metrics.get("pool_in_use", 0))
                    if (
                        pool_size > 0
                        and (pool_in_use / pool_size) > 0.8
                        and val_int < pool_size
                    ):
                        return PolicyResult(
                            decision=PolicyVerdict.deny,
                            risk=RiskTier.high,
                            reason=(
                                "Directional invariant violation: cannot shrink DB_POOL_SIZE "
                                f"to {val_int} while pool_in_use/pool_size > 0.8"
                            ),
                            requires_confirmation_phrase=False,
                        )
                return PolicyResult(
                    decision=PolicyVerdict.allow,
                    risk=RiskTier.medium,
                    reason=f"Set {key}={val_int} on {proposal.service}",
                    requires_confirmation_phrase=False,
                )

            if key == "FRAUD_CIRCUIT_BREAKER":
                norm = val_str.strip().lower()
                if norm not in ("on", "off"):
                    return PolicyResult(
                        decision=PolicyVerdict.deny,
                        risk=RiskTier.medium,
                        reason=f"FRAUD_CIRCUIT_BREAKER must be 'on' or 'off', got {val_str!r}",
                        requires_confirmation_phrase=False,
                    )
                err_rate = float(svc_metrics.get("error_rate", 0.0))
                if norm == "off" and err_rate > 0.05:
                    return PolicyResult(
                        decision=PolicyVerdict.deny,
                        risk=RiskTier.high,
                        reason=(
                            "Directional invariant violation: cannot disable "
                            f"FRAUD_CIRCUIT_BREAKER while error_rate={err_rate:.3f} > 0.05"
                        ),
                        requires_confirmation_phrase=False,
                    )
                return PolicyResult(
                    decision=PolicyVerdict.allow,
                    risk=RiskTier.medium,
                    reason=f"Set FRAUD_CIRCUIT_BREAKER={norm} on {proposal.service}",
                    requires_confirmation_phrase=False,
                )

            return PolicyResult(
                decision=PolicyVerdict.deny,
                risk=RiskTier.high,
                reason=f"Unknown config_key {key!r}",
                requires_confirmation_phrase=False,
            )

        return PolicyResult(
            decision=PolicyVerdict.deny,
            risk=RiskTier.high,
            reason=f"Unsupported action_type {proposal.action_type!r}",
            requires_confirmation_phrase=False,
        )
