"""Execute the fault-injection experiment (thesis Section 3.4).

2 deployment models x (3 fault scenarios + 1 fault-free control) x 10 repetitions
= 80 runs, executed in a seeded random order. Every run archives its raw
telemetry under data/raw/<run_id>/ so the dataset can be re-analysed later
(and reused as labelled training data in the HEBUT Part 2 extension).

Prerequisites: `terraform apply` done, images for every fault mode pushed
(see README), `k6` on PATH, AWS credentials for eu-north-1.

    python experiments/run_matrix.py --config experiments/config.json
"""
import argparse
import csv
import json
import os
import random
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from controller.knowledge import Knowledge  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ARCHS = ["lambda", "ecs"]
SCENARIOS = ["crash", "slow", "dependency", "control"]
FIELDS = ["run_id", "order", "arch", "scenario", "rep", "t_start", "t_inject",
          "rate", "t_deploy_done", "t_load_end", "t_detect", "t_rollback_done", "t_recovered", "rolled_back", "rules",
          "api_call_s", "stabilised_s", "status"]


def schedule(reps: int, seed: int) -> list[dict]:
    runs = [{"arch": a, "scenario": s, "rep": r}
            for a in ARCHS for s in SCENARIOS for r in range(1, reps + 1)]
    random.Random(seed).shuffle(runs)
    for i, run in enumerate(runs, 1):
        run["order"] = i
        run["run_id"] = f"{i:03d}-{run['arch']}-{run['scenario']}-{run['rep']:02d}"
    return runs


def sh(*args, **kw) -> subprocess.CompletedProcess:
    return subprocess.run([str(a) for a in args], check=True, cwd=ROOT, **kw)


def current_version(url: str) -> str | None:
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return json.loads(r.read()).get("version")
    except Exception:
        return None


def wait_for_version(url: str, version: str, timeout: float = 600) -> float:
    """t_inject := first time a response from the new version is observed."""
    end = time.time() + timeout
    while time.time() < end:
        if current_version(url) == version:
            return time.time()
        time.sleep(0.2)
    raise TimeoutError(f"{version} never became live at {url}")


