# Architecture

Status legend used in every document:

| Label | Meaning |
|---|---|
| **DEPLOYED + TESTED** | Running in AWS (`us-east-1`) and verified by a live test or live validation check |
| **LOCAL + TESTED** | Runs on the developer machine; covered by automated tests |
| **IMPLEMENTED, NOT TESTED** | Code exists, not exercised end-to-end |
| **SIMULATED** | Behaviour demonstrated locally with stand-ins; nothing deployed |
| **REFERENCE / FUTURE** | Documented design or template only; never deployed |

## 1. System context

```mermaid
flowchart LR
    subgraph Local["Developer laptop (India)"]
        SRC["F1 race CSVs<br/>(reference project, read-only)"]
        TEL["Telemetry CSVs<br/>5.7 GB, stays local"]
        ING["scripts/ingest.py<br/>validate + upload"]
        TP["scripts/process_telemetry.py<br/>DuckDB, bounded memory"]
        SYNC["scripts/sync_curated.py"]
        DUCK["DuckDB views<br/>app/analytics.py"]
        DASH["Static dashboard<br/>dist/dashboard.html"]
        API["app/api.py<br/>(HA reference tier)"]
    end
    subgraph AWS["AWS us-east-1"]
        S3[("S3 data lake<br/>raw / processed / curated")]
        L["Lambda f1cap-race-etl<br/>arm64, private subnets"]
        DDB[("DynamoDB<br/>pipeline-runs")]
        DLQ[["SQS DLQ"]]
        CW["CloudWatch logs,<br/>EMF metrics, 3 alarms"]
        SNS["SNS email alerts"]
    end
    SRC --> ING -->|"HTTPS PUT"| S3
    TEL --> TP -->|"curated/driving_style"| S3
    S3 -->|"ObjectCreated raw/**/_manifest.json"| L
    L -->|"GET raw/*  PUT processed/*, curated/*<br/>(S3 gateway endpoint)"| S3
    L -->|"claim / complete<br/>(DynamoDB gateway endpoint)"| DDB
    L -.->|"after 2 retries"| DLQ
    L --> CW --> SNS
    S3 -->|"curated/ only"| SYNC --> DUCK --> DASH
    DUCK --> API
```

ASCII version (for plain-text viewers):

```text
 local race CSVs ──ingest.py──► S3 raw/2025/<race>/{laps,results,weather}.csv
 (validated first)                    └─ _manifest.json  (written LAST = commit marker)
                                                │ S3 event (prefix raw/, suffix _manifest.json)
                                                ▼
                         ┌──────── Lambda f1cap-race-etl (VPC, 2 AZs, no internet) ────────┐
                         │ claim(dataset, fingerprint) ──► DynamoDB  (idempotency guard)   │
                         │ read + checksum + validate raw ──► transform ──► validate output │
                         │ ownership check ──► PUT processed/ + curated/ (skip if identical)│
                         │ complete(SUCCEEDED | REJECTED | FAILED) + EMF metrics            │
                         └───────┬───────────────────────────────┬──────────────────────────┘
                     failure after 2 retries                CloudWatch Logs / metrics
                                 ▼                                 ▼
                           SQS dead-letter                3 alarms ──► SNS ──► email
 local telemetry (5.7 GB) ──DuckDB──► curated/2025/driving_style/  (only ~2 KB/race uploaded)
 S3 curated/ ──sync_curated.py──► data_cache/ ──DuckDB views──► dashboard.html / api.py
```

## 2. Design principles and why

| Decision | Reason |
|---|---|
| **Serverless, event-driven ETL** (S3 → Lambda) | No always-on compute. Lambda requests and compute fit the always-free allowance by 4–5 orders of magnitude. |
| **Manifest as commit marker** | Three files make up one race. The ETL fires only after all three are uploaded and checksummed, so a half-uploaded race never gets processed. |
| **Raw files never touched by the ETL** | The function's IAM role cannot write `raw/`. Inputs are immutable, and recursion is impossible by construction. |
| **Status table + fingerprint** | Duplicate S3 events, Lambda retries and manual replays become cheap no-ops. New input data always wins. |
| **Content-addressed writes** | Identical output is not rewritten, so S3 versioning doesn't accumulate useless versions. |
| **Telemetry processed locally** | 5.7 GB would raise the S3 footprint about 500× and doesn't suit small Lambda functions. DuckDB streams it on the laptop, and only the aggregates go to the cloud. |
| **DuckDB instead of Athena** | Athena bills per data scanned, with a 10 MB minimum per query. Local DuckDB queries cost nothing and run in milliseconds at this data size. |
| **Static HTML dashboard** | No server or BI licence is needed. A single file works offline. |
| **Lambda in a private VPC with gateway endpoints** | Demonstrates network isolation at zero cost. There is no internet path, and endpoint policies restrict access to this project's bucket and table. |
| **Three stacks: storage / network / app** | Compute and network can be torn down and rebuilt without touching data. The bucket has `DeletionPolicy: Retain`. |

