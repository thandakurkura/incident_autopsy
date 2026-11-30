"""In-memory rolling metrics container for simulated microservices."""

from collections import deque
from dataclasses import dataclass, field


@dataclass
class MetricsStore:
    """Tracks recent request latencies and error counts in memory."""

    latencies_ms: deque[float] = field(default_factory=lambda: deque(maxlen=500))
    errors: deque[int] = field(default_factory=lambda: deque(maxlen=500))

    def record(self, latency_ms: float, is_error: bool) -> None:
        self.latencies_ms.append(latency_ms)
        self.errors.append(1 if is_error else 0)

    def error_rate(self) -> float:
        if not self.errors:
            return 0.0
        return sum(self.errors) / len(self.errors)

    def percentile(self, pct: float) -> float:
        if not self.latencies_ms:
            return 0.0
        ordered = sorted(self.latencies_ms)
        idx = min(len(ordered) - 1, max(0, int((pct / 100.0) * (len(ordered) - 1))))
        return float(ordered[idx])
