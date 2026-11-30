# Memory Leak Runbook

## Symptoms
- `payment-api` `memory_mb` climbs steadily per request toward the container limit (512 MB).
- Error rate spikes once memory approaches OOM threshold.

## Diagnosis
1. Query `memory_mb` metric trend for `payment-api`.
2. Check logs for memory allocation warnings or OOM errors.

## Remediation
- `restart` `payment-api` to reclaim leaked memory and restore healthy baseline.
- Verify `memory_mb < 0.8 * 512.0` during post-action validation.
