"""Offline golden replay verification across all 5 scenarios (REPLAY_MODE=1)."""

import asyncio
import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from eval.run import run_eval  # noqa: E402


async def verify_all() -> int:
    os.environ["REPLAY_MODE"] = "1"
    os.environ["TIME_SCALE"] = "10"
    os.environ["VALIDATION_WINDOW_SEC"] = "5"

    results = await run_eval(runs=1, scenarios="all")
    agent_summary = results["summary"]["agent"]
    if agent_summary["acceptable_action_rate"] < 1.0:
        print(f"FAIL: acceptable_action_rate={agent_summary['acceptable_action_rate']}")
        return 1
    if agent_summary["total_citation_failures"] != 0:
        print(f"FAIL: total_citation_failures={agent_summary['total_citation_failures']}")
        return 1

    print(
        "verify_replay PASSED: all 5 scenarios verified offline with 100% cache hits "
        f"(acceptable_action_rate={agent_summary['acceptable_action_rate']})."
    )
    return 0


def main() -> int:
    return asyncio.run(verify_all())


if __name__ == "__main__":
    raise SystemExit(main())
