# Self-healing DevSecOps pipeline — serverless vs. container

Artefact of the BSc thesis *Automated Self-Healing in DevSecOps Pipelines: A Comparative
Evaluation of Serverless and Container-Based Deployments* (Yao Junxian, LUT University, 2026).

```
push ──► test ──► SAST gate (Semgrep) ──► build ──► image gate (Trivy) ──► push to ECR
                                                                   │
                           ┌───────────────────────────────────────┴──────────────┐
                           ▼                                                      ▼
        API Gateway ─► Lambda alias `live`                     ALB ─► ECS Fargate service (2 tasks)
                           ▲                                                      ▲
                           └────────────── MAPE-K controller ─────────────────────┘
           Monitor: synthetic probes + CloudWatch Logs │ Analyze: 3 debounced rules
           Plan: rollback / escalate                   │ Execute: alias switch / task-def rollback
           Knowledge: release history + incident log (JSON, shared via S3)
```

| Path | Content |
|---|---|
| `app/` | System under test (FastAPI; runs on uvicorn in ECS and via Mangum on Lambda). `FAULT_MODE` = `none` / `crash` / `slow` / `dependency` |
| `controller/` | MAPE-K self-healing controller (`python -m controller`) |
| `.github/workflows/pipeline.yml` | DevSecOps pipeline with two blocking security gates |
| `infra/terraform/` | Both environments (Lambda + API Gateway, ECS Fargate + ALB) in `eu-north-1` |
| `experiments/` | Deployment helper, k6 load profile, 80-run fault-injection matrix, latency/cost runs, cost model, analysis |
| `tests/` | Unit tests (controller, service, analysis smoke test) — run in CI before every build |

## Reproducing the experiment

```bash
pip install -r requirements-dev.txt && python -m pytest -q        # 20 tests

cd infra/terraform
terraform init
terraform apply -target=aws_ecr_repository.app -var image_uri=unused
# build + push the baseline image (tag <sha>-none), then:
terraform apply -var image_uri=<acct>.dkr.ecr.eu-north-1.amazonaws.com/catalogue-service:<sha>-none

# build one image per fault mode through the pipeline:
gh workflow run devsecops-pipeline -f fault_mode=crash        # likewise slow, dependency, none
cp experiments/config.example.json experiments/config.json     # fill in outputs + image URIs

python experiments/run_matrix.py      # 80 runs, ~ 12 h, resumable
python experiments/run_latency.py     # 6 fault-free runs for latency and cost
python experiments/pipeline_overhead.py --repo <owner>/<repo>
python experiments/analyze.py         # tables + figures into data/out/

terraform destroy                      # stop all charges
```

Pipeline credentials: create an IAM user with `infra/iam/thesis-pipeline-policy.json`
(replace `ACCOUNT_ID`), store its keys as the `AWS_ACCESS_KEY_ID` and
`AWS_SECRET_ACCESS_KEY` repository secrets, set the `KB_BUCKET` repository variable to
the `kb_bucket` Terraform output, and delete the user after the experiments.

Cost safety: set AWS Budgets alarms at €20 and €40 before the first `apply`, and
destroy the stack after each session. Prices in `experiments/pricing.json` are
reference values and must be replaced with eu-north-1 list prices before analysis.

## Dataset

Each run leaves `data/raw/<run_id>/` with `k6.json` (every request with status and
latency), `events.jsonl` (every controller observation and decision),
`knowledge.json` and `run.json` (injection time and ground-truth fault label).
This labelled telemetry is intended as training data for learning-based detectors
in a follow-up study.
