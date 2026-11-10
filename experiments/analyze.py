"""Turn the raw experiment data into the tables and figures of thesis Chapter 5.

Inputs  (produced by run_matrix.py / run_latency.py / pipeline_overhead.py):
  data/results.csv, data/raw/<run_id>/k6.json,
  data/latency/<arch>-<rate>/{k6.json,meta.json}, data/pipeline_runs.csv
Outputs: data/out/*.csv (tables) and data/out/*.png (figures)

Summary statistics are medians with interquartile ranges, because latency and
recovery times in public clouds are long-tailed; the two deployment models
are compared with a two-sided Mann-Whitney U test and Cliff's delta.
"""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from scipy.stats import mannwhitneyu  # noqa: E402

import cost_model  # noqa: E402

ARCH_LABEL = {"lambda": "Serverless (Lambda)", "ecs": "Container (Fargate)"}
COLORS = {"lambda": "#2a78d6", "ecs": "#eb6834"}


def iqr_fmt(s: pd.Series, digits: int = 1) -> str:
    s = s.dropna()
    if s.empty:
        return "n/a"
    q1, med, q3 = s.quantile([0.25, 0.5, 0.75])
    return f"{med:.{digits}f} [{q1:.{digits}f}-{q3:.{digits}f}]"


def cliffs_delta(a, b) -> float:
    a, b = np.asarray(a), np.asarray(b)
    if len(a) == 0 or len(b) == 0:
        return float("nan")
    gt = sum((x > b).sum() for x in a)
    lt = sum((x < b).sum() for x in a)
    return (gt - lt) / (len(a) * len(b))


def k6_points(path: Path, metric: str) -> pd.DataFrame:
    rows = []
    with path.open() as fh:
        for line in fh:
            rec = json.loads(line)
            if rec.get("type") == "Point" and rec.get("metric") == metric:
                d = rec["data"]
                rows.append({"time": pd.Timestamp(d["time"]).timestamp(), "value": d["value"],
                             "status": int(d["tags"].get("status", 0) or 0)})
    return pd.DataFrame(rows, columns=["time", "value", "status"])


def failed_requests(rundir: Path, t0: float, t1: float) -> int:
    f = rundir / "k6.json"
    if not f.exists() or pd.isna(t0):
        return -1
    pts = k6_points(f, "http_reqs")
    window = pts[(pts.time >= t0) & (pts.time <= (t1 if not pd.isna(t1) else pts.time.max()))]
    return int(((window.status < 200) | (window.status >= 300)).sum())


def recovery(data: Path, out: Path) -> pd.DataFrame:
    df = pd.read_csv(data / "results.csv")
    df["detection_s"] = df.t_detect - df.t_inject
    df["remediation_s"] = df.t_recovered - df.t_detect
    df["mttr_s"] = df.t_recovered - df.t_inject
    df["failed_requests"] = [failed_requests(data / "raw" / r.run_id, r.t_inject, r.t_recovered)
                             for r in df.itertuples()]
    faults = df[df.scenario != "control"]

    rows = []
    for scen, g in faults.groupby("scenario"):
        lam, ecs = g[g.arch == "lambda"], g[g.arch == "ecs"]
        p = (mannwhitneyu(lam.mttr_s.dropna(), ecs.mttr_s.dropna()).pvalue
             if lam.mttr_s.notna().sum() and ecs.mttr_s.notna().sum() else float("nan"))
        for arch, a in (("lambda", lam), ("ecs", ecs)):
            rows.append({"scenario": scen, "arch": arch, "n": len(a),
                         "recovered": int(a.t_recovered.notna().sum()),
                         "detection_s": iqr_fmt(a.detection_s),
                         "remediation_s": iqr_fmt(a.remediation_s),
                         "mttr_s": iqr_fmt(a.mttr_s),
                         "failed_requests": iqr_fmt(a.failed_requests.astype(float), 0),
                         "p_mannwhitney": round(p, 4),
                         "cliffs_delta": round(cliffs_delta(lam.mttr_s.dropna(),
                                                            ecs.mttr_s.dropna()), 2)})
    table = pd.DataFrame(rows)
    table.to_csv(out / "table_recovery.csv", index=False)

    ctrl = df[df.scenario == "control"].groupby("arch").agg(
        runs=("run_id", "count"), false_rollbacks=("rolled_back", "sum"))
    ctrl["false_rollback_rate"] = ctrl.false_rollbacks / ctrl.runs
    ctrl.to_csv(out / "table_false_rollbacks.csv")

    # Figure: stacked detection + remediation medians per scenario and model
    fig, ax = plt.subplots(figsize=(7, 3.6))
    scen = sorted(faults.scenario.unique())
    x = np.arange(len(scen))
    for i, arch in enumerate(("lambda", "ecs")):
        med = faults[faults.arch == arch].groupby("scenario")[["detection_s", "remediation_s"]] \
            .median().reindex(scen)
        xs = x + (i - 0.5) * 0.38
        ax.bar(xs, med.detection_s, 0.36, color=COLORS[arch], alpha=0.55,
               label=f"{ARCH_LABEL[arch]} - detection")
        ax.bar(xs, med.remediation_s, 0.36, bottom=med.detection_s, color=COLORS[arch],
               label=f"{ARCH_LABEL[arch]} - rollback to healthy")
    ax.set_xticks(x, scen)
    ax.set_ylabel("Median time (s)")
    ax.legend(fontsize=7, frameon=False)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(out / "fig_mttr_breakdown.png", dpi=200)
    plt.close(fig)
    return table


