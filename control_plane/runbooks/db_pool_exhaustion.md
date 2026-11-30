# DB Pool Exhaustion Runbook

## Symptoms
- Elevated HTTP 5xx error rates and rising p95 latency on `payment-api`.
- `pool_in_use` approaches or equals `pool_size`.
- Logs show connection acquisition timeouts against `ledger-db`.

## Diagnosis
1. Check recent deployments on `payment-api` for changes to `DB_POOL_SIZE`.
2. Verify `ledger-db` health and latency to rule out downstream database stalls.

## Remediation
- If caused by a recent deployment reducing `DB_POOL_SIZE`, `rollback` to the last known healthy version or `set_config` `DB_POOL_SIZE` to at least `15` (within `5..100`).
- Never shrink `DB_POOL_SIZE` while `pool_in_use / pool_size > 0.8`.
