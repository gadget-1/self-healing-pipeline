# Self-healing DevSecOps pipeline — serverless vs. container

Artefact of the BSc thesis *Automated Self-Healing in DevSecOps Pipelines: A Comparative
Evaluation of Serverless and Container-Based Deployments* (Junxian Yao, LUT University, 2026).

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
pip install -r requirements-dev.txt && python -m pytest -q        # 22 tests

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

The raw telemetry of the 80 fault-injection runs and the six latency runs is attached to the
release [`dataset-v1`](https://github.com/gadget-1/self-healing-pipeline/releases/tag/dataset-v1)
as `dataset-v1.zip` (80 MB, 2.7 GB unpacked). Extract it in the repository root; it fills
`data/raw/` and `data/latency/`, which `experiments/analyze.py` reads. The AWS account ID has
been replaced by `123456789012`; nothing else was changed.

| Path | Content |
|---|---|
| `data/results.csv` | One row per run: scenario, deployment model, injection, detection and recovery times |
| `data/pipeline_runs.csv` | Pipeline durations with and without the security gates |
| `data/schedule.csv` | Randomised execution order |
| `data/out/` | Tables and figures of thesis Chapter 5 |
| `data/raw/<run_id>/` (release) | `k6.json` (every request), `events.jsonl` (controller observations and decisions), `knowledge.json`, `run.json` (injection time and ground-truth fault label) |
| `data/latency/<model>-<rate>/` (release) | `k6.json`, `summary.json`, `meta.json` |

The labelled telemetry is intended as training data for learning-based detectors
in a follow-up study.