def latency(data: Path, out: Path) -> pd.DataFrame:
    rows = []
    fig, ax = plt.subplots(figsize=(7, 3.6))
    for d in sorted((data / "latency").glob("*-*")):
        meta = json.loads((d / "meta.json").read_text())
        pts = k6_points(d / "k6.json", "http_req_duration")
        v = pts.value
        row = {"arch": meta["arch"], "rate_rps": meta["rate"], "requests": len(v),
               "p50_ms": v.quantile(.5), "p95_ms": v.quantile(.95), "p99_ms": v.quantile(.99)}
        if meta["arch"] == "lambda" and meta.get("invocations"):
            # CloudWatch Logs Insights omits a count of zero, so a missing field means no cold starts.
            row["cold_start_share"] = meta.get("cold_starts", 0) / meta["invocations"]
            row["billed_ms"] = meta["billed_ms_avg"]
            row["cost_per_million_usd"] = cost_model.lambda_cost_per_million(meta["billed_ms_avg"])
        elif meta["arch"] == "ecs":
            row["cost_per_million_usd"] = cost_model.fargate_cost_per_million(meta["rate"])
        rows.append(row)
        if meta["rate"] == 20:
            s = np.sort(v)
            ax.plot(s, np.linspace(0, 1, len(s)), color=COLORS[meta["arch"]],
                    label=ARCH_LABEL[meta["arch"]])
    ax.set_xscale("log")
    ax.set_xlabel("Response time (ms, log scale), 20 req/s")
    ax.set_ylabel("Cumulative share of requests")
    ax.legend(frameon=False)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(out / "fig_latency_cdf.png", dpi=200)
    plt.close(fig)
    table = pd.DataFrame(rows).round(3)
    table.to_csv(out / "table_latency_cost.csv", index=False)

    lam = table[table.arch == "lambda"]
    billed = float(lam.billed_ms.median()) if "billed_ms" in lam and lam.billed_ms.notna().any() \
        else 50.0
    rps = np.logspace(-1, 2.5, 200)
    fig, ax = plt.subplots(figsize=(7, 3.6))
    ax.plot(rps, [cost_model.lambda_cost_per_million(billed)] * len(rps), color=COLORS["lambda"],
            label=ARCH_LABEL["lambda"])
    ax.plot(rps, [cost_model.fargate_cost_per_million(r) for r in rps], color=COLORS["ecs"],
            label=ARCH_LABEL["ecs"])
    be = cost_model.break_even_rps(billed)
    ax.axvline(be, color="grey", lw=0.8, ls="--")
    ax.annotate(f"break-even ~ {be:.1f} req/s", (be, ax.get_ylim()[1] * 0.5), fontsize=8,
                xytext=(5, 0), textcoords="offset points")
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlabel("Sustained load (req/s)")
    ax.set_ylabel("USD per million requests")
    ax.legend(frameon=False)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(out / "fig_cost_vs_load.png", dpi=200)
    plt.close(fig)
    return table


def gate_overhead(data: Path, out: Path) -> pd.DataFrame | None:
    f = data / "pipeline_runs.csv"   # columns: run_id, gates (bool), duration_s
    if not f.exists():
        return None
    df = pd.read_csv(f)
    t = df.groupby("gates").duration_s.agg(["count", "median",
                                            lambda s: s.quantile(.75) - s.quantile(.25)])
    t.columns = ["runs", "median_s", "iqr_s"]
    t.to_csv(out / "table_gate_overhead.csv")
    return t


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--data", default="data")
    a = p.parse_args()
    data = Path(a.data)
    out = data / "out"
    out.mkdir(parents=True, exist_ok=True)
    if (data / "results.csv").exists():
        print(recovery(data, out).to_string(index=False))
    if (data / "latency").exists():
        print(latency(data, out).to_string(index=False))
    t = gate_overhead(data, out)
    if t is not None:
        print(t)


if __name__ == "__main__":
    main()
