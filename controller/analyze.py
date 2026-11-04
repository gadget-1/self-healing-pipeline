"""Analyze (A): rule-based anomaly detection with debouncing.

Three rules map onto the three fault scenarios of the experiment:
  * error-rate rule   -> crashing release
  * p95-latency rule  -> performance regression
  * log-pattern rule  -> failing downstream dependency
A symptom is only reported once the same rule has fired in
`consecutive_windows` successive windows, which suppresses one-off spikes
(e.g. a single cold start) that would otherwise cause false rollbacks.
"""
from collections import defaultdict

from .model import Observation, Symptom


class RuleAnalyzer:
    def __init__(self, thresholds: dict):
        self.t = thresholds
        self._streak: dict[str, int] = defaultdict(int)

    def reset(self) -> None:
        self._streak.clear()

    def _violations(self, obs: Observation) -> list[Symptom]:
        if obs.requests < self.t["min_requests"]:
            return []
        found = []
        if obs.error_rate > self.t["error_rate"]:
            found.append(Symptom("error_rate", obs.error_rate, self.t["error_rate"]))
        if obs.p95_latency_ms > self.t["p95_latency_ms"]:
            found.append(Symptom("p95_latency_ms", obs.p95_latency_ms, self.t["p95_latency_ms"]))
        if obs.error_log_lines > self.t["error_log_lines"]:
            found.append(Symptom("error_log_lines", obs.error_log_lines, self.t["error_log_lines"]))
        return found

    def analyze(self, obs: Observation, in_grace_period: bool = False) -> list[Symptom]:
        if in_grace_period:
            return []
        current = self._violations(obs)
        fired = {s.rule for s in current}
        for rule in list(self._streak):
            if rule not in fired:
                self._streak[rule] = 0
        confirmed = []
        for s in current:
            self._streak[s.rule] += 1
            if self._streak[s.rule] >= self.t["consecutive_windows"]:
                confirmed.append(s)
        return confirmed
