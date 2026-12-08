# Evidence Log

An index of the evidence behind every claim in the reports. The primary record is [`evidence/deployment-log.md`](evidence/deployment-log.md). Every operational script appends to it automatically, with timestamped entries and masked account IDs, and entries are never edited afterwards.

| Evidence | Where |
|---|---|
| Deployment, preflight, plan, publish, release, job and kill-switch runs | [evidence/deployment-log.md](evidence/deployment-log.md) |
| Live configuration validation (original platform) | [evidence/live-validation.md](evidence/live-validation.md) |
| Unit, integration and frontend test output | [evidence/test-results.md](evidence/test-results.md) |
| Region pricing (Price List API) | [evidence/region-pricing.md](evidence/region-pricing.md) |
| HA simulation | [evidence/ha-simulation.md](evidence/ha-simulation.md) |
| Hosted APEX + multi-season: live verification and test results | [validation-report.md](validation-report.md) |
| Workload measurement (FastF1 time, memory, download) and packaging | [ec2-worker.md](ec2-worker.md) sections 1–2 |
| Account plan, Free Tier usage, CloudFront plan eligibility, EC2 prices | [cost-report.md](cost-report.md) section 7.1 |
| Screenshots of hosted APEX | `docs/images/hosted-*.png` |

## Audit of the existing deployment (2026-10-12, before any change)

| Item | Observed |
|---|---|
| Identity / region | IAM user `<iam-user>`, account `<account-id>`, `us-east-1` |
| Account plan | FREE / ACTIVE, USD 179.74 credits, ends 2027-02-27 |
| Stacks | `f1cap-storage`, `f1cap-network`, `f1cap-app`: all `CREATE_COMPLETE` (2026-10-10) |
| Data lake | `raw/` 96 objects (9.2 MB) · `processed/` 48 (2.6 MB) · `curated/` 144 (0.24 MB, 6 datasets × 24 races) · `artifacts/` 2. Block Public Access on all four settings. |
| S3 → Lambda notification | `raw/` + `_manifest.json` → `f1cap-race-etl` |
| ETL Lambda | python3.13 arm64, 256 MB, 60 s, Active, 2 private subnets |
| Status table | `f1cap-pipeline-runs`, ACTIVE, 24 items, 2 RCU / 2 WCU, no GSIs |
| Account Lambda concurrency | 10 |
| Data coverage | 2025: 24/24 races SUCCEEDED; telemetry aggregates for 24 races (local processing) |
| Git | branch `main`, clean, HEAD `11787e4` |
| Tests | 121 passed + 6 live skipped (backend), 17 passed (frontend) |
| Reference project `formula1-data-analysis` | read only, never modified (extraction code and telemetry read) |
