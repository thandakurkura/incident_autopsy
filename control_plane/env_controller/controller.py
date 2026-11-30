"""Deterministic HTTP controller for applying and undoing simulated service actions."""

import json

import httpx
from sqlalchemy import desc, select

from control_plane.config import get_settings
from control_plane.db.models import DeploymentRecord
from control_plane.db.session import get_session_factory
from control_plane.schemas import ActionProposal, ActionType


class EnvController:
    """Applies allowlisted remediation actions to simulated services via HTTP admin APIs."""

    def __init__(self, database_url: str | None = None) -> None:
        self.database_url = database_url

    @staticmethod
    def service_url(service: str, shadow: bool = False) -> str:
        settings = get_settings()
        if shadow and service == "payment-api":
            return settings.payment_shadow_url
        mapping = {
            "payment-api": settings.payment_api_url,
            "fraud-svc": settings.fraud_svc_url,
            "ledger-db": settings.ledger_db_url,
        }
        if service not in mapping:
            raise ValueError(f"Unknown service: {service!r}")
        return mapping[service]

    async def get_current_config(self, service: str, shadow: bool = False) -> dict:
        """Fetch current version and env/pool snapshot for undo support."""
        base_url = self.service_url(service, shadow=shadow)
        current = {
            "version": "v1.3.2",
            "env": {
                "DB_POOL_SIZE": "20",
                "REPLICAS": "1",
                "FRAUD_TIMEOUT_MS": "1000",
                "FRAUD_CIRCUIT_BREAKER": "off",
            },
            "memory_mb": 120.0,
        }
        async with httpx.AsyncClient(timeout=2.0) as client:
            try:
                resp = await client.get(f"{base_url}/metrics")
                if resp.status_code == 200:
                    data = resp.json()
                    replicas = max(1, int(data.get("replicas", 1)))
                    pool_size = max(1, int(data.get("pool_size", 20)))
                    per_replica_pool = max(1, pool_size // replicas)
                    current["version"] = str(data.get("version", "v1.3.2"))
                    current["env"]["REPLICAS"] = str(replicas)
                    current["env"]["DB_POOL_SIZE"] = str(per_replica_pool)
                    current["memory_mb"] = float(data.get("memory_mb", 120.0))
            except httpx.HTTPError:
                pass
        return current

    async def _lookup_deployment_bundle(self, service: str, version: str) -> dict[str, str]:
        session_factory = get_session_factory(self.database_url)
        async with session_factory() as session:
            row = (
                (
                    await session.execute(
                        select(DeploymentRecord)
                        .where(
                            DeploymentRecord.service == service,
                            DeploymentRecord.version == version,
                        )
                        .order_by(desc(DeploymentRecord.id))
                        .limit(1)
                    )
                )
                .scalars()
                .first()
            )
        if row is not None:
            return {str(k): str(v) for k, v in json.loads(row.config_bundle_json).items()}
        return {"DB_POOL_SIZE": "20", "REPLICAS": "1"}

    async def apply_action(self, proposal: ActionProposal, shadow: bool = False) -> dict:
        """Apply an allowlisted action and return previous_config for undo."""
        previous_config = await self.get_current_config(proposal.service, shadow=shadow)
        if proposal.action_type == ActionType.escalate:
            return previous_config

        base_url = self.service_url(proposal.service, shadow=shadow)
        async with httpx.AsyncClient(timeout=3.0) as client:
            if proposal.action_type == ActionType.restart:
                await client.post(f"{base_url}/admin/restart")
            elif proposal.action_type == ActionType.rollback:
                target_ver = proposal.target_version or "v1.3.2"
                bundle = await self._lookup_deployment_bundle(proposal.service, target_ver)
                await client.post(
                    f"{base_url}/admin/config",
                    json={"version": target_ver, "env": bundle},
                )
            elif proposal.action_type == ActionType.scale:
                replicas = str(proposal.replicas or 1)
                await client.post(
                    f"{base_url}/admin/config",
                    json={"version": previous_config["version"], "env": {"REPLICAS": replicas}},
                )
            elif proposal.action_type == ActionType.set_config:
                key = proposal.config_key or ""
                val = proposal.config_value or ""
                await client.post(
                    f"{base_url}/admin/config",
                    json={"version": previous_config["version"], "env": {key: val}},
                )
        return previous_config

    async def undo_action(
        self, service: str, previous_config: dict, shadow: bool = False
    ) -> None:
        """Restore a service's previous configuration snapshot."""
        base_url = self.service_url(service, shadow=shadow)
        version = str(previous_config.get("version", "v1.3.2"))
        env = {str(k): str(v) for k, v in previous_config.get("env", {}).items()}
        async with httpx.AsyncClient(timeout=3.0) as client:
            try:
                await client.post(
                    f"{base_url}/admin/config",
                    json={"version": version, "env": env},
                )
            except httpx.HTTPError:
                pass
