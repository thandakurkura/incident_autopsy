"""In-memory rolling metrics container for simulated microservices."""

from collections import deque
from dataclasses import dataclass, field
import time


@dataclass
class MetricsStore:
    """Tracks recent request timestamps, latencies, and error counts in memory."""

    window_sec: float = 60.0
    max_samples: int = 500
    samples: deque[tuple[float, float, bool]] = field(default_factory=lambda: deque(maxlen=500))

    def record(self, latency_ms: float, is_error: bool) -> None:
        self.samples.append((time.monotonic(), latency_ms, is_error))

    def reset(self) -> None:
        self.samples.clear()

    def _recent(self) -> list[tuple[float, float, bool]]:
        cutoff = time.monotonic() - self.window_sec
        return [s for s in self.samples if s[0] >= cutoff]

    def rps(self) -> float:
        recent = self._recent()
        if not recent:
            return 0.0
        span = max(1.0, time.monotonic() - recent[0][0])
        return round(len(recent) / min(span, self.window_sec), 3)

    def error_rate(self) -> float:
        recent = self._recent()
        if not recent:
            return 0.0
        errors = sum(1 for _, _, err in recent if err)
        return round(errors / len(recent), 4)

    def percentile(self, pct: float) -> float:
        recent = self._recent()
        if not recent:
            return 0.0
        ordered = sorted(lat for _, lat, _ in recent)
        idx = min(len(ordered) - 1, max(0, int((pct / 100.0) * (len(ordered) - 1))))
        return round(float(ordered[idx]), 2)
