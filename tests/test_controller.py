"""Unit tests for the MAPE-K controller, run in CI before any image is built.

The monitor and executor are replaced by fakes driven by a scripted list of
observations and a simulated clock, so the tests exercise the real Analyze,
Plan and Knowledge code without touching AWS.
"""
import json

import pytest

from controller.analyze import RuleAnalyzer
from controller.knowledge import DEFAULT_THRESHOLDS, Knowledge
from controller.loop import MapeKLoop
from controller.model import Action, Observation
from controller.plan import make_plan


class FakeClock:
    def __init__(self, start=1000.0):
        self.now = start

    def __call__(self):
        return self.now


class ScriptedMonitor:
    """Returns pre-defined observations; every window advances the clock by 10 s."""

    def __init__(self, clock, script):
        self.clock, self.script = clock, list(script)

    def observe(self):
        self.clock.now += 10
        kind = self.script.pop(0) if self.script else "ok"
        return obs(kind, ts=self.clock.now)


class FakeExecutor:
    def __init__(self):
        self.calls = []

    def rollback(self, artefact):
        self.calls.append(artefact)
        return {"api_call_s": 0.1, "stabilised_s": 0.1}


def obs(kind="ok", ts=0.0, requests=50):
    return {
        "ok": Observation(ts, requests, 0, 120.0, 0),
        "crash": Observation(ts, requests, 40, 90.0, 40, ("unhandled_exception",)),
        "slow": Observation(ts, requests, 0, 1800.0, 0),
        "dependency": Observation(ts, requests, 3, 150.0, 45, ("dependency_error",)),
        "spike": Observation(ts, requests, 5, 2500.0, 0),
    }[kind]


@pytest.fixture
def kb(tmp_path):
    k = Knowledge(tmp_path / "kb.json", thresholds={"grace_period_s": 0})
    good = k.record_deploy("v1", "fn:1", ts=0)
    k.mark(good, "healthy")
    k.record_deploy("v2", "fn:2", ts=900)
    return k


# --- Analyze -------------------------------------------------------------

@pytest.mark.parametrize("kind,rule", [
    ("crash", "error_rate"), ("slow", "p95_latency_ms"), ("dependency", "error_log_lines")])
def test_each_fault_triggers_its_rule_after_debounce(kind, rule):
    a = RuleAnalyzer(DEFAULT_THRESHOLDS)
    assert a.analyze(obs(kind)) == []                     # first window: not yet confirmed
    assert rule in {s.rule for s in a.analyze(obs(kind))}  # second window: confirmed


def test_single_spike_is_suppressed():
    a = RuleAnalyzer(DEFAULT_THRESHOLDS)
    assert a.analyze(obs("spike")) == []
    assert a.analyze(obs("ok")) == []
    assert a.analyze(obs("spike")) == []


def test_low_traffic_window_is_not_judged():
    a = RuleAnalyzer({**DEFAULT_THRESHOLDS, "consecutive_windows": 1})
    assert a.analyze(obs("crash", requests=5)) == []


def test_grace_period_suppresses_detection():
    a = RuleAnalyzer({**DEFAULT_THRESHOLDS, "consecutive_windows": 1})
    assert a.analyze(obs("crash"), in_grace_period=True) == []


# --- Plan ----------------------------------------------------------------

def test_plan_rolls_back_candidate_to_last_healthy(kb):
    symptoms = RuleAnalyzer({**kb.thresholds, "consecutive_windows": 1}).analyze(obs("crash"))
    plan = make_plan(symptoms, kb)
    assert plan.action is Action.ROLLBACK and plan.target_version == "v1"


def test_plan_escalates_when_no_healthy_release(tmp_path):
    k = Knowledge(tmp_path / "kb.json")
    k.record_deploy("v1", "fn:1")
    symptoms = RuleAnalyzer({**k.thresholds, "consecutive_windows": 1}).analyze(obs("crash"))
    assert make_plan(symptoms, k).action is Action.ESCALATE


def test_plan_escalates_on_already_healthy_release(kb):
    kb.mark(kb.current(), "healthy")
    symptoms = RuleAnalyzer({**kb.thresholds, "consecutive_windows": 1}).analyze(obs("slow"))
    assert make_plan(symptoms, kb).action is Action.ESCALATE


# --- Full loop -----------------------------------------------------------

@pytest.mark.parametrize("fault", ["crash", "slow", "dependency"])
def test_loop_detects_rolls_back_and_recovers(kb, tmp_path, fault):
    clock = FakeClock()
    ex = FakeExecutor()
    mon = ScriptedMonitor(clock, [fault, fault, "ok", "ok"])
    loop = MapeKLoop(kb, mon, ex, tmp_path / "ev.jsonl", clock=clock)

    assert loop.step() == "none"        # first faulty window, debounce
    assert loop.step() == "rollback"    # second faulty window -> rollback

    assert ex.calls == ["fn:1"]
    assert [r.status for r in kb.releases] == ["healthy", "rolled_back", "healthy"]
    incident = kb.incidents[-1]
    assert incident["rolled_back_to"] == "v1"
    assert incident["recovered_at"] - incident["detected_at"] == pytest.approx(20)
    events = [json.loads(l)["event"] for l in (tmp_path / "ev.jsonl").read_text().splitlines()]
    assert [e for e in events if e != "recovery_window"][-3:] == [
        "anomaly_detected", "rollback_executed", "recovered"]
    assert events.count("recovery_window") == 2


def test_healthy_candidate_is_promoted_and_never_rolled_back(kb, tmp_path):
    clock = FakeClock()
    ex = FakeExecutor()
    loop = MapeKLoop(kb, ScriptedMonitor(clock, ["ok"] * 40), ex, tmp_path / "ev.jsonl",
                     clock=clock, promote_after_s=300)
    for _ in range(40):
        loop.step()
    assert ex.calls == []
    assert kb.current().status == "healthy"


def test_knowledge_persists_between_processes(kb):
    again = Knowledge(kb.path)
    assert [r.version for r in again.releases] == ["v1", "v2"]
    assert again.last_healthy().version == "v1"


def test_cloudwatch_failure_does_not_stop_the_monitor(monkeypatch):
    botocore = pytest.importorskip("botocore.exceptions")
    pytest.importorskip("boto3")
    from controller import monitor as m

    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-north-1")
    mon = m.ProbeAndLogMonitor("http://unused", "/group", window_s=0.01, probes_per_window=2)

    def fail(**_):
        raise botocore.EndpointConnectionError(endpoint_url="https://logs")
    mon.logs.filter_log_events = fail
    monkeypatch.setattr(m, "probe_once", lambda url: m.ProbeResult(True, 200, 10.0, "v1"))

    observation = mon.observe()
    assert observation.error_log_lines == 0
    assert observation.log_signatures == ("logs_unavailable",)
