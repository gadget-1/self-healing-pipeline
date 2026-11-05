"""Monitor (M): collect one Observation per window.

Two sources are combined:
  * active synthetic probes against the public endpoint (error rate, p95
    latency, and the version currently serving traffic), and
  * CloudWatch Logs, counting structured ERROR lines emitted by the service.
Probes are used instead of CloudWatch metrics because API Gateway and ALB
metrics are published at one-minute resolution, which would make the detection
time measure the provider's metric pipeline rather than the controller.
Both deployment models ship logs to CloudWatch Logs, so the log path is
symmetric across the two experimental conditions.
"""
import json
import statistics
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from .model import Observation


@dataclass
class ProbeResult:
    ok: bool
    status: int
    latency_ms: float
    version: str | None


def probe_once(url: str, timeout: float = 5.0) -> ProbeResult:
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = json.loads(resp.read() or b"{}")
            return ProbeResult(True, resp.status, (time.perf_counter() - start) * 1000,
                               body.get("version"))
    except urllib.error.HTTPError as exc:
        return ProbeResult(False, exc.code, (time.perf_counter() - start) * 1000, None)
    except (urllib.error.URLError, TimeoutError, OSError):
        return ProbeResult(False, 599, (time.perf_counter() - start) * 1000, None)


def p95(values: list[float]) -> float:
    if not values:
        return 0.0
    if len(values) < 2:
        return values[0]
    return statistics.quantiles(values, n=20, method="inclusive")[18]


class ProbeAndLogMonitor:
    def __init__(self, url: str, log_group: str, window_s: float = 10.0,
                 probes_per_window: int = 50, region: str = "eu-north-1"):
        self.url = url
        self.log_group = log_group
        self.window_s = window_s
        self.n = probes_per_window
        self.last_versions: list[str] = []
        import boto3  # imported lazily so the unit tests do not need AWS libraries
        from botocore.config import Config
        from botocore.exceptions import BotoCoreError, ClientError
        self.log_errors = (BotoCoreError, ClientError)
        self.logs = boto3.client("logs", region_name=region,
                                 config=Config(retries={"max_attempts": 5, "mode": "standard"}))

    def _count_error_logs(self, start: float, end: float) -> tuple[int, tuple]:
        count, signatures, token = 0, set(), None
        while True:
            kwargs = dict(logGroupName=self.log_group,
                          startTime=int(start * 1000), endTime=int(end * 1000),
                          filterPattern='{ $.level = "ERROR" }')
            if token:
                kwargs["nextToken"] = token
            page = self.logs.filter_log_events(**kwargs)
            for ev in page.get("events", []):
                count += 1
                try:
                    signatures.add(json.loads(ev["message"]).get("event", "unknown"))
                except (ValueError, AttributeError):
                    signatures.add("unparsed")
            token = page.get("nextToken")
            if not token:
                return count, tuple(sorted(signatures))

    def observe(self) -> Observation:
        start = time.time()
        interval = self.window_s / self.n
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = []
            for _ in range(self.n):
                futures.append(pool.submit(probe_once, self.url))
                time.sleep(interval)
            results = [f.result() for f in futures]
        end = time.time()
        self.last_versions = [r.version for r in results if r.version]
        errors = sum(1 for r in results if r.status >= 500)
        try:
            lines, sigs = self._count_error_logs(start, end)
        except self.log_errors:
            # A transient CloudWatch or network failure must not end the run; the window is
            # still judged on its probes and is marked so that it can be excluded in analysis.
            lines, sigs = 0, ("logs_unavailable",)
        return Observation(ts=end, requests=len(results), errors_5xx=errors,
                           p95_latency_ms=p95([r.latency_ms for r in results]),
                           error_log_lines=lines, log_signatures=sigs)
