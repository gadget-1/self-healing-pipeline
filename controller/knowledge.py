"""Knowledge (K) of the MAPE-K loop: release history, thresholds and incident log.

Stored as a JSON file so that every decision the controller takes can be
reconstructed afterwards; the incident log doubles as the labelled dataset
described in Section 3.5 of the thesis.
"""
import json
import time
from dataclasses import dataclass, asdict
from pathlib import Path

DEFAULT_THRESHOLDS = {
    "error_rate": 0.05,          # > 5 % of requests answered with 5xx
    "p95_latency_ms": 800.0,     # > 800 ms p95 within the window
    "error_log_lines": 20,       # > 20 ERROR log lines per window
    "min_requests": 20,          # below this, the window is not judged
    "consecutive_windows": 2,    # debounce: violations in N windows in a row
    "grace_period_s": 30,        # ignore the first seconds after a deploy (cold starts)
}


@dataclass
class Release:
    version: str        # semantic label, e.g. git SHA
    artefact: str       # Lambda version number or ECS task-definition ARN
    deployed_at: float
    status: str = "candidate"   # candidate | healthy | rolled_back


class Knowledge:
    def __init__(self, path: str | Path, thresholds: dict | None = None):
        self.path = Path(path)
        self.thresholds = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
        self.releases: list[Release] = []
        self.incidents: list[dict] = []
        if self.path.exists():
            raw = json.loads(self.path.read_text())
            self.releases = [Release(**r) for r in raw.get("releases", [])]
            self.incidents = raw.get("incidents", [])
            self.thresholds.update(raw.get("thresholds", {}))

    # -- release history -------------------------------------------------
    def record_deploy(self, version: str, artefact: str, ts: float | None = None) -> Release:
        rel = Release(version=version, artefact=artefact, deployed_at=ts or time.time())
        self.releases.append(rel)
        self.save()
        return rel

    def current(self) -> Release | None:
        return self.releases[-1] if self.releases else None

    def last_healthy(self, before: Release | None = None) -> Release | None:
        for rel in reversed(self.releases):
            if rel is before:
                continue
            if rel.status == "healthy":
                return rel
        return None

    def mark(self, release: Release, status: str) -> None:
        release.status = status
        self.save()

    # -- incidents -------------------------------------------------------
    def log_incident(self, **fields) -> None:
        self.incidents.append(fields)
        self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({
            "thresholds": self.thresholds,
            "releases": [asdict(r) for r in self.releases],
            "incidents": self.incidents,
        }, indent=2))
