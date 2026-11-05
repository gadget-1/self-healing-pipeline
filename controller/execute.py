"""Execute (E): perform the rollback on the concrete deployment target.

Lambda:   the public API points at the alias `live`; rollback re-points the
          alias to the previous published version (a control-plane update).
ECS:      rollback registers the previous task definition on the service and
          waits for the new tasks to pass the ALB health check.
"""
import time


def _retrying():
    from botocore.config import Config
    return Config(retries={"max_attempts": 5, "mode": "standard"})


class LambdaExecutor:
    def __init__(self, function_name: str, alias: str = "live", region: str = "eu-north-1"):
        import boto3
        self.fn, self.alias = function_name, alias
        self.client = boto3.client("lambda", region_name=region, config=_retrying())

    def rollback(self, artefact: str) -> dict:
        t0 = time.time()
        self.client.update_alias(FunctionName=self.fn, Name=self.alias, FunctionVersion=artefact)
        elapsed = time.time() - t0
        return {"api_call_s": elapsed, "stabilised_s": elapsed}


class EcsExecutor:
    def __init__(self, cluster: str, service: str, region: str = "eu-north-1",
                 poll_s: float = 2.0, timeout_s: float = 600):
        import boto3
        self.cluster, self.service = cluster, service
        self.poll_s, self.timeout_s = poll_s, timeout_s
        self.client = boto3.client("ecs", region_name=region, config=_retrying())

    def rollback(self, artefact: str) -> dict:
        t0 = time.time()
        self.client.update_service(cluster=self.cluster, service=self.service,
                                   taskDefinition=artefact, forceNewDeployment=True)
        api_s = time.time() - t0
        while time.time() - t0 < self.timeout_s:
            svc = self.client.describe_services(cluster=self.cluster,
                                                services=[self.service])["services"][0]
            primary = [d for d in svc["deployments"] if d["status"] == "PRIMARY"][0]
            if (primary["taskDefinition"] == artefact
                    and primary.get("rolloutState") == "COMPLETED"):
                break
            time.sleep(self.poll_s)
        return {"api_call_s": api_s, "stabilised_s": time.time() - t0}
