"""Deterministic Executor with atomic kill-switch check, idempotency, and DRY_RUN."""

import json

from control_plane.config import get_settings
from control_plane.db.models import ActionRecord, SystemState
from control_plane.db.session import db_write_lock, get_session_factory
from control_plane.env_controller.controller import EnvController
from control_plane.schemas import ActionProposal, ActionType


class KillSwitchActiveError(RuntimeError):
    """Raised when the persisted SQLite kill-switch is active."""


class Executor:
    """Executes approved actions idempotently and stores previous_config_json for undo."""

    def __init__(
        self,
        env_controller: EnvController | None = None,
        database_url: str | None = None,
    ) -> None:
        self.database_url = database_url
        self.env_controller = env_controller or EnvController(database_url=database_url)

    async def execute(self, action_id: int) -> ActionRecord:
        """Execute an action by ID, checking kill-switch and DRY_RUN=1 atomically."""
        session_factory = get_session_factory(self.database_url)

        async with db_write_lock:
            async with session_factory() as session:
                ks = await session.get(SystemState, "kill_switch")
                if ks is not None and ks.value == "1":
                    raise KillSwitchActiveError("Kill switch is active; execution aborted")

                action = await session.get(ActionRecord, action_id)
                if action is None:
                    raise KeyError(f"Action {action_id} not found")

                if action.status in ("executed", "dry_run"):
                    return action

                if get_settings().dry_run:
                    action.status = "dry_run"
                    await session.commit()
                    return action

                params = json.loads(action.params_json)
                proposal = ActionProposal(
                    action_type=ActionType(action.type),
                    service=str(params.get("service", "payment-api")),
                    target_version=params.get("target_version"),
                    replicas=params.get("replicas"),
                    config_key=params.get("config_key"),
                    config_value=params.get("config_value"),
                    reason=params.get("reason"),
                    rationale=str(params.get("rationale", "")),
                    expected_effect=str(params.get("expected_effect", "")),
                    rollback_plan=str(params.get("rollback_plan", "")),
                )

        previous_config = await self.env_controller.apply_action(proposal)

        async with db_write_lock:
            async with session_factory() as session:
                action = await session.get(ActionRecord, action_id)
                if action is None:
                    raise KeyError(f"Action {action_id} not found")
                action.previous_config_json = json.dumps(previous_config)
                action.status = "executed"
                await session.commit()
                return action
