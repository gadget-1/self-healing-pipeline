"""Smoke test for the analysis pipeline on a tiny SYNTHETIC dataset.

The numbers generated here are random placeholders that only check that
analyze.py runs end-to-end and produces its tables and figures. They are
never written to data/ and must not be reported as results.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("scipy")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
import analyze  # noqa: E402


def write_k6(path: Path, t0: float, n: int, rng, fail_from=None, fail_to=None):
    with path.open("w") as fh:
        for i in range(n):
            t = t0 + i * 0.05
            status = 500 if fail_from is not None and fail_from <= t <= fail_to else 200
            iso = np.datetime_as_string(np.datetime64(int(t * 1e6), "us")) + "Z"
            for metric, value in (("http_reqs", 1), ("http_req_duration", rng.gamma(2, 40))):
                fh.write(json.dumps({"type": "Point", "metric": metric,
                                     "data": {"time": iso, "value": value,
                                              "tags": {"status": str(status)}}}) + "\n")


def test_analysis_runs_end_to_end(tmp_path):
    rng = np.random.default_rng(0)
    rows = ["run_id,order,arch,scenario,rep,t_start,t_inject,t_detect,t_rollback_done,"
            "t_recovered,rolled_back,rules,api_call_s,stabilised_s,status"]
    for i, (arch, scen) in enumerate([(a, s) for a in ("lambda", "ecs")
                                      for s in ("crash", "slow", "control")] * 3):
        rid = f"{i:03d}-{arch}-{scen}"
        t0 = 1_700_000_000 + i * 1000
        rd = tmp_path / "raw" / rid
        rd.mkdir(parents=True)
        if scen == "control":
            rows.append(f"{rid},{i},{arch},{scen},1,{t0},{t0 + 60},,,,False,,,,ok")
            write_k6(rd / "k6.json", t0, 50, rng)
        else:
            det, rec = t0 + 60 + rng.uniform(15, 30), t0 + 60 + rng.uniform(40, 90)
            rows.append(f"{rid},{i},{arch},{scen},1,{t0},{t0 + 60},{det},{det + 1},{rec},"
                        f"True,error_rate,0.1,1,ok")
            write_k6(rd / "k6.json", t0 + 55, 50, rng, t0 + 60, det)
    (tmp_path / "results.csv").write_text("\n".join(rows) + "\n")

    for arch in ("lambda", "ecs"):
        d = tmp_path / "latency" / f"{arch}-20"
        d.mkdir(parents=True)
        write_k6(d / "k6.json", 1_700_000_000, 200, rng)
        meta = {"arch": arch, "rate": 20}
        if arch == "lambda":
            meta |= {"invocations": 200, "cold_starts": 3, "billed_ms_avg": 45}
        (d / "meta.json").write_text(json.dumps(meta))

    out = tmp_path / "out"
    out.mkdir()
    rec = analyze.recovery(tmp_path, out)
    lat = analyze.latency(tmp_path, out)
    assert set(rec.scenario) == {"crash", "slow"}
    assert set(lat.arch) == {"lambda", "ecs"}
    for f in ("table_recovery.csv", "table_false_rollbacks.csv", "table_latency_cost.csv",
              "fig_mttr_breakdown.png", "fig_latency_cdf.png", "fig_cost_vs_load.png"):
        assert (out / f).exists(), f
