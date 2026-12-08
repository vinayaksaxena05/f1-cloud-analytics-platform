# Final Report — F1 Cloud Analytics Platform

**Repository:** `f1-cloud-analytics-platform` (independent of the reference project `formula1-data-analysis`)
**AWS Region:** `us-east-1`
**Deployment date:** 2026-10-10

---

## 1. Executive summary

The platform rebuilds a laptop-bound Formula 1 analytics pipeline as an AWS cloud-native workflow:

* **Ingest.** Local race files are validated and land in a private **S3 data lake**.
* **Process.** A manifest upload triggers an **event-driven Lambda ETL** that validates, transforms and publishes **curated datasets**. Every run is recorded in **DynamoDB**, which makes duplicate and retried events safe no-ops.
* **Analyse.** **DuckDB** analyses the curated zone and a static **dashboard** presents it.
* **Operate.** Failures are retried with bounds, dead-lettered, alarmed and emailed.

Results:

* The whole stack is deployed through CloudFormation.
* It processed **all 24 races of the 2025 season** (9 MB race-level data) in AWS.
* It also processed **5.7 GB of telemetry** locally for driving-style analysis.
* It passed **85 unit tests, 6 live integration tests, 43 live configuration checks**, a live smoke test including the rejection path, and a live DR drill.
* Its championship standings match the reference PostgreSQL warehouse **exactly** for all 21 drivers.

Cost: **₹0 out of pocket.** The only metered service is S3, whose usage is credit-funded. The user approved it, and it's estimated at **< $0.02** through the end of the Free plan. The load-balanced EC2 production tier (~$128–156/month) is delivered as a guarded reference template plus a local simulation, and is **not deployed**.

## 2. Requirements coverage

| Area | Delivered | Status |
|---|---|---|
| Deployment architecture | 3 CloudFormation stacks (storage / network / app), idempotent deploy via change sets | DEPLOYED + TESTED |
| Database and storage | S3 lake with raw/processed/curated zones; DynamoDB status table; DuckDB query layer | DEPLOYED + TESTED |
| Networking | private VPC across 2 AZs, no IGW/NAT/public IP, gateway endpoints with bucket/table-scoped policies | DEPLOYED + TESTED |
| Security | least-privilege role (IAM simulator), SSE-S3, TLS-only, block public access, no secrets | DEPLOYED + TESTED |
| Scalability | per-race Lambda fan-out; HA reference (ALB + ASG, 2 AZs) | DEPLOYED (serverless) / REFERENCE + SIMULATED (EC2) |
| Monitoring | JSON logs, 6 EMF metrics, 3 alarms → SNS email; alarm firing verified | DEPLOYED + TESTED |
| Backup and DR | versioning + lifecycle, retained bucket, regenerable derived data, status rebuild, DLQ replay | DEPLOYED + DRILLED |
| AWS provisioning | preflight with cost guard and collision checks; deploy; package; smoke test; validate; inventory; cleanup | DEPLOYED + TESTED (cleanup: dry run only) |
| Cost analysis | Price List API comparison across 3 Regions; allowance mapping; gross estimate; budgets | DONE |
| Testing and validation | unit, component (moto), live integration, live config validation, reference cross-check | DONE |

## 3. Architecture

Full diagrams (Mermaid and ASCII) are in [architecture.md](architecture.md). The summary:

```text
 local CSVs ──ingest (validate, checksum)──► S3 raw/2025/<race>/ + _manifest.json (commit marker)
                                                   │ S3 event (raw/ … _manifest.json)
                                                   ▼
            Lambda f1cap-race-etl  (python3.13 arm64, 256 MB, private subnets in us-east-1a/b)
              claim ► validate ► transform ► validate ► ownership check ► publish ► complete
                │ S3 gateway endpoint          │ DynamoDB gateway endpoint       │ CloudWatch
                ▼                              ▼                                 ▼
        processed/ + curated/          f1cap-pipeline-runs              3 alarms ► SNS ► email
                                                                         2 retries ► SQS DLQ
 S3 curated/ ──sync──► DuckDB views ──► static dashboard / stateless API (/health)
```

### Deployed resources (from `scripts/inventory.py`)

| Stack | Resources |
|---|---|
| `f1cap-storage` | S3 bucket `f1cap-datalake-<account-id>-us-east-1`, bucket policy, DynamoDB `f1cap-pipeline-runs` |
| `f1cap-network` | VPC, 2 private subnets, route table + 2 associations, S3 and DynamoDB gateway endpoints, security group |
| `f1cap-app` | IAM role, Lambda `f1cap-race-etl`, event-invoke config, S3 invoke permission, log group, SQS `f1cap-race-etl-dlq`, SNS `f1cap-alerts` + email subscription, 3 CloudWatch alarms |
| Outside CloudFormation | S3 → Lambda notification; budget `f1cap-credit-usage` |

