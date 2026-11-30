# Fraud Service Latency Runbook

## Symptoms
- `payment-api` p95 latency spikes sharply and requests fail due to downstream timeouts.
- `fraud-svc` reports elevated `p95_ms` while `ledger-db` remains healthy.
- Recent deployments on `payment-api` may be unrelated if their timestamps precede or do not touch fraud client settings.

## Diagnosis
1. Compare symptom onset timestamp against recent `payment-api` deployment timestamps and `config_diff_json`.
2. Check `get_dependency_health` for `fraud-svc` latency and error rate.

## Remediation
- Enable the circuit breaker via `set_config` on `payment-api` with `FRAUD_CIRCUIT_BREAKER=on` (or adjust `FRAUD_TIMEOUT_MS` within `200..5000`).
- Never turn `FRAUD_CIRCUIT_BREAKER` off during elevated error rates.