## 3. Modules

| Path | Responsibility | Runs in |
|---|---|---|
| `etl/schemas.py` | Explicit raw-input contracts (columns, types, null budgets, row bounds) and curated output schemas + grains | Lambda + local |
| `etl/parsing.py` | Strict, null-aware parsers for FastF1 text values (durations, ints, booleans) | Lambda + local |
| `etl/validation.py` | Raw-file validation (size, header, types, nulls, row counts), uniqueness and curated-output checks | Lambda + local |
| `etl/transform.py` | Pure transformations: clean-lap classification, pace, tyre stints, pit stops, results, conditions | Lambda + local |
| `etl/pipeline.py` | Orchestrates one race: claim → validate → transform → validate → publish → record | Lambda + local |
| `etl/status.py` | Idempotency/status store (DynamoDB conditional writes; JSON-file equivalent for local) | Lambda + local |
| `etl/storage.py` | Object storage abstraction: `LocalStorage` and `S3Storage` with the same keys | Lambda + local |
| `etl/retry.py` | Bounded exponential backoff with jitter for transient errors only | Lambda + local |
| `etl/observability.py` | JSON logs and CloudWatch Embedded Metric Format (6 registered metrics) | Lambda + local |
| `etl/lake.py` | Key layout, manifests, fingerprints, deterministic CSV output | Lambda + local |
| `etl/ingest.py` | Validates local race folders and publishes them to `raw/` | local |
| `etl/telemetry.py` | Driving-style aggregates from telemetry via DuckDB | local only |
| `app/lambda_handler.py` | Lambda entry point: S3 events + replay payloads, recursion guard | Lambda |
| `app/analytics.py`, `app/sql/` | DuckDB typed views + analytical SQL views | local |
| `app/dashboard.py` | Static HTML dashboard generator | local |
| `app/api.py` | Stateless read-only HTTP API with `/health` (application tier of the HA reference) | local |
| `app/apex_api/` | **APEX** local FastAPI service: S3 mirror, DynamoDB/ops reads, telemetry traces, provenance ([apex-frontend.md](apex-frontend.md)) | local (127.0.0.1) |
| `frontend/` | **APEX** React + Vite + TypeScript interface (5 pages) | local browser |
| `scripts/*-apex.ps1` | One-command Windows runtime: run, check, deploy (plan + confirm), stop | local |
| `infra/cloudformation/*.yaml` | Deployed infrastructure (storage, network, app) | AWS |
| `infra/reference/production-ha.yaml` | ALB + Auto Scaling + NAT + optional Multi-AZ RDS, **not deployed** | reference |
| `scripts/` | Preflight, deploy, package, ingest, smoke test, validation, inventory, cleanup, DR tools | local |

## 4. Data flow and data model

### 4.1 Lake layout (deterministic keys)

| Zone | Key pattern | Written by | Mutability |
|---|---|---|---|
| raw | `raw/2025/<race_id>/{laps,results,weather}.csv` | ingest (user) | immutable in practice; corrections create new versions |
| raw | `raw/2025/<race_id>/_manifest.json` | ingest, last | triggers the ETL |
| processed | `processed/2025/<race_id>/laps_clean.csv` | Lambda | rewritten only if content changes |
| processed | `processed/2025/<race_id>/_SUCCESS.json` | Lambda | run record (status rebuild source) |
| processed | `processed/2025/_rejections/<race_id>/<fp>.json` | Lambda | why an input was rejected |
| curated | `curated/2025/<dataset>/race_id=<race_id>/data.csv` | Lambda / telemetry tool | analytics contract |
| artifacts | `artifacts/lambda/f1cap-race-etl-<sha256>.zip` | deploy | code version = content hash |

`race_id` values are ASCII slugs; for example, `são_paulo` becomes `sao_paulo`. The slugs are safe for S3 event encoding, Windows paths and DuckDB.

### 4.2 Source datasets (from the reference project)

| File | Grain | Rows per race | Notes |
|---|---|---|---|
| `laps.csv` | driver × lap | ~900–1,450 | lap/sector times as pandas timedelta text, tyre data, track status |
| `results.csv` | driver | 20 | classification, grid, points, status |
| `weather.csv` | ~1 per minute | ~150 | air/track temperature, humidity, rain, wind |
| `telemetry/<DRV>.csv` | sample (~7 Hz) | ~39,000 per driver | speed, throttle, brake, gear, RPM, DRS, distance — **local only** |