That's 23 CloudFormation resources. The Resource Groups Tagging API returns 19 ARNs tagged `Project=f1-cloud-analytics-platform`: 16 resources plus the 3 stacks. Untaggable types such as the bucket policy, permission and route associations aren't listed.

## 4. Data engineering highlights

* **Contracts at both boundaries.** Raw inputs are checked for size, header, types, null budgets, row bounds, duplicate keys and laps→results referential integrity. Curated outputs are checked for schema, non-null keys and unique grain before publishing.
* **Idempotency and correctness under retries.** The manifest checksum fingerprint drives conditional claims in DynamoDB. A crash mid-run resumes through a lease or the same request id. A stale run can't publish over newer data, because ownership is checked first. Identical outputs are not rewritten.
* **Real-data findings.** Each of these is encoded as a rule and a test:
  * In 2025 Australia (laps 2–4) and Canada (laps 67–70) the field passed through the pit lane under the safety car. A naive `Stint`-based count reports these as pit stops.
  * Monaco shows a stop onto a *used* set (Sainz, tyre life 5 → 9) and a drive-through (Russell, 9 → 10).
  * Miami has no tyre data for laps 1–24 for 14 drivers. The race is kept, flagged and warned about rather than rejected, which keeps the championship correct.
  * The wet Australian GP needs a per-condition outlier threshold. Without it, 407 laps on intermediates are discarded.
* **Telemetry at scale without cloud cost.** DuckDB streams 165 MB per race with a 1 GB memory cap, about 1.5 s per race. Only ~2 KB of aggregates per race go to S3.

## 5. Results

### 5.1 Pipeline (live)

24/24 races SUCCEEDED on the first attempt. Lambda took 884–1,278 ms per race (median 1,104 ms), and manifest-to-curated took about 4 s. The S3 footprint is ~12 MiB in total.

### 5.2 Analytics (2025 season, Grand Prix points)

| Analysis | Finding |
|---|---|
| Championship | NOR 394, VER 389, PIA 381, RUS 289, LEC 225 (identical to the reference warehouse) |
| Constructors | McLaren 775, Mercedes 424, Red Bull Racing 410 |
| Pace vs consistency | PIA and NOR fastest relative to the race median (−1.2%); HAD most consistent (lowest lap-time CV) |
| Tyres | median degradation Soft +0.021 s/lap, Medium −0.002, Hard −0.017 (fuel burn-off included; relative order Soft > Medium > Hard as expected) |
| Pit lane | McLaren quickest median pit-lane time (23.21 s); Williams slowest (~23.8 s) |
| Driving style | full-throttle share ~42–47% of moving samples; VER and LEC highest |

### 5.3 Dashboard

![Dashboard (light)](images/dashboard-light.png)

The dark theme is also shown in [images/dashboard-dark.png](images/dashboard-dark.png). It isn't an automatic colour flip; it uses palette steps validated against the dark surface.

## 6. Testing and validation

| Suite | Result |
|---|---|
| Unit + component | 85 passed |
| Live integration | 6 passed |
| Live configuration (`validate_live.py`) | 43 passed, 0 failed |
| Live smoke test (happy path + malformed rejection + cleanup) | PASS |
| Live DR drill (undelete + status rebuild) | PASS |
| Alarm firing | `datasets-rejected` OK → ALARM → SNS action executed (20:23:52 UTC) |
| HA simulation | even round robin, 1×502 during failure detection, same-AZ replacement, scale-out to 3 |

Details, including the defects found and fixed during development, are in [testing-and-validation.md](testing-and-validation.md).

## 7. Cost and region

`us-east-1` was chosen after comparing Price List API rates across us-east-1, us-east-2 and ap-south-1. It ties for the lowest price on every billed item and is the home of billing metrics; latency doesn't matter for a batch workload. Through the plan end, the cost is ₹0 out of pocket and about $0.01 gross in S3 credits, with every other service inside its always-free allowance. A second budget was added because the existing one includes credits and would never alert on credit-funded usage. See [cost-report.md](cost-report.md) and [region-comparison.md](region-comparison.md).

## 8. Limitations

