# F1 Cloud Analytics Platform

**Live site:** <https://nuzvgktnt6tgecmgkm55n6cb3q0hgvjw.lambda-url.us-east-1.on.aws/> (APEX, 2025 season)

**Docs:** [Final report](docs/final-report.md) · [Architecture](docs/architecture.md) · [Hosting architecture](docs/hosting-architecture.md) · [Multi-season processing](docs/multi-season-processing.md) · [All documents](#documentation)

A cloud-native Formula 1 analytics platform on AWS. The data path is:

1. Race data is validated locally.
2. It lands in a private S3 data lake.
3. An event-driven Lambda ETL processes it, guarded by a DynamoDB idempotency table.
4. The ETL publishes curated datasets.
5. DuckDB queries those datasets, and a static dashboard presents them.

Everything is monitored, alarmed and recoverable. The constraint was a **zero additional-cost** target on an AWS Free-plan account.

**Status: deployed in `us-east-1`. The full 2025 season (24 races) is processed in AWS, plus 5.7 GB of telemetry processed locally. 121 backend tests, 17 frontend tests, 6 live integration tests and 43 live configuration checks pass. APEX (frontend, local API and Windows launcher) runs on the live data.**

```text
local CSVs ─ingest─► S3 raw/ ─_manifest.json event─► Lambda (private VPC, 2 AZs) ─► S3 processed/ + curated/
                                                       │  └─ DynamoDB run status (idempotency)
                                                       └─ CloudWatch logs + EMF metrics ─► 3 alarms ─► SNS email
                                                          └─ failures after 2 retries ─► SQS DLQ
S3 curated/ ─sync─► DuckDB views ─► dist/dashboard.html (static, offline) · app/api.py (HA reference tier)
```

## Hosted APEX and multi-season processing (2026-10-12)

**Live site (2025 season):** <https://nuzvgktnt6tgecmgkm55n6cb3q0hgvjw.lambda-url.us-east-1.on.aws/>

> **Current state.** The site runs in **interim edge mode**: a public HTTPS Lambda function URL serves the private site bucket, because CloudFront needs AWS Support account verification on this new account. Switching to the CloudFront design is one config value plus `deploy_hosting.py` ([hosting-architecture.md](docs/hosting-architecture.md) section 0). Season processing is deployed but **disabled** (`jobs.submission_enabled = false`); no other season has been processed yet.

Target design: APEX is **hosted entirely on AWS**. A CloudFront URL serves the React app from a private S3 bucket. Analytics are pre-published as static JSON per season, and a small Lambda API (function URL behind CloudFront origin access control) handles seasons, jobs and pipeline status. From the **Seasons** page a user can request processing of another season (2018–2025). A token-gated job runs a Lambda worker with FastF1, at most 2 races in parallel, that feeds the **unchanged** race ETL. The worker validates the season across races and publishes it. 2025 stays the protected, verified baseline. No EC2: Lambda fits the measured workload inside the always-free allowance ([ec2-worker.md](docs/ec2-worker.md)).

```bash
python scripts/deploy_hosting.py --plan      # read-only
python scripts/deploy_hosting.py             # creates stack f1cap-hosting (typed confirmation)
python scripts/publish_site.py --season 2025 --telemetry-source ../formula1-data-analysis/data/raw
python scripts/deploy_site.py                # release the frontend (rollback: --rollback <id>)
python scripts/submit_job.py --season 2024   # same request the UI sends (token from .apex/operator-token.txt)
python scripts/job_ops.py status             # operator view; recover / finalize / dlq
python scripts/site_kill_switch.py --disable # emergency stop
```

| Document | Contents |
|---|---|
| [Hosting architecture](docs/hosting-architecture.md) | diagram, design choices, static API, caching, rollback, abuse controls, HA reference |
| [Multi-season processing](docs/multi-season-processing.md) | workflow, state machines, concurrency control, data layout, FastF1 limitations, data quality |
| [EC2 worker evaluation](docs/ec2-worker.md) | measurements, Lambda vs EC2 (stop / terminate), costed EC2 design, recovery |
| [Validation report](docs/validation-report.md) | tests, live verification, the live 2024 job |
| [Disaster recovery](docs/disaster-recovery.md) | scenarios and procedures for the hosted components |

## APEX: the interactive app (one command)

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run-apex.ps1      # start (checks AWS, builds if needed, opens browser)
powershell -ExecutionPolicy Bypass -File .\scripts\check-apex.ps1    # read-only health check
powershell -ExecutionPolicy Bypass -File .\scripts\deploy-apex.ps1   # plan + confirm; deploys only real changes
powershell -ExecutionPolicy Bypass -File .\scripts\stop-apex.ps1     # stop only what run-apex started
```

APEX is a React, Vite and TypeScript cockpit with five pages: **Overview, Telemetry Lab, Race Intelligence, Pipeline Operations and Dataset Explorer**. It sits on a local FastAPI service that reads the deployed S3, DynamoDB, Lambda, SQS and CloudWatch resources read-only, plus the local telemetry, and creates no AWS resources. Every block shows where its data came from. `-Mode demo` runs a clearly labelled local demo without AWS. See [docs/apex-frontend.md](docs/apex-frontend.md).

![APEX Telemetry Lab](docs/images/apex-telemetry.png)

## Quick start (pipeline and scripts)

```bash
python -m venv .venv && .venv/Scripts/python -m pip install -r requirements-dev.txt
python -m pytest                                   # 121 passed, 6 skipped (live tests are opt-in)
cd frontend && npm ci && npm test && cd ..          # 17 frontend tests

# Local only - no AWS needed
python scripts/ingest.py --target local && python scripts/run_local_pipeline.py
python app/dashboard.py --lake local_lake          # open dist/dashboard.html

# AWS (read docs/aws-provisioning-guide.md first)
python scripts/preflight.py && python scripts/deploy.py
python scripts/ingest.py --target s3 --all --source <path-to>/data/raw
python scripts/validate_live.py
python scripts/sync_curated.py && python app/dashboard.py
```

## What is where

| Implemented and deployed | Implemented locally | Simulated / reference only |
|---|---|---|
| S3 data lake (private, SSE-S3, versioned, TLS-only) | DuckDB analytics views | ALB + EC2 Auto Scaling across 2 AZs (`infra/reference/production-ha.yaml`) |
| Lambda ETL in a private VPC (no IGW/NAT) with gateway endpoints | static dashboard | health-check, replacement and scale-out simulation (`scripts/simulate_ha.py`) |
| DynamoDB idempotency/status table | telemetry driving-style processing | Multi-AZ RDS (optional in the reference template) |
| SQS DLQ, CloudWatch logs/metrics, 3 alarms, SNS email | stateless API with `/health` | Region failover (documented procedure) |
| Credit-usage budget (gross spend alert) | | Power BI connection (documented) |

## Key results

* **Championship standings match the reference PostgreSQL warehouse exactly** for all 21 drivers (Grand Prix points).
* Lambda processing takes ~1.1 s per race. Manifest upload to curated output takes ~4 s.
* **Least privilege is proven with the IAM policy simulator.** The ETL can't write its own input zone, so it can't trigger itself.
* **The rejection path was verified live:** a malformed dataset was REJECTED, a rejection report was written, and the alarm fired and published to SNS.
* **The DR drill passed live:** a deleted object was restored byte-identical, and the status table was rebuilt from S3.
* Real data-quality issues are handled explicitly and documented:
  * safety-car pit-lane passes vs pit stops;
  * missing tyre data in 2025 Miami;
  * wet-race outlier thresholds.

## Cost

| | |
|---|---|
| Out-of-pocket | **₹0** (Free plan) |
| Metered, credit-funded | S3 only, ≈ $0.0003/month storage; < $0.02 estimated through plan end |
| Production HA tier, if deployed | ≈ $128–156/month, which is why it is a reference template |

Details: [docs/cost-report.md](docs/cost-report.md), [docs/region-comparison.md](docs/region-comparison.md).

## Documentation

| Document | Contents |
|---|---|
| [Final report](docs/final-report.md) | consolidated report for submission |
| [APEX frontend & runtime](docs/apex-frontend.md) | pages, local API, endpoints, provenance, launcher scripts, security, verification |
| [Project overview](docs/project-overview.md) | goals, scope, technology choices |
| [Architecture](docs/architecture.md) | diagrams, modules, data flow, data model, networking, deployment model |
| [Region comparison](docs/region-comparison.md) | us-east-1 vs us-east-2 vs ap-south-1 |
| [AWS provisioning guide](docs/aws-provisioning-guide.md) | step-by-step deploy, validate, clean up |
| [Security](docs/security.md) | IAM, encryption, network, secrets, threats |
| [Cost report](docs/cost-report.md) | allowances, estimates, safeguards, uncertainty |
| [Load balancing and scaling](docs/load-balancing-and-scaling.md) | serverless scaling, HA reference, simulation |
| [Monitoring and operations](docs/monitoring-and-operations.md) | metrics, alarms, runbook |
| [Backup and disaster recovery](docs/backup-and-disaster-recovery.md) | RPO/RTO, scenarios, drills |
| [Testing and validation](docs/testing-and-validation.md) | results, coverage, failures found |
| [Evidence](docs/evidence/) | deployment log, live validation, test output, pricing, HA simulation |

## Cleanup

```bash
python scripts/cleanup.py                                    # dry run
python scripts/cleanup.py --execute --confirm <bucket-name> --delete-data
```

**Note:** this AWS account is on the Free plan, which closes automatically on 2027-02-27 unless upgraded.

## Data source

Race data was originally extracted with [FastF1](https://github.com/theOehrly/Fast-F1) by the reference project. It is used for educational purposes.
