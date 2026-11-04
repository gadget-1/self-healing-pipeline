"""Analytical cost model (thesis Section 3.5.3).

Cost is derived from measured resource usage x public list prices instead of
from the monthly bill, which is delayed, aggregated and distorted by the free
tier. Lambda is billed per request and per GB-second; Fargate is billed per
provisioned task-hour regardless of traffic, plus the load balancer.
"""
import json
from pathlib import Path

PRICING = json.loads((Path(__file__).with_name("pricing.json")).read_text())


def lambda_cost_per_million(billed_ms: float, p: dict = PRICING) -> float:
    compute = 1e6 * (billed_ms / 1000) * p["lambda_memory_gb"] * p["lambda_gb_second"]
    return compute + p["lambda_per_million_requests"] + p["apigw_http_per_million_requests"]


def fargate_cost_per_hour(lcu: float = 1.0, p: dict = PRICING) -> float:
    tasks = p["ecs_tasks"] * (p["ecs_vcpu_per_task"] * p["fargate_vcpu_hour"]
                              + p["ecs_gb_per_task"] * p["fargate_gb_hour"])
    return tasks + p["alb_hour"] + lcu * p["alb_lcu_hour"]


def fargate_cost_per_million(rps: float, lcu: float = 1.0, p: dict = PRICING) -> float:
    return fargate_cost_per_hour(lcu, p) / (rps * 3600) * 1e6


def break_even_rps(billed_ms: float, lcu: float = 1.0, p: dict = PRICING) -> float:
    """Sustained request rate above which the always-on container setup is cheaper."""
    return fargate_cost_per_hour(lcu, p) / (lambda_cost_per_million(billed_ms, p) / 1e6) / 3600


if __name__ == "__main__":
    for ms in (10, 50, 100):
        print(f"billed {ms:>3} ms: Lambda ${lambda_cost_per_million(ms):.2f}/M req, "
              f"break-even {break_even_rps(ms):.1f} req/s")
    for rps in (1, 20, 100):
        print(f"Fargate at {rps:>3} req/s: ${fargate_cost_per_million(rps):.2f}/M req")
