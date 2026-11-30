"""Fair bounded single-prompt baseline for comparison against the full agent."""

import json
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel
from sqlalchemy import desc, select

from control_plane.db.models import DeploymentRecord, LogRecord, MetricRecord
from control_plane.db.session import get_session_factory
from control_plane.llm.client import LLMClient
from control_plane.schemas import ActionProposal, HypothesisCategory

SYSTEM_PROMPT = (
    "You are an SRE assistant. Given a bounded snapshot of recent metrics, logs, and "
    "deployments, identify the root-cause category and propose a single remediation action."
)


class BaselineOutput(BaseModel):
    category: HypothesisCategory
    action: ActionProposal


class BoundedBaseline:
    """Single-prompt baseline receiving 60s metrics, top 50 ERROR/WARN logs, last 5 deploys."""

    def __init__(
        self,
        llm_client: LLMClient | None = None,
        database_url: str | None = None,
    ) -> None:
        self.database_url = database_url
        self.llm_client = llm_client or LLMClient(database_url=database_url)

    async def build_snapshot(self, service: str) -> dict:
        """Build deterministic bounded snapshot from SQLite."""
        cutoff = (datetime.now(UTC) - timedelta(seconds=60)).isoformat()
        session_factory = get_session_factory(self.database_url)
        async with session_factory() as session:
            metrics = (
                (
                    await session.execute(
                        select(MetricRecord).where(
                            MetricRecord.service == service,
                            MetricRecord.ts >= cutoff,
                        )
                    )
                )
                .scalars()
                .all()
            )
            logs = (
                (
                    await session.execute(
                        select(LogRecord)
                        .where(
                            LogRecord.service == service,
                            LogRecord.level.in_(("ERROR", "WARN")),
                        )
                        .order_by(desc(LogRecord.id))
                        .limit(50)
                    )
                )
                .scalars()
                .all()
            )
            deploys = (
                (
                    await session.execute(
                        select(DeploymentRecord)
                        .where(DeploymentRecord.service == service)
                        .order_by(desc(DeploymentRecord.id))
                        .limit(5)
                    )
                )
                .scalars()
                .all()
            )

        agg: dict[str, list[float]] = {}
        for m in metrics:
            agg.setdefault(m.name, []).append(float(m.value))
        agg_summary = {
            k: round(sum(v) / len(v), 4) for k, v in agg.items() if v
        }

        return {
            "service": service,
            "metrics_60s_avg": agg_summary,
            "logs": [f"[{lg.level}] {lg.msg[:300]}" for lg in logs],
            "deployments": [
                {
                    "version": d.version,
                    "ts": d.ts,
                    "diff": d.config_diff_json,
                }
                for d in deploys
            ],
        }

    async def run(self, service: str, scenario_id: str | None = None) -> BaselineOutput:
        """Run single bounded LLM call with no tools, verifier, Skeptic, or shadow test."""
        snapshot = await self.build_snapshot(service)
        raw = await self.llm_client.complete_json(
            agent="baseline",
            system=SYSTEM_PROMPT,
            user=json.dumps(snapshot),
            schema=BaselineOutput,
            scenario_id=scenario_id,
            step_index=0,
        )
        return BaselineOutput.model_validate(raw)
