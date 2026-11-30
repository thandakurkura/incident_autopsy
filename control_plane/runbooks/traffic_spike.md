# Traffic Spike Runbook

## Symptoms
- Sudden surge in `rps` on `payment-api` saturating healthy connection pools and concurrency limits.
- Error rate and p95 latency rise without any bad configuration or downstream fault.

## Diagnosis
1. Compare current `rps` against baseline `rps`.
2. Confirm any recent deployment diff is harmless and unrelated to pool or dependency settings.

## Remediation
- `scale` `payment-api` replicas up (`1..5`, at most `2x` current replicas) to increase effective pool and concurrency capacity.
- Never scale a service to `0` replicas.
