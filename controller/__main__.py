"""CLI: python -m controller --target lambda|ecs ...  (used by the pipeline and experiments)."""
import argparse
import os

from .knowledge import Knowledge
from .loop import MapeKLoop


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--target", choices=["lambda", "ecs"], required=True)
    p.add_argument("--url", help="public endpoint, e.g. https://.../api/items")
    p.add_argument("--log-group")
    p.add_argument("--kb", default="data/knowledge.json")
    p.add_argument("--events", default="data/events.jsonl")
    p.add_argument("--duration", type=float, default=600)
    p.add_argument("--register", nargs=2, metavar=("VERSION", "ARTEFACT"),
                   help="record a fresh deployment as candidate and exit")
    p.add_argument("--healthy", action="store_true", help="with --register: mark as healthy")
    a = p.parse_args()
    region = os.getenv("AWS_REGION", "eu-north-1")

    kb = Knowledge(a.kb)
    if a.register:
        rel = kb.record_deploy(*a.register)
        if a.healthy:
            kb.mark(rel, "healthy")
        return

    from .execute import EcsExecutor, LambdaExecutor
    from .monitor import ProbeAndLogMonitor
    if a.target == "lambda":
        executor = LambdaExecutor(os.environ["FUNCTION_NAME"], region=region)
    else:
        executor = EcsExecutor(os.environ["ECS_CLUSTER"], os.environ["ECS_SERVICE"], region=region)
    monitor = ProbeAndLogMonitor(a.url, a.log_group, region=region)
    MapeKLoop(kb, monitor, executor, a.events).run(a.duration)


if __name__ == "__main__":
    main()
