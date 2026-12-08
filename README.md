# F1 Cloud Analytics Platform

**Live site:** <https://nuzvgktnt6tgecmgkm55n6cb3q0hgvjw.lambda-url.us-east-1.on.aws/> (APEX, 2025 season)

**Docs:** [Final report](docs/final-report.md) · [Architecture](docs/architecture.md) · [Hosting architecture](docs/hosting-architecture.md) · [Multi-season processing](docs/multi-season-processing.md) · [All documents](#documentation)

A serverless Formula 1 analytics pipeline on AWS. Race data goes into an S3 data lake, an S3 event triggers a Lambda ETL that cleans and curates it, and the APEX web app shows the results. It runs in `us-east-1` on an AWS Free plan account, and the goal was to spend nothing beyond the free allowance.

The full 2025 season (24 races) has been processed in AWS. Car telemetry (5.7 GB) was processed locally.

## How it works

```text
local CSVs ─ingest─► S3 raw/ ─_manifest.json event─► Lambda (private VPC, 2 AZs) ─► S3 processed/ + curated/
                                                       │  └─ DynamoDB run status (idempotency)
                                                       └─ CloudWatch logs + EMF metrics ─► 3 alarms ─► SNS email
                                                          └─ failures after 2 retries ─► SQS DLQ
S3 curated/ ─sync─► DuckDB views ─► dist/dashboard.html (static, offline) · app/api.py (HA reference tier)
```

1. Race CSVs are validated locally and uploaded to `raw/` in a private S3 bucket.
2. When a race's `_manifest.json` arrives, S3 invokes the ETL Lambda. It runs in a private VPC with no internet gateway or NAT.
3. The ETL writes cleaned data to `processed/` and analysis tables to `curated/`. A DynamoDB table records each run, so a race is never processed twice by accident.
4. A failed run is retried twice and then goes to an SQS dead-letter queue. CloudWatch alarms send email through SNS.
5. DuckDB reads the curated data for the static dashboard and for APEX.

## Hosted site and season processing

APEX is a React, Vite and TypeScript app. On AWS, a Lambda function URL serves the site from a private S3 bucket and also runs a small API for seasons, jobs and pipeline status. Analytics are published as static JSON files, one set per season.

The intended setup puts CloudFront in front of the site, and the CloudFormation template includes it. New AWS accounts need AWS Support verification before they can create CloudFront distributions, so for now the site runs directly on the function URL. Switching to CloudFront is one config value and a redeploy ([hosting architecture](docs/hosting-architecture.md), section 0).

Seasons from 2018 to 2025 can be requested from the Seasons page. A request needs an operator token. It queues one SQS message per race, and a Lambda worker downloads each race with FastF1 (two at a time) and runs it through the same ETL as before. 2025 is the verified baseline and can't be reprocessed. No season other than 2025 has been processed in AWS yet. The worker runs on Lambda rather than EC2 because the measured workload fits in the free allowance ([EC2 evaluation](docs/ec2-worker.md)).

```bash
python scripts/deploy_hosting.py --plan      # read-only
python scripts/deploy_hosting.py             # creates stack f1cap-hosting (typed confirmation)
python scripts/publish_site.py --season 2025 --telemetry-source ../formula1-data-analysis/data/raw
python scripts/deploy_site.py                # release the frontend (rollback: --rollback <id>)
python scripts/submit_job.py --season 2024   # same request the UI sends (token from .apex/operator-token.txt)
python scripts/job_ops.py status             # operator view; recover / finalize / dlq
python scripts/site_kill_switch.py --disable # emergency stop
```

## Running APEX locally

APEX has five pages: Overview, Telemetry Lab, Race Intelligence, Pipeline Operations and Dataset Explorer. Locally it runs on a FastAPI service that reads the deployed S3, DynamoDB, Lambda, SQS and CloudWatch resources (read-only) along with the local telemetry. It doesn't create any AWS resources. `-Mode demo` runs it without AWS on labelled sample data. See [docs/apex-frontend.md](docs/apex-frontend.md).

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run-apex.ps1      # start (checks AWS, builds if needed, opens browser)
powershell -ExecutionPolicy Bypass -File .\scripts\check-apex.ps1    # read-only health check
powershell -ExecutionPolicy Bypass -File .\scripts\deploy-apex.ps1   # shows the plan, deploys only what changed
powershell -ExecutionPolicy Bypass -File .\scripts\stop-apex.ps1     # stop what run-apex started
```

![APEX Telemetry Lab](docs/images/apex-telemetry.png)

## Quick start

```bash
python -m venv .venv && .venv/Scripts/python -m pip install -r requirements-dev.txt
python -m pytest                                   # 228 passed, 6 skipped (live tests are opt-in)
cd frontend && npm ci && npm test && cd ..          # 39 frontend tests

# Local only, no AWS needed
python scripts/ingest.py --target local && python scripts/run_local_pipeline.py
python app/dashboard.py --lake local_lake          # open dist/dashboard.html

# AWS (read docs/aws-provisioning-guide.md first)
python scripts/preflight.py && python scripts/deploy.py
python scripts/ingest.py --target s3 --all --source <path-to>/data/raw
python scripts/validate_live.py
python scripts/sync_curated.py && python app/dashboard.py
```

## What's deployed and what isn't

| Deployed on AWS | Runs locally | Reference design only |
|---|---|---|
| S3 data lake (private, SSE-S3, versioned, TLS-only) | DuckDB analytics views | ALB + EC2 Auto Scaling across 2 AZs (`infra/reference/production-ha.yaml`) |
| Lambda ETL in a private VPC with gateway endpoints | Static dashboard | Health-check, replacement and scale-out simulation (`scripts/simulate_ha.py`) |
| DynamoDB status table | Telemetry driving-style metrics | Multi-AZ RDS (optional in the reference template) |
| SQS DLQ, CloudWatch logs and metrics, 3 alarms, SNS email | Stateless API with `/health` | Region failover (documented procedure) |
| Hosted APEX site and API (Lambda function URL) | | Power BI connection (documented) |
| Credit-usage budget alert | | |

## Results

* Championship standings match the reference PostgreSQL warehouse for all 21 drivers (Grand Prix points).
* A race takes about 1.1 s in Lambda, and about 4 s from manifest upload to curated output.
* The IAM policy simulator confirms the ETL role can't write to `raw/`, so the ETL can't trigger itself.
* In a live test, a malformed dataset was rejected: the rejection report was written and the alarm sent an SNS email.
* In a disaster-recovery drill, a deleted object was restored byte for byte and the status table was rebuilt from S3.
* Data-quality cases handled in the ETL: telling safety-car pit-lane passes apart from real pit stops, missing tyre data at the 2025 Miami GP, and separate outlier thresholds for wet races.

## Cost

| | |
|---|---|
| Out of pocket | ₹0 (Free plan) |
| Metered, paid from credits | S3 storage only, about $0.0003/month; under $0.02 estimated through the end of the plan |
| Production HA tier, if deployed | about $128–156/month, which is why it stays a reference template |

Details: [docs/cost-report.md](docs/cost-report.md), [docs/region-comparison.md](docs/region-comparison.md).

## Documentation

| Document | Contents |
|---|---|
| [Final report](docs/final-report.md) | consolidated project report |
| [Project overview](docs/project-overview.md) | goals, scope, technology choices |
| [Architecture](docs/architecture.md) | diagrams, modules, data flow, data model, networking, deployment |
| [Hosting architecture](docs/hosting-architecture.md) | hosted site, static API, caching, rollback, abuse controls |
| [Multi-season processing](docs/multi-season-processing.md) | job workflow, state machines, concurrency, data layout, FastF1 limits |
| [EC2 worker evaluation](docs/ec2-worker.md) | measurements, Lambda vs EC2, costed EC2 design |
| [APEX frontend and runtime](docs/apex-frontend.md) | pages, local API, endpoints, launcher scripts, security |
| [Region comparison](docs/region-comparison.md) | us-east-1 vs us-east-2 vs ap-south-1 |
| [AWS provisioning guide](docs/aws-provisioning-guide.md) | deploy, validate, clean up |
| [Security](docs/security.md) | IAM, encryption, network, secrets, threats |
| [Cost report](docs/cost-report.md) | free allowances, estimates, safeguards |
| [Load balancing and scaling](docs/load-balancing-and-scaling.md) | serverless scaling, HA reference, simulation |
| [Monitoring and operations](docs/monitoring-and-operations.md) | metrics, alarms, runbook |
| [Backup and disaster recovery](docs/backup-and-disaster-recovery.md) | RPO/RTO, scenarios, drills |
| [Disaster recovery (hosted)](docs/disaster-recovery.md) | procedures for the hosted components |
| [Testing and validation](docs/testing-and-validation.md) | results, coverage, failures found |
| [Validation report](docs/validation-report.md) | tests and live checks for the hosted site |
| [Evidence](docs/evidence/) | deployment log, live validation, test output, pricing, HA simulation |

## Cleanup

```bash
python scripts/cleanup.py                                    # dry run
python scripts/cleanup.py --execute --confirm <bucket-name> --delete-data
```

The AWS account is on the Free plan, which closes on 2027-02-27 unless it is upgraded.

## Data source

Race data was extracted with [FastF1](https://github.com/theOehrly/Fast-F1) and is used for educational purposes.
