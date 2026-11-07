"""System under test: a small stateless HTTP service.

The same code runs in a container (uvicorn) and on AWS Lambda (Mangum adapter),
so that the only difference between the two experimental conditions is the
deployment model. Faults are injected through the FAULT_MODE environment
variable, which is baked into a release by the fault-injection script.
"""
import json
import logging
import os
import random
import sys
import time
import urllib.error
import urllib.request

from fastapi import FastAPI, HTTPException
from mangum import Mangum

APP_VERSION = os.getenv("APP_VERSION", "dev")
FAULT_MODE = os.getenv("FAULT_MODE", "none")  # none | crash | slow | dependency
DEPENDENCY_URL = os.getenv("DEPENDENCY_URL", "")
SLOW_DELAY_S = float(os.getenv("SLOW_DELAY_S", "1.0"))

# Own stdout handler: Lambda pre-configures the root logger at WARNING with a prefixed format,
# which would drop these lines or break the JSON filter the controller uses on CloudWatch Logs.
logger = logging.getLogger("sut")
logger.setLevel(logging.INFO)
logger.propagate = False
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)

app = FastAPI(title="catalogue-service", version=APP_VERSION)

CATALOGUE = [{"id": i, "name": f"item-{i}", "price": round(1.5 * i, 2)} for i in range(1, 51)]


def log_event(level: str, event: str, **fields) -> None:
    """Emit one JSON log line; CloudWatch Logs Insights and the controller parse these."""
    record = {"ts": time.time(), "level": level, "event": event, "version": APP_VERSION, **fields}
    logger.info(json.dumps(record))


def call_dependency() -> dict:
    if FAULT_MODE == "dependency":
        # Simulates a downstream service that refuses connections.
        log_event("ERROR", "dependency_error", reason="ConnectionRefused", target="pricing")
        raise HTTPException(status_code=502, detail="pricing dependency unavailable")
    if not DEPENDENCY_URL:
        return {"discount": 0.0}
    try:
        with urllib.request.urlopen(DEPENDENCY_URL, timeout=2) as resp:
            return json.loads(resp.read())
    except (urllib.error.URLError, TimeoutError) as exc:
        log_event("ERROR", "dependency_error", reason=type(exc).__name__, target="pricing")
        raise HTTPException(status_code=502, detail="pricing dependency unavailable")


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "version": APP_VERSION}


@app.get("/api/items")
def list_items(limit: int = 20) -> dict:
    started = time.perf_counter()
    if FAULT_MODE == "crash":
        log_event("ERROR", "unhandled_exception", route="/api/items", error="KeyError: 'price_eur'")
        raise HTTPException(status_code=500, detail="internal error")
    if FAULT_MODE == "slow":
        # Performance regression: an accidental O(n^2) path plus blocking wait.
        time.sleep(SLOW_DELAY_S + random.uniform(0, 0.3))
    pricing = call_dependency()
    items = CATALOGUE[: max(1, min(limit, len(CATALOGUE)))]
    body = {
        "version": APP_VERSION,
        "discount": pricing.get("discount", 0.0),
        "items": items,
    }
    log_event("INFO", "request_ok", route="/api/items",
              duration_ms=round((time.perf_counter() - started) * 1000, 2))
    return body


# Entry point for AWS Lambda (container image or zip), via API Gateway HTTP API.
handler = Mangum(app, lifespan="off")
