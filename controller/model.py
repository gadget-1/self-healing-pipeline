"""Plain data types shared by the MAPE-K phases."""
from dataclasses import dataclass, field
from enum import Enum


@dataclass(frozen=True)
class Observation:
    """One monitoring sample aggregated over the last window (Monitor output)."""
    ts: float
    requests: int
    errors_5xx: int
    p95_latency_ms: float
    error_log_lines: int
    log_signatures: tuple = ()

    @property
    def error_rate(self) -> float:
        return self.errors_5xx / self.requests if self.requests else 0.0


@dataclass(frozen=True)
class Symptom:
    """A rule violation detected by the Analyze phase."""
    rule: str
    value: float
    threshold: float


class Action(str, Enum):
    NONE = "none"
    ROLLBACK = "rollback"
    ESCALATE = "escalate"


@dataclass
class Plan:
    action: Action
    reason: str = ""
    target_version: str | None = None
    symptoms: list = field(default_factory=list)
