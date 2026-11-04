"""Collect pipeline durations from GitHub Actions to measure security-gate overhead.

Trigger N runs with gates on and N with gates off (workflow_dispatch input
`security_gates`), then run this script; it writes data/pipeline_runs.csv.

    gh workflow run devsecops-pipeline -f security_gates=true    # repeat N times
    gh workflow run devsecops-pipeline -f security_gates=false   # repeat N times
    python experiments/pipeline_overhead.py --repo <owner>/<repo>
"""
import argparse
import csv
import json
import subprocess
from datetime import datetime
from pathlib import Path


def gh(*args: str):
    return json.loads(subprocess.run(["gh", *args], check=True, capture_output=True,
                                     text=True).stdout)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--repo", required=True)
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--out", default="data/pipeline_runs.csv")
    a = p.parse_args()
    runs = gh("api", f"repos/{a.repo}/actions/workflows/pipeline.yml/runs?per_page={a.limit}"
              "&event=workflow_dispatch&status=success")["workflow_runs"]
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    with open(a.out, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["run_id", "gates", "duration_s"])
        for r in runs:
            # The gates input is visible through the jobs: the Semgrep step is skipped when off.
            jobs = gh("api", f"repos/{a.repo}/actions/runs/{r['id']}/jobs")["jobs"]
            sast = next((j for j in jobs if j["name"] == "sast"), None)
            steps = sast["steps"] if sast else []
            gates = any(s["name"].startswith("Semgrep") and s["conclusion"] == "success"
                        for s in steps)
            start = datetime.fromisoformat(r["run_started_at"].replace("Z", "+00:00"))
            end = datetime.fromisoformat(r["updated_at"].replace("Z", "+00:00"))
            w.writerow([r["id"], gates, (end - start).total_seconds()])


if __name__ == "__main__":
    main()
