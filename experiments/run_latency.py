"""Fault-free latency and cost runs (RQ3): 2 models x 3 load levels.

For each combination, k6 applies a constant arrival rate for DURATION and
writes raw samples to data/latency/<arch>-<rate>/k6.json. For Lambda, the
REPORT lines are then aggregated with CloudWatch Logs Insights to obtain the
number of cold starts and the mean billed duration used by the cost model.

    python experiments/run_latency.py --config experiments/config.json
"""
import argparse
import json
import subprocess
import time
from pathlib import Path

import boto3

ROOT = Path(__file__).resolve().parents[1]
LOADS = [1, 20, 100]  # req/s: low / medium / high

INSIGHTS = """filter @type = "REPORT"
| stats count(*) as invocations, count(@initDuration) as cold_starts,
        avg(@billedDuration) as billed_ms_avg, avg(@initDuration) as init_ms_avg"""


def lambda_report_stats(log_group: str, start: float, end: float, region: str) -> dict:
    logs = boto3.client("logs", region_name=region)
    time.sleep(60)  # REPORT lines reach CloudWatch Logs with a delay
    qid = logs.start_query(logGroupName=log_group, startTime=int(start), endTime=int(end),
                           queryString=INSIGHTS)["queryId"]
    while True:
        res = logs.get_query_results(queryId=qid)
        if res["status"] in ("Complete", "Failed", "Cancelled"):
            break
        time.sleep(1)
    row = res["results"][0] if res["results"] else []
    return {f["field"]: float(f["value"]) for f in row}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--config", default="experiments/config.json")
    p.add_argument("--duration", default="10m")
    p.add_argument("--region", default="eu-north-1")
    p.add_argument("--archs", default="lambda,ecs")
    p.add_argument("--loads", default=",".join(map(str, LOADS)))
    p.add_argument("--out", default="data/latency", help="data/pilot/latency for pilots")
    a = p.parse_args()
    cfg = json.loads((ROOT / a.config).read_text())
    for arch in a.archs.split(","):
        for rate in map(int, a.loads.split(",")):
            out = ROOT / a.out / f"{arch}-{rate}"
            out.mkdir(parents=True, exist_ok=True)
            url = cfg["targets"][arch]["url"] + "/api/items"
            start = time.time()
            subprocess.run(["k6", "run", "--quiet", "-e", f"TARGET_URL={url}", "-e", f"RATE={rate}",
                            "-e", f"DURATION={a.duration}", "--out", f"json={out / 'k6.json'}",
                            "--summary-export", str(out / "summary.json"), "experiments/load.js"],
                           check=True, cwd=ROOT)
            end = time.time()
            meta = {"arch": arch, "rate": rate, "start": start, "end": end}
            if arch == "lambda":
                meta.update(lambda_report_stats(cfg["targets"][arch]["log_group"], start, end,
                                                a.region))
            (out / "meta.json").write_text(json.dumps(meta, indent=2))
            time.sleep(cfg["cooldown_seconds"])


if __name__ == "__main__":
    main()
