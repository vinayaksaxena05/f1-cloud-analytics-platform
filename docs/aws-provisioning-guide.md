# AWS Provisioning Guide

Reproduces the whole platform from a clean checkout. Every script is idempotent, so re-running any step is safe.

## 0. Prerequisites

| Need | Check |
|---|---|
| Python 3.12+ (tested on 3.13) | `python --version` |
| AWS CLI v2 configured (`aws configure` or SSO); **never put keys in this repo** | `aws sts get-caller-identity` |
| An identity allowed to create CloudFormation, IAM roles, Lambda, S3, DynamoDB, EC2/VPC, SQS, SNS, CloudWatch and Budgets | — |
| Optional: an existing AWS Budgets email subscriber, used as the alert address | — |
| Source data in `<root>/<season>/<race>/{laps,results,weather}.csv` (+ `telemetry/` for driving style) | `sample_data/` has three races |

```bash
git clone <repo> f1-cloud-analytics-platform && cd f1-cloud-analytics-platform
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt      # Windows (Git Bash)
# source .venv/bin/activate && pip install -r requirements-dev.txt  # macOS/Linux
python -m pytest                                                   # 85 passed, 6 skipped
```

Everything configurable is in `config/project.toml`: Region, stack and resource names, limits and tags.

## 1. Local-only run (no AWS)

```bash
python scripts/ingest.py --target local                # validate + copy sample races to local_lake/raw
python scripts/run_local_pipeline.py                   # same ETL code as Lambda; status in local_lake/_status
python app/dashboard.py --lake local_lake              # dist/dashboard.html
```

## 2. Pre-deployment checks (read-only)

```bash
python scripts/compare_region_pricing.py --output docs/evidence/region-pricing.md   # optional
python scripts/preflight.py
```

Preflight checks:

* identity, Region, Free plan state, credits and expiry;
* Lambda limits;
* **the cost guard on every template**;
* `validate-template`;
* the alarm budget (≤ 10);
* stack states;
* **name collisions**: it refuses to adopt a bucket, table, function, queue, log group or topic that exists outside this project's stacks.

Expected result: `PREFLIGHT PASS`.

## 3. Deploy

```bash
python scripts/deploy.py                       # alert email copied from the "No-spend Budget" subscriber
# python scripts/deploy.py --alert-email-from-budget ""   # no email alerts
```

The script runs these steps:

1. preflight;
2. the `f1cap-storage` stack;
3. the `f1cap-network` stack;
4. build the Lambda zip (deterministic, ~28 KB) → `s3://<bucket>/artifacts/lambda/f1cap-race-etl-<sha>.zip`;
5. the `f1cap-app` stack;
6. the S3 → Lambda notification (`raw/` + `_manifest.json`);
7. the budget `f1cap-credit-usage` (gross spend, excludes credits).

Each stack is deployed through a **change set**, and the planned changes are printed and logged. A first deployment takes about 6 minutes; the VPC Lambda accounts for most of it.

**Action:** confirm the "AWS Notification – Subscription Confirmation" email.

## 4. Load data

```bash
python scripts/smoke_test.py --malformed --cleanup       # 1 race end to end + rejection path, self-cleaning
python scripts/ingest.py --target s3 --all --source <path>/data/raw
python scripts/process_telemetry.py --target s3 --source <path>/data/raw --races abu_dhabi monaco ...
python scripts/inventory.py --status-only                # expect: 24 datasets, {'SUCCEEDED': 24}
```

## 5. Validate

```bash
python scripts/validate_live.py                          # writes docs/evidence/live-validation.md
F1CAP_LIVE_TESTS=1 python -m pytest -m live              # 6 live integration tests
python scripts/dr_drill.py                               # optional: undelete + status rebuild drill
```

## 6. Analytics and dashboard

```bash
python scripts/sync_curated.py                           # S3 curated/ -> data_cache/ (incremental)
python app/dashboard.py                                  # dist/dashboard.html (open in a browser; works offline)
python app/api.py --port 8080                            # optional local API: /health, /api/driver-standings, ...
python scripts/simulate_ha.py                            # optional: local ALB/ASG simulation
```

## 7. Operate

See [monitoring-and-operations.md](monitoring-and-operations.md) for the runbook: rejected datasets, DLQ replay, code deploys, reprocessing and status rebuild.

## 8. Inventory and cleanup

```bash
python scripts/inventory.py                                   # every stack resource, tagged resource, S3 usage
python scripts/cleanup.py                                     # DRY RUN: prints the plan
python scripts/cleanup.py --execute --confirm <bucket-name>   # remove infra, KEEP the data bucket
python scripts/cleanup.py --execute --confirm <bucket-name> --delete-data   # remove everything
```

Cleanup only touches resources named in `config/project.toml`. It removes the notification only if it is this project's own. It disables table deletion protection immediately before deleting the storage stack. Deleting the network stack can take up to ~40 minutes while AWS releases the Lambda's network interfaces.

## 9. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Preflight `bucket name: taken` | the name is globally unique; change `[resources].bucket` |
| Stack `ROLLBACK_COMPLETE` | inspect events (`aws cloudformation describe-stack-events`), delete the stack, redeploy |
| `ConnectionClosedError` during deploy | transient network failure; re-run `deploy.py` (idempotent) |
| Lambda times out on first event | VPC cold start; Lambda retries automatically; check `aws logs tail /aws/lambda/f1cap-race-etl` |
| Race status REJECTED | read `processed/2025/_rejections/<race>/`; fix the source; re-ingest |
| Unicode error printing on Windows | `export PYTHONIOENCODING=utf-8` |
