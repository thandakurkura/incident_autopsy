# Incident Autopsy

Local SRE copilot for simulated production web services.

## Quickstart (Local Python / Uvicorn)

```bash
pip install -e ".[dev]"
cp .env.example .env
python scripts/dev_up.py
```

### Local Service Ports
- `control-plane`: `http://localhost:8000`
- `payment-api`: `http://localhost:8001`
- `fraud-svc`: `http://localhost:8002`
- `ledger-db`: `http://localhost:8003`
- `loadgen`: `http://localhost:8004`
- `payment-api-shadow`: `http://localhost:8005`
