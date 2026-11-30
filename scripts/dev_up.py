"""Local process launcher for all 6 Incident Autopsy backend services (ports 8000-8005)."""

from __future__ import annotations

import argparse
import importlib
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class ServiceSpec:
    name: str
    app_target: str
    port: int
    env: dict[str, str]


SERVICES: list[ServiceSpec] = [
    ServiceSpec(
        name="ledger-db",
        app_target="services.ledger_db.app:app",
        port=8003,
        env={
            "SERVICE_ROLE": "ledger_db",
            "SERVICE_NAME": "ledger-db",
            "SERVICE_PORT": "8003",
            "SERVICE_VERSION": "v1.2.0",
        },
    ),
    ServiceSpec(
        name="fraud-svc",
        app_target="services.fraud_svc.app:app",
        port=8002,
        env={
            "SERVICE_ROLE": "fraud_svc",
            "SERVICE_NAME": "fraud-svc",
            "SERVICE_PORT": "8002",
            "SERVICE_VERSION": "v1.1.0",
        },
    ),
    ServiceSpec(
        name="payment-api",
        app_target="services.payment_api.app:app",
        port=8001,
        env={
            "SERVICE_ROLE": "payment_api",
            "SERVICE_NAME": "payment-api",
            "SERVICE_PORT": "8001",
            "SERVICE_VERSION": "v1.3.2",
            "LEDGER_DB_URL": "http://localhost:8003",
            "FRAUD_SVC_URL": "http://localhost:8002",
        },
    ),
    ServiceSpec(
        name="loadgen",
        app_target="services.loadgen.app:app",
        port=8004,
        env={
            "SERVICE_ROLE": "loadgen",
            "SERVICE_NAME": "loadgen",
            "SERVICE_PORT": "8004",
            "SERVICE_VERSION": "v1.0.0",
            "TARGET_URL": "http://localhost:8001",
        },
    ),
    ServiceSpec(
        name="payment-api-shadow",
        app_target="services.payment_api.app:app",
        port=8005,
        env={
            "SERVICE_ROLE": "payment_api",
            "SERVICE_NAME": "payment-api-shadow",
            "SERVICE_PORT": "8005",
            "SERVICE_VERSION": "v1.3.2",
            "IS_SHADOW": "1",
            "LEDGER_DB_URL": "http://localhost:8003",
            "FRAUD_SVC_URL": "http://localhost:8002",
        },
    ),
    ServiceSpec(
        name="control-plane",
        app_target="control_plane.main:app",
        port=8000,
        env={
            "PAYMENT_API_URL": "http://localhost:8001",
            "FRAUD_SVC_URL": "http://localhost:8002",
            "LEDGER_DB_URL": "http://localhost:8003",
            "LOADGEN_URL": "http://localhost:8004",
            "PAYMENT_SHADOW_URL": "http://localhost:8005",
        },
    ),
]


def run_check() -> int:
    """Validate service definitions and importability without spawning servers."""
    if str(ROOT_DIR) not in sys.path:
        sys.path.insert(0, str(ROOT_DIR))

    ports = [svc.port for svc in SERVICES]
    if len(ports) != 6 or sorted(ports) != [8000, 8001, 8002, 8003, 8004, 8005]:
        print(f"ERROR: expected ports 8000-8005, got {ports}", file=sys.stderr)
        return 1

    for svc in SERVICES:
        module_name, attr_name = svc.app_target.split(":", 1)
        try:
            mod = importlib.import_module(module_name)
        except ModuleNotFoundError as exc:
            print(f"WARN: dependency missing while importing {module_name}: {exc}")
            continue
        if not hasattr(mod, attr_name):
            print(f"ERROR: {svc.app_target} missing attribute {attr_name}", file=sys.stderr)
            return 1
        print(f"OK: {svc.name} -> {svc.app_target} (port {svc.port})")

    print("dev_up --check passed (6 services configured on ports 8000-8005).")
    return 0


def run_servers() -> int:
    """Launch all 6 backend uvicorn processes and wait until interrupted."""
    procs: list[tuple[ServiceSpec, subprocess.Popen[bytes]]] = []

    def _shutdown(_signum: int, _frame: object) -> None:
        for _svc, proc in procs:
            if proc.poll() is None:
                proc.terminate()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    try:
        for svc in SERVICES:
            env = os.environ.copy()
            env.update(svc.env)
            cmd = [
                sys.executable,
                "-m",
                "uvicorn",
                svc.app_target,
                "--host",
                "127.0.0.1",
                "--port",
                str(svc.port),
            ]
            proc = subprocess.Popen(cmd, cwd=str(ROOT_DIR), env=env)
            procs.append((svc, proc))
            print(f"Started {svc.name} on http://127.0.0.1:{svc.port} (pid={proc.pid})")

        while True:
            for svc, proc in procs:
                code = proc.poll()
                if code is not None:
                    print(f"Service {svc.name} exited with code {code}", file=sys.stderr)
                    return code or 1
            time.sleep(0.5)
    finally:
        for _svc, proc in procs:
            if proc.poll() is None:
                proc.terminate()
        for _svc, proc in procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage local Incident Autopsy services.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate service configuration and imports without starting servers.",
    )
    args = parser.parse_args()
    if args.check:
        return run_check()
    return run_servers()


if __name__ == "__main__":
    raise SystemExit(main())