1. **The HA tier is not deployed.** The ALB, Auto Scaling, NAT and Multi-AZ RDS are a reference template plus a local simulation, because of cost.
2. **Telemetry is processed locally.** It isn't stored or processed in AWS.
3. **Grand Prix points only.** Sprint sessions aren't in the source data.
4. **Lambda concurrency is capped at 10** (new-account limit). Reserved concurrency can't be configured at this limit.
5. **Some paths were not exercised live:**
   * actual email delivery;
   * Region failover;
   * `cleanup --execute` (the platform must stay up for the demonstration);
   * DLQ replay (the DLQ was always empty);
   * Power BI.
6. **The account closes on 2027-02-27** unless upgraded. The platform is fully reproducible from git and the local source data.
7. **The git repository is local and hasn't been pushed to a remote.**
8. **Tyre-degradation slopes include fuel burn-off.** They are comparable across compounds, but they aren't pure tyre wear.

## 9. Future work

* Fuel-corrected degradation.
* Sprint sessions and qualifying comparisons. The ETL contract would extend with a session dimension.
* Parquet curated outputs with Athena partition projection, if a cost assessment allows.
* Cloud telemetry processing through SQS fan-out per driver file.
* CI on GitHub Actions running the unit suite and `cfn` validation.
* An IAM Identity Center deployment role instead of a long-lived IAM user.

## 9a. APEX: interactive product layer

A React, Vite and TypeScript frontend (Overview, Telemetry Lab, Race Intelligence, Pipeline Operations, Dataset Explorer) runs on a **local FastAPI service** that reads the deployed resources read-only:

* an S3 curated/processed mirror;
* the DynamoDB run status;
* Lambda, SQS, CloudWatch and SNS describe calls;
* local DuckDB telemetry for distance-aligned lap traces.

A local API was chosen because the platform had no read API, and adding one (API Gateway or a function URL) would have created a public endpoint and new resources. Every block shows the provenance of its data, and demo data is labelled "not production".

`scripts/run-apex.ps1` starts everything with one command. It checks tools, AWS identity and region, and every deployed resource, then starts and tracks the processes without duplicates. `check-apex.ps1` is read-only. `deploy-apex.ps1` plans with change sets and deployed nothing because nothing had changed. `stop-apex.ps1` stops only what was started.

Results: 21 API tests, 15 script tests, 17 frontend tests and a live run/check/stop cycle. Details and screenshots are in [apex-frontend.md](apex-frontend.md).

![APEX Overview](images/apex-overview.png)

## 9b. Hosted APEX and multi-season processing (2026-10-12)

**Live:** <https://nuzvgktnt6tgecmgkm55n6cb3q0hgvjw.lambda-url.us-east-1.on.aws/>. This is the full 2025 season, served entirely from AWS, with no local server.

| Work-order item | Status |
|---|---|
| APEX hosted on AWS, no laptop dependency | **LIVE**: private S3 site bucket served through a public HTTPS Lambda function URL (interim edge mode), with security headers, gzip and immutable asset caching |
| CloudFront + OAC (target design) | **IMPLEMENTED + TESTED; BLOCKED live**: the account needs AWS Support verification for CloudFront. Switching is one config value and one deploy. |
| Hosted API (seasons, jobs, pipeline status, operations) | **LIVE** |
| 2025 analytics available | **LIVE**: 1,285 published files, 463 fastest-lap traces from the local telemetry, validation 9 pass / 2 warn / 0 fail, numbers identical to the verified baseline |
| Season processing (Lambda worker, SQS, job registry, validation, publishing) | **IMPLEMENTED + TESTED** on real 2024 data; **deployed but disabled**; no live job yet, postponed by the user |
| EC2 worker | **EVALUATED, NOT DEPLOYED**: Lambda fits the measured workload inside the always-free tier; costed EC2 design in [ec2-worker.md](ec2-worker.md) |
| Cost | ₹0 out of pocket; no paid service; small credit-funded S3 usage ([cost-report.md](cost-report.md) section 7) |
| Tests | 228 backend + 39 frontend passing; all earlier regression tests unchanged |

Documents:

* [hosting-architecture.md](hosting-architecture.md)
* [multi-season-processing.md](multi-season-processing.md)
* [ec2-worker.md](ec2-worker.md)
* [validation-report.md](validation-report.md)
* [disaster-recovery.md](disaster-recovery.md)
* [security.md](security.md) section 7
* [evidence-log.md](evidence-log.md)

## 10. How to reproduce

Follow [aws-provisioning-guide.md](aws-provisioning-guide.md):

```bash
pip install -r requirements-dev.txt
pytest
python scripts/preflight.py
python scripts/deploy.py
python scripts/ingest.py --target s3 --all --source <data/raw>
python scripts/validate_live.py
python scripts/sync_curated.py
python app/dashboard.py
```

Cleanup: `scripts/cleanup.py`. Evidence: [`docs/evidence/`](evidence/).
