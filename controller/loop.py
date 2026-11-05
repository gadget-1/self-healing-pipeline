"""The MAPE-K loop that ties the four phases to the shared Knowledge.

The loop is deliberately free of AWS specifics: Monitor and Executor are
injected, which lets the same loop drive both deployment targets and lets the
unit tests run it against fakes.
"""
import json
import time
from pathlib import Path

from .analyze import RuleAnalyzer
from .knowledge import Knowledge
from .model import Action
from .plan import make_plan


class MapeKLoop:
    def __init__(self, kb: Knowledge, monitor, executor, event_log: str | Path,
                 clock=time.time, promote_after_s: float = 300, recovery_windows: int = 2):
        self.kb, self.monitor, self.executor = kb, monitor, executor
        self.analyzer = RuleAnalyzer(kb.thresholds)
        self.clock = clock
        self.promote_after_s = promote_after_s
        self.recovery_windows = recovery_windows
        self.event_log = Path(event_log)
        self.event_log.parent.mkdir(parents=True, exist_ok=True)

    def _emit(self, event: str, **fields) -> None:
        with self.event_log.open("a") as fh:
            fh.write(json.dumps({"ts": self.clock(), "event": event, **fields}) + "\n")

    def step(self) -> str:
        """Run one Monitor-Analyze-Plan-Execute iteration; returns the action taken."""
        current = self.kb.current()
        obs = self.monitor.observe()                                          # M
        self._emit("observation", error_rate=round(obs.error_rate, 4),
                   p95_ms=round(obs.p95_latency_ms, 1), err_logs=obs.error_log_lines,
                   requests=obs.requests, log_signatures=list(obs.log_signatures),
                   release=current.version if current else None)
        in_grace = bool(current) and (
            obs.ts - current.deployed_at < self.kb.thresholds["grace_period_s"])
        symptoms = self.analyzer.analyze(obs, in_grace_period=in_grace)       # A
        plan = make_plan(symptoms, self.kb)                                   # P
        if plan.action is Action.ROLLBACK:                                    # E
            detected = self.clock()
            self._emit("anomaly_detected", rules=plan.reason, release=current.version)
            target = next(r for r in self.kb.releases if r.version == plan.target_version)
            timing = self.executor.rollback(target.artefact)
            self._emit("rollback_executed", to=target.version, **timing)
            self.kb.mark(current, "rolled_back")
            self.kb.record_deploy(target.version, target.artefact, ts=self.clock())
            self.kb.mark(self.kb.current(), "healthy")
            recovered = self._await_recovery()
            self.kb.log_incident(release=current.version, rules=plan.reason,
                                 detected_at=detected, recovered_at=recovered,
                                 rolled_back_to=target.version, **timing)
            self.analyzer.reset()
            return "rollback"
        if plan.action is Action.ESCALATE:
            self._emit("escalate", reason=plan.reason)
            return "escalate"
        if (current and current.status == "candidate"
                and obs.ts - current.deployed_at >= self.promote_after_s):
            self.kb.mark(current, "healthy")
            self._emit("promoted", release=current.version)
        return "none"

    def _await_recovery(self, max_windows: int = 60) -> float | None:
        """Recovery = `recovery_windows` consecutive windows without any rule violation."""
        checker = RuleAnalyzer({**self.kb.thresholds, "consecutive_windows": 1})
        healthy = 0
        for _ in range(max_windows):
            obs = self.monitor.observe()
            violations = checker.analyze(obs)
            healthy = healthy + 1 if not violations else 0
            self._emit("recovery_window", error_rate=round(obs.error_rate, 4),
                       p95_ms=round(obs.p95_latency_ms, 1), err_logs=obs.error_log_lines,
                       requests=obs.requests, log_signatures=list(obs.log_signatures),
                       violations=[s.rule for s in violations])
            if healthy >= self.recovery_windows:
                ts = self.clock()
                self._emit("recovered")
                return ts
        self._emit("recovery_timeout")
        return None

    def run(self, duration_s: float) -> None:
        end = self.clock() + duration_s
        while self.clock() < end:
            self.step()
