"""Deploy one image to one target and register it with the controller's Knowledge.

Lambda: update the function image, publish an immutable version, point alias `live` at it.
ECS:    register a task-definition revision with the new image, update the service,
        wait until the rollout is complete.
The release is registered before traffic moves to it, so a controller that starts when the
new version first answers always finds it in the Knowledge, on both targets. The Knowledge
file lives in S3 so that the CI runner (which deploys) and the controller host (which
monitors and rolls back) share the same release history.
"""
import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from controller.knowledge import Knowledge  # noqa: E402

REGION = os.getenv("AWS_REGION", "eu-north-1")
FUNCTION = os.getenv("FUNCTION_NAME", "catalogue-service")
CLUSTER = os.getenv("ECS_CLUSTER", "thesis-cluster")
SERVICE = os.getenv("ECS_SERVICE", "catalogue-service")


def deploy_lambda(image: str, register) -> str:
    lam = boto3.client("lambda", region_name=REGION)
    lam.update_function_code(FunctionName=FUNCTION, ImageUri=image)
    lam.get_waiter("function_updated_v2").wait(FunctionName=FUNCTION)
    version = lam.publish_version(FunctionName=FUNCTION)["Version"]
    register(version)
    lam.update_alias(FunctionName=FUNCTION, Name="live", FunctionVersion=version)
    return version


def deploy_ecs(image: str, register) -> str:
    ecs = boto3.client("ecs", region_name=REGION)
    svc = ecs.describe_services(cluster=CLUSTER, services=[SERVICE])["services"][0]
    td = ecs.describe_task_definition(taskDefinition=svc["taskDefinition"])["taskDefinition"]
    td["containerDefinitions"][0]["image"] = image
    keep = ("family", "containerDefinitions", "executionRoleArn", "taskRoleArn",
            "networkMode", "requiresCompatibilities", "cpu", "memory", "runtimePlatform")
    new_arn = ecs.register_task_definition(**{k: td[k] for k in keep if k in td}) \
        ["taskDefinition"]["taskDefinitionArn"]
    register(new_arn)
    ecs.update_service(cluster=CLUSTER, service=SERVICE, taskDefinition=new_arn)
    ecs.get_waiter("services_stable").wait(cluster=CLUSTER, services=[SERVICE])
    return new_arn


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--target", choices=["lambda", "ecs"], required=True)
    p.add_argument("--image", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--healthy", action="store_true",
                   help="mark as known-good baseline (used once when preparing a run)")
    a = p.parse_args()

    bucket = os.environ["KB_BUCKET"]
    key = f"knowledge-{a.target}.json"
    s3 = boto3.client("s3", region_name=REGION)

    def register(artefact: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / key
            try:
                s3.download_file(bucket, key, str(path))
            except s3.exceptions.ClientError:
                pass  # first deployment: start with an empty knowledge base
            kb = Knowledge(path)
            rel = kb.record_deploy(a.version, artefact)
            if a.healthy:
                kb.mark(rel, "healthy")
            s3.upload_file(str(path), bucket, key)

    started = time.time()
    deploy = deploy_lambda if a.target == "lambda" else deploy_ecs
    artefact = deploy(a.image, register)
    print(f"deployed {a.version} -> {artefact} in {time.time() - started:.1f}s")


if __name__ == "__main__":
    main()