def read_events(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def one_run(run: dict, cfg: dict, out: Path) -> dict:
    arch, scenario = run["arch"], run["scenario"]
    env_cfg = cfg["targets"][arch]
    rundir = out / "raw" / run["run_id"]
    rundir.mkdir(parents=True, exist_ok=True)
    kb, events = rundir / "knowledge.json", rundir / "events.jsonl"
    image_key = "healthy_b" if scenario == "control" else scenario
    fault_version = f"{image_key}-{run['run_id']}"
    # The service reports the APP_VERSION baked into the image, which equals the image tag.
    live_version = cfg["images"][image_key].rsplit(":", 1)[1]
    py = sys.executable
    # The account's Lambda concurrency limit (10) cannot absorb 20 req/s of ~1.2 s requests,
    # so the slow scenario runs at a lower rate on both models (thesis Section 3.4.2).
    rate = cfg.get("rate_by_scenario", {}).get(scenario, cfg["rate"])
    deploy_env = {**os.environ, "KB_BUCKET": cfg["kb_bucket"], **cfg["env"][arch]}

    # 1. Known-good baseline live and registered as the only healthy release.
    sh(py, "experiments/deploy.py", "--target", arch, "--image", cfg["images"]["baseline"],
       "--version", f"baseline-{run['run_id']}", "--healthy", env=deploy_env)
    sh("aws", "s3", "cp", f"s3://{cfg['kb_bucket']}/knowledge-{arch}.json", kb, "--quiet")
    row = {**run, "rate": rate, "t_start": time.time()}
    row["t_load_end"] = row["t_start"] + cfg["run_seconds"]

    # 2. Load generator and controller run in the background for the whole run.
    k6 = subprocess.Popen(["k6", "run", "--quiet", "-e", f"TARGET_URL={env_cfg['url']}/api/items",
                           "-e", f"RATE={rate}", "-e", f"DURATION={cfg['run_seconds']}s",
                           "--out", f"json={rundir / 'k6.json'}", "experiments/load.js"], cwd=ROOT)
    time.sleep(cfg["warmup_seconds"])

    # 3. Inject: deploy the faulty (or, for control runs, a second healthy) release.
    # /health reports the version even when the faulty business route answers 5xx.
    deploy = subprocess.Popen([py, "experiments/deploy.py", "--target", arch,
                               "--image", cfg["images"][image_key], "--version", fault_version],
                              cwd=ROOT, env=deploy_env)
    with ThreadPoolExecutor(max_workers=1) as pool:
        deploy_done = pool.submit(lambda: (deploy.wait(), time.time()))
        row["t_inject"] = wait_for_version(env_cfg["url"] + "/health", live_version)

        # The controller starts at the first faulty response, not when the rollout ends, so
        # detection time means the same on both models. deploy.py registered the release
        # before moving traffic; the grace period is anchored to the same moment.
        sh("aws", "s3", "cp", f"s3://{cfg['kb_bucket']}/knowledge-{arch}.json", kb, "--quiet")
        knowledge = Knowledge(kb)
        knowledge.current().deployed_at = row["t_inject"]
        knowledge.save()

        controller = subprocess.Popen(
            [py, "-m", "controller", "--target", arch, "--url", env_cfg["url"] + "/api/items",
             "--log-group", env_cfg["log_group"], "--kb", kb, "--events", events,
             "--duration", str(cfg["observe_seconds"])],
            cwd=ROOT, env={**os.environ, **cfg["env"][arch]})
        try:
            controller_rc = controller.wait(timeout=cfg["observe_seconds"] + 1200)
        except subprocess.TimeoutExpired:
            controller.kill()
            controller_rc = "timeout"
        k6.wait()
        deploy_rc, row["t_deploy_done"] = deploy_done.result()

    # 4. Extract timestamps from the controller's event log.
    ev = read_events(events)
    first = lambda name: next((e for e in ev if e["event"] == name), None)  # noqa: E731
    det, rb, rec = first("anomaly_detected"), first("rollback_executed"), first("recovered")
    row.update({
        "t_detect": det and det["ts"], "t_rollback_done": rb and rb["ts"],
        "t_recovered": rec and rec["ts"], "rolled_back": bool(rb),
        "rules": det and det["rules"], "api_call_s": rb and rb["api_call_s"],
        "stabilised_s": rb and rb["stabilised_s"],
        "status": ("controller_failed" if controller_rc != 0 else
                   "deploy_failed" if deploy_rc != 0 else
                   "ok" if (scenario == "control") != bool(rb) else "unexpected"),
    })
    (rundir / "run.json").write_text(json.dumps(row, indent=2))
    return row


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--config", default="experiments/config.json")
    p.add_argument("--out", default="data")
    p.add_argument("--only", help="run a single run_id (pilot)")
    a = p.parse_args()
    cfg = json.loads((ROOT / a.config).read_text())
    out = ROOT / a.out
    runs = schedule(cfg["repetitions"], cfg["seed"])
    if a.only:
        runs = [r for r in runs if r["run_id"] == a.only]

    results = out / "results.csv"
    done = set()
    if results.exists():
        with results.open() as fh:
            done = {r["run_id"] for r in csv.DictReader(fh)}
    new_file = not results.exists()
    with results.open("a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
        if new_file:
            w.writeheader()
        for run in runs:
            if run["run_id"] in done:
                continue  # resumable after interruption
            print(f"[{run['order']:>3}/{len(runs)}] {run['run_id']}", flush=True)
            w.writerow(one_run(run, cfg, out))
            fh.flush()
            time.sleep(cfg["cooldown_seconds"])


if __name__ == "__main__":
    main()
