"""Behavioural tests for the service; also verify each fault mode behaves as specified."""
import importlib
import json
import logging
import os

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402


def client(mode: str) -> TestClient:
    os.environ["FAULT_MODE"] = mode
    os.environ["SLOW_DELAY_S"] = "0.2"
    import app.main as m
    importlib.reload(m)
    return TestClient(m.app)


def test_healthy_release_serves_items():
    r = client("none").get("/api/items?limit=5")
    assert r.status_code == 200 and len(r.json()["items"]) == 5


def test_crash_release_returns_500():
    assert client("crash").get("/api/items").status_code == 500


def test_dependency_fault_returns_502():
    assert client("dependency").get("/api/items").status_code == 502


def test_slow_release_is_slow_but_correct():
    r = client("slow").get("/api/items")
    assert r.status_code == 200 and r.elapsed.total_seconds() >= 0.2


def test_health_endpoint_stays_up_in_every_mode():
    # /health deliberately ignores faults: a liveness check alone would not catch them,
    # which is why the controller probes the business route instead.
    for mode in ("none", "crash", "slow", "dependency"):
        assert client(mode).get("/health").status_code == 200


def test_error_events_are_plain_json_when_the_root_logger_is_restricted(capsys):
    # Lambda configures the root logger at WARNING before importing the handler.
    root = logging.getLogger()
    level = root.level
    root.setLevel(logging.WARNING)
    logging.getLogger("sut").handlers.clear()  # rebinds to the stream captured for this test
    try:
        client("crash").get("/api/items")
    finally:
        root.setLevel(level)
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert any(r["level"] == "ERROR" and r["event"] == "unhandled_exception" for r in records)
