# Project Overview

## Problem

A local Formula 1 analytics project (`formula1-data-analysis`: FastF1 → pandas → PostgreSQL → Power BI) works, but runs only on one laptop. This project rebuilds the **workflow** as a cloud-native platform on AWS under a strict constraint: **no additional spending**.

The workflow covered is ingestion, a data lake, ETL, curated analytics, a dashboard, monitoring and recovery. The new code is written from scratch; the reference project supplies only the domain knowledge and the source data.

## Goals and outcome

| Goal | Outcome |
|---|---|
| Independent repository | `D:\Projects\f1-cloud-analytics-platform`, its own git history; the reference repo is untouched (`git status` clean throughout) |
| End-to-end cloud workflow | S3 data lake → event-driven Lambda ETL → curated datasets → DuckDB analytics → dashboard; **deployed in us-east-1** |
| Process a representative dataset | **all 24 races of the 2025 season** processed in AWS, plus local processing of 5.7 GB of telemetry |
| Zero additional cost | ₹0 out of pocket. Everything except S3 is within always-free allowances. S3 (approved by the user) is estimated at < $0.02 in credits through plan end |
| Production concerns | security (least privilege, private network, encryption), monitoring (3 alarms verified firing), DR (drilled live), HA/scaling (reference template + simulation) |
| Honest evidence | an evidence log written by the scripts, live validation (43/43), test output (85 unit + 6 live), and a documented status label for every component |

## Scope of analyses

1. **Championship and team performance.** Cumulative points by round and constructors' standings. These match the reference warehouse exactly.
2. **Race pace and consistency.** Clean-lap median pace relative to the race and lap-time coefficient of variation.
3. **Tyre strategy.** Stints, degradation slope by compound, pit stops and pit-lane time by team. Includes correct handling of safety-car pit-lane passes and missing tyre data.
4. **Driving style from telemetry.** Full-throttle, braking, coasting and DRS ratios; gear changes per km; top speed.

## Technology choices

| Layer | Choice | Rejected alternative (reason) |
|---|---|---|
| Storage | S3 (private, versioned, SSE-S3) | DynamoDB as a blob store (unnatural for files) |
| ETL compute | Lambda arm64, Python 3.13, stdlib-only package (28 KB) | Glue (DPU-hour cost); EC2/Fargate (always-on cost); pandas layer (size, cold start) |
| Metadata | DynamoDB provisioned 2/2 | on-demand (no free tier) |
| Query | DuckDB locally | Athena (per-scan cost) |
| Dashboard | static HTML + Plotly | QuickSight / hosted server (cost) |
| IaC | CloudFormation + idempotent Python scripts | Terraform (adds a tool; CloudFormation is free and native) |
| Telemetry | DuckDB locally, aggregates to S3 | uploading 5.7 GB (≈500× the storage) |

## Repository map

```text
app/            Lambda handler, DuckDB analytics + SQL views, dashboard generator, HA-reference API
etl/            contracts, parsing, validation, transforms, pipeline, status, storage, retry, telemetry
infra/          cloudformation/ (deployed: storage, network, app) + reference/ (HA, not deployed)
scripts/        preflight, deploy, package, ingest, smoke test, validate, inventory, cleanup, DR, simulation
tests/          85 unit/component tests (+ 6 opt-in live integration tests)
sample_data/    3 real 2025 races (1.2 MB) + race calendar
config/         project.toml - the single source of resource names and limits
docs/           this report + evidence/
```

See [final-report.md](final-report.md) for the consolidated report.