Volumes: race-level files total **9.0 MiB for the full 2025 season** (24 races). Telemetry is **5.7 GB**.

### 4.3 Curated datasets (the analytics contract)

| Dataset | Grain | Key metrics |
|---|---|---|
| `race_results` | season, round, race_id, driver | grid, finish, status, points, positions gained |
| `driver_race_pace` | … driver | clean laps, median/mean/fastest lap, std dev, consistency CV, pace relative to race median, gap to best median |
| `tyre_stints` | … driver, stint | compound, start/end lap, laps, clean laps, average clean lap, degradation slope (s/lap of tyre age) |
| `pit_stops` | … driver, stop_number | in-lap, compound before/after, pit-lane time, `tyre_data_known` |
| `race_conditions` | season, round, race_id | weather averages, max track temperature, rain observed |
| `driving_style` | … driver | full-throttle, braking, coasting and DRS-open ratios; average RPM; gear changes/km; top speed |

### 4.4 Transformation rules worth knowing

The real data drove these rules; each is unit-tested.

* **Clean lap.** A lap counts only if it has a lap time, isn't lap 1, isn't a pit in/out lap, isn't deleted, ran under green-flag track status `"1"`, and is within **110% of the fastest clean lap in the same conditions**. Slick and wet tyres are separate classes. A single threshold discarded 407 intermediate-tyre laps in the wet 2025 Australian GP.
* **Pit stop ≠ pit-lane transit.** FastF1's `Stint` increments on *any* pass through the pit lane. In 2025 Australia (laps 2–4) and Canada (laps 67–70) the field was routed through the pit lane under the safety car without changing tyres. A transit counts as a stop only if the compound changed, or tyre life didn't advance by exactly one lap. That rule catches Sainz's switch to a used set at Monaco and excludes Russell's drive-through there. Excluded transits are counted in the run stats.
* **Untrustworthy tyre data.** In 2025 Miami, 14 drivers have no tyre data for laps 1–24. For a driver with *any* missing tyre data in a race, every transit counts as a stop flagged `tyre_data_known = false`. The tyre columns therefore have a 50% null budget, and exceeding it produces a recorded warning rather than a rejection.
* **Grand Prix points only.** The source contains race sessions, not sprints. The resulting standings match the reference warehouse exactly for all 21 drivers; see [testing-and-validation.md](testing-and-validation.md).

## 5. Deployment model

| Stack | Resources | Lifecycle |
|---|---|---|
| `f1cap-storage` | S3 bucket (`DeletionPolicy: Retain`), bucket policy, DynamoDB table (deletion protection on) | long-lived; holds state |
| `f1cap-network` | VPC, 2 private subnets in `us-east-1a`/`us-east-1b`, route table, S3 + DynamoDB gateway endpoints, security group | rebuildable |
| `f1cap-app` | IAM role, Lambda, async-invoke config, S3 invoke permission, log group, SQS DLQ, SNS topic + subscription, 3 alarms | rebuildable |
| outside CloudFormation | S3 → Lambda notification (avoids a cross-stack cycle); `f1cap-credit-usage` budget | managed by `deploy.py` / `cleanup.py` |

All names come from `config/project.toml`. The bucket name includes the account ID and Region, which makes it globally unique and deterministic.

## 6. Networking

* **Deployed.** The Lambda runs in two private subnets across two Availability Zones. The VPC has **no internet gateway, no NAT gateway, no public IPv4 and no default route**; all four are verified live. The function reaches S3 and DynamoDB only through **gateway VPC endpoints**, which have no hourly or per-GB charge. The endpoint policies allow only this project's bucket and table, which guards against data exfiltration from inside the VPC. The security group has no inbound rules, and its only outbound rule is HTTPS.
* **Why not interface endpoints or NAT.** Both bill hourly. The preflight cost guard refuses interface endpoints.
* **Client access.** Laptop scripts call AWS public endpoints over TLS. The bucket policy denies non-TLS requests and TLS below 1.2.
* **Production reference.** Public subnets for the ALB, private subnets for instances, and one NAT gateway per AZ. See [load-balancing-and-scaling.md](load-balancing-and-scaling.md).

## 7. Dashboard

`app/dashboard.py` renders a single self-contained HTML file. Plotly is bundled inline, so it works offline. The file contains:

* stat tiles;
* championship progression for the top 5;
* constructors' standings;
* race pace vs consistency;
* tyre degradation by compound;
* pit-lane time by team;
* driving style from telemetry.

The chart colours come from a palette validated for colour-vision deficiency in both light and dark mode. Every chart has a hover tooltip and a **table view**, and labels are applied selectively and de-collided. **Power BI** can consume the same curated CSVs through *Get Data → Folder* on `data_cache/curated/2025/<dataset>/` without a new licence. That integration is documented but not tested here.
