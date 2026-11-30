"""Scenario metadata and ground-truth definitions (docs/prd.md Section 5)."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ScenarioDefinition:
    id: str
    title: str
    category: str
    target_service: str
    description: str


SCENARIOS: dict[str, ScenarioDefinition] = {
    "bad_deploy_pool": ScenarioDefinition(
        id="bad_deploy_pool",
        title="Scenario 1: Bad Deploy Pool Exhaustion",
        category="bad_deploy",
        target_service="payment-api",
        description="payment-api v1.4.0 lowers DB_POOL_SIZE from 20 to 2.",
    ),
    "memory_leak": ScenarioDefinition(
        id="memory_leak",
        title="Scenario 3: Memory Leak OOM",
        category="resource_exhaustion",
        target_service="payment-api",
        description="payment-api memory_mb grows per request until OOM failures.",
    ),
}
