"""Single-port launcher for Embarko / cloud deployment (serves UI + API on $PORT)."""

import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import uvicorn

ROOT_DIR = Path(__file__).resolve().parent

INTERNAL_SERVICES = [
    {
        "name": "ledger-db",
        "app": "services.ledger_db.app:app",
        "port": 8004,
        "env": {
            "SERVICE_ROLE": "ledger_db",
            "SERVICE_NAME": "ledger-db",
            "SERVICE_PORT": "8004",
            "SERVICE_VERSION": "v1.2.0",
        },
    },
    {
        "name": "fraud-svc",
        "app": "services.fraud_svc.app:app",
        "port": 8003,
        "env": {
            "SERVICE_ROLE": "fraud_svc",
            "SERVICE_NAME": "fraud-svc",
            "SERVICE_PORT": "8003",
            "SERVICE_VERSION": "v1.1.0",
        },
    },
    {
        "name": "payment-api",
        "app": "services.payment_api.app:app",
        "port": 8001,
        "env": {
            "SERVICE_ROLE": "payment_api",
            "SERVICE_NAME": "payment-api",
            "SERVICE_PORT": "8001",
            "SERVICE_VERSION": "v1.3.2",
            "FRAUD_SVC_URL": "http://127.0.0.1:8003",
            "LEDGER_DB_URL": "http://127.0.0.1:8004",
        },
    },
    {
        "name": "payment-api-shadow",
        "app": "services.payment_api.app:app",
        "port": 8002,
        "env": {
            "SERVICE_ROLE": "payment_api",
            "SERVICE_NAME": "payment-api-shadow",
            "SERVICE_PORT": "8002",
            "SERVICE_VERSION": "v1.3.2",
            "SHADOW_MODE": "1",
            "IS_SHADOW": "1",
            "FRAUD_SVC_URL": "http://127.0.0.1:8003",
            "LEDGER_DB_URL": "http://127.0.0.1:8004",
        },
    },
    {
        "name": "loadgen",
        "app": "services.loadgen.app:app",
        "port": 8005,
        "env": {
            "SERVICE_ROLE": "loadgen",
            "SERVICE_NAME": "loadgen",
            "SERVICE_PORT": "8005",
            "SERVICE_VERSION": "v1.0.0",
            "TARGET_URL": "http://127.0.0.1:8001",
        },
    },
]


def _wait_for_health(ports: list[int], timeout_sec: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_sec
    pending = set(ports)
    while pending and time.monotonic() < deadline:
        for port in list(pending):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=0.5) as resp:
                    if resp.status == 200:
                        pending.discard(port)
            except (urllib.error.URLError, TimeoutError, OSError):
                pass
        if pending:
            time.sleep(0.25)


def main() -> None:
    os.makedirs("data", exist_ok=True)
    os.environ.setdefault("PAYMENT_API_URL", "http://127.0.0.1:8001")
    os.environ.setdefault("PAYMENT_SHADOW_URL", "http://127.0.0.1:8002")
    os.environ.setdefault("FRAUD_SVC_URL", "http://127.0.0.1:8003")
    os.environ.setdefault("LEDGER_DB_URL", "http://127.0.0.1:8004")
    os.environ.setdefault("LOADGEN_URL", "http://127.0.0.1:8005")
    if not os.getenv("GEMINI_API_KEY", "").strip():
        os.environ["REPLAY_MODE"] = "1"

    children: list[subprocess.Popen[bytes]] = []

    def _cleanup(*_args: object) -> None:
        for proc in children:
            if proc.poll() is None:
                proc.terminate()
        for proc in children:
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()

    signal.signal(signal.SIGINT, _cleanup)
    signal.signal(signal.SIGTERM, _cleanup)

    try:
        for svc in INTERNAL_SERVICES:
            env = os.environ.copy()
            env.update(svc["env"])
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    svc["app"],
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(svc["port"]),
                    "--log-level",
                    "warning",
                ],
                cwd=str(ROOT_DIR),
                env=env,
            )
            children.append(proc)

        _wait_for_health([int(s["port"]) for s in INTERNAL_SERVICES])

        port = int(os.getenv("PORT", "8000"))
        uvicorn.run("control_plane.main:app", host="0.0.0.0", port=port)
    finally:
        _cleanup()


if __name__ == "__main__":
    main()
