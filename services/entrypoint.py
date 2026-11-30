"""Unified local entrypoint selecting microservice by SERVICE_ROLE."""

import os

import uvicorn

ROLE_TO_APP = {
    "payment_api": "services.payment_api.app:app",
    "fraud_svc": "services.fraud_svc.app:app",
    "ledger_db": "services.ledger_db.app:app",
    "loadgen": "services.loadgen.app:app",
}


def main() -> None:
    role = os.getenv("SERVICE_ROLE", "payment_api")
    if role not in ROLE_TO_APP:
        raise ValueError(f"Unknown SERVICE_ROLE: {role!r}")
    port = int(os.getenv("SERVICE_PORT", "8001"))
    uvicorn.run(ROLE_TO_APP[role], host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
