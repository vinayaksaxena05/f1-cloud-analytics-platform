# APEX — Frontend, Local API and One-Command Runtime

APEX is the interactive product layer on top of the deployed platform. It combines a motorsport telemetry cockpit with a cloud operations console: five pages built in React, Vite and TypeScript, served from your machine, reading **real data from the deployed AWS resources** and the local telemetry dataset.

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run-apex.ps1
```

| Status | What |
|---|---|
| **LOCAL + TESTED (live AWS)** | Frontend, local API, launcher, check, deploy plan, stop: all exercised against the deployed `us-east-1` stack |
| **No new AWS resources** | No API Gateway, public endpoint, database or other resource was created for APEX; the deploy plan reports "nothing to deploy" |

## 1. Integration decision

The preflight inspection found that the deployed platform has **no read API**. The Lambda is triggered by S3 writes and only *writes* curated data, and `app/api.py` was a minimal stdlib server for the HA simulation. Exposing data from the cloud would have meant adding API Gateway or a function URL, which is a public endpoint plus a new resource with its own cost questions.

**Chosen: a local FastAPI service (`app/apex_api/`)** bound to `127.0.0.1`. It uses the AWS CLI's configured credentials through boto3 and the region from `config/project.toml` (`us-east-1`). The browser never sees credentials, AWS endpoints or bucket URLs.

```text
Browser ──HTTP──► vite preview :5177 ──/api proxy──► FastAPI :8077 (127.0.0.1 only)
                                                      │
          ┌───────────────────────────────────────────┼──────────────────────────────┐
          ▼                                           ▼                              ▼
 S3 (ListObjectsV2 + GetObject)            DynamoDB Scan, Lambda/SQS/       local telemetry CSVs
 curated/2025/** + processed laps          CloudWatch/SNS describe calls    (read-only) via DuckDB
 → incremental ETag mirror (data_cache/)   → 30–60 s TTL cache              → per-lap JSON cache
 → in-memory DuckDB tables + SQL views
```

## 2. Data sources and provenance

Every response carries `meta.source` and `meta.verified`, and the UI shows them as a badge on every card:

| `source` | Meaning | Badge |
|---|---|---|
| `aws-s3` | Curated or processed objects from the deployed bucket (mirrored) | green "AWS S3 · synced N min ago" |
| `aws-dynamodb` | Run status scanned from `f1cap-pipeline-runs` | green "AWS DynamoDB" |
| `aws-ops` | Lambda, SQS, CloudWatch and SNS describe calls | green "AWS live" |
| `local-telemetry` | Laps sliced from the 5.7 GB local telemetry dataset (never uploaded) | green "Local telemetry" |
| `local-demo` | **Demo mode only**: 3 sample races processed locally | amber "DEMO · not production", plus a page banner |

If an S3 refresh fails but cached data exists, responses carry `stale: true` and a warning, and the UI shows a "stale" badge. With no cache, the request fails with an error code; the API **never returns an empty success for a failed AWS call**. Test fixtures live only in `frontend/src/test/fixtures.ts` and are never used by the running app.

## 3. API endpoints

The OpenAPI docs are at `http://127.0.0.1:8077/api/docs`.

| Endpoint | Source | Notes |
|---|---|---|
| `GET /api/health` | process | mode, AWS authentication (masked account), mirror state, telemetry availability |
| `POST /api/refresh` | S3 | force a mirror refresh |
| `GET /api/season/{season}/summary` | S3 | races, drivers, teams, laps, pit stops, leaders, last ETL run |
| `GET /api/season/{season}/standings` | S3 | drivers and constructors (Grand Prix points) |
| `GET /api/season/{season}/progression?top=` | S3 | cumulative points by round |
| `GET /api/season/{season}/pace?min_races=` | S3 | season pace and consistency |
| `GET /api/season/{season}/tyres` | S3 | degradation by compound; team pit-lane times |
| `GET /api/season/{season}/driving-style` | S3 | telemetry aggregates per driver |
| `GET /api/races` | S3 + calendar | 24 rounds with processed flag, winner, pole, rain, laps |
| `GET /api/races/{race}/results\|pace\|stints\|pit-stops\|weather\|driving-style` | S3 | per-race curated datasets |
| `GET /api/races/{race}/laps?driver=&limit=&offset=` | S3 (processed) | paginated, max 2,000 |
| `GET /api/telemetry/{race}/drivers` | local telemetry | drivers with telemetry files |
| `GET /api/telemetry/{race}/{driver}/laps/{lap}?max_points=` | local telemetry | distance-based trace (speed, throttle, brake, gear, RPM, DRS), downsampled to 100–3,000 points |
| `GET /api/pipeline/status?status=&limit=&offset=` | DynamoDB | per-dataset runs, counts, durations, warnings, errors |
| `GET /api/pipeline/operations` | Lambda/SQS/CloudWatch/SNS | function config, 24 h metrics, DLQ depth, alarms with transitions, subscription health |
| `GET /api/datasets?search=` | S3 index | catalog: schema, grain, partitions, objects, bytes, rows, last modified, validation |
| `GET /api/datasets/{name}/preview?race_id=&driver=&limit=&offset=` | S3 | paginated rows; the dataset name is allow-listed |

Typical latency, measured locally:

* warm queries take **4–31 ms**, from in-memory DuckDB tables;
* the first cold mirror sync takes ~45 s (192 objects, 2.8 MB, 8 parallel downloads);
* telemetry takes ~0.4 s per uncached lap and ~4 ms cached.

## 4. Pages

| Page | Content |
|---|---|
| **Overview** | KPI tiles (leader, constructors' leader, races processed, laps and clean-lap share, pit stops, data freshness); championship progression (top 5); driver standings; constructors; season calendar; pipeline health (run counts, median ETL time, alarms, DLQ, 24 h invocations, recent activity) |
| **Telemetry Lab** | Track and session selectors; drivers A/B with their laps (defaults: winner vs runner-up, each driver's fastest clean lap); lap cards; distance-aligned **speed, gap (time delta), throttle, brake, gear and RPM** charts sharing a hover cursor |
| **Race Intelligence** | Race list; header with winner, pole, laps and weather; classification with positions gained; ranked race-pace chart (gap to best, consistency in tooltip); tyre-strategy chart; pit-stop table; two-driver lap-time comparison |
| **Pipeline Operations** | Run counts and durations; Lambda configuration with 24 h invocations/errors/throttles; failure handling (DLQ depth, retries, destination, alert subscription); alarms with last-fired time; filterable runs table with expandable errors, warnings and per-run statistics |
| **Dataset Explorer** | Search; dataset cards (zone, rows, objects, size); schema with grain markers; validation status; season, race and driver filters; paginated preview |

Every data block has loading (skeleton), error (message, remediation hint, code and HTTP status, Retry) and empty states. The design uses graphite `#111318`, cards `#1C1F26`, racing red `#E10600` and text `#F4F4F5`/`#A1A1AA`, with Inter for the interface and JetBrains Mono for telemetry values and identifiers. Both fonts are bundled, so the app works offline. **Dark is the default**; the toggle (persisted, or `?theme=light`) switches to light. Data series use the colour-vision-deficiency-validated palette; racing red is reserved for the accent and single-entity emphasis.

![Overview](images/apex-overview.png)
![Telemetry Lab](images/apex-telemetry.png)
![Race Intelligence](images/apex-races.png)
![Pipeline Operations](images/apex-pipeline.png)
![Dataset Explorer](images/apex-datasets.png)
![Telemetry Lab, light theme](images/apex-telemetry-light.png)

## 5. Scripts

| Script | Does | Never does |
|---|---|---|
| `scripts/run-apex.ps1` | Checks Python ≥ 3.12, Node ≥ 18, npm and the AWS CLI; verifies identity (`sts get-caller-identity`, masked) and region; read-only checks of stacks, bucket, Lambda, table, DLQ and alarms; installs deps and builds the frontend **only when out of date**; starts the API and frontend as background processes; waits for health; warms the S3 mirror; opens the browser; prints URLs, logs and the stop command | start duplicates (detects live tracked processes); kill processes it didn't start (fails if a port is taken by a foreign process); print secrets |
| `scripts/stop-apex.ps1` | Stops the tracked process **trees**: the venv `python.exe` is a redirector with a child interpreter. A process is only stopped if its PID, start time and image name all match | touch any other process |
| `scripts/check-apex.ps1` | Read-only: identity and region; stacks; resources; curated objects per dataset (expects 24 partitions each); run markers; Lambda invocations/errors/throttles (24 h); DynamoDB run status; DLQ; alarms; local packages, build freshness and telemetry source; running processes and health. Exit 1 on any FAIL | run jobs, write anything |
| `scripts/deploy-apex.ps1` | Preflight; **read-only plan** (change sets created, described, deleted) for the *existing* stacks plus Lambda-code, notification and budget drift; stops when nothing changed; typed `DEPLOY` confirmation; replacements or removals refused unless `-AllowReplacement` and the stack name is typed; then a read-only check. `-PlanOnly` is available | rebuild data; delete buckets, tables or stacks; create replacement infrastructure; deploy billable types (the cost guard refuses them) |

Options: `run-apex.ps1 -Mode demo` (explicitly labelled local demo, no AWS calls), `-NoBrowser`, `-Restart`, `-Stop`, `-SkipResourceCheck`.

Runtime state lives in `.apex/` (git-ignored): `run/state.json` holds the tracked processes, and `logs/` holds `api.*.log`, `web.*.log`, `launcher.log`, `build.log`, `npm.log` and `pip.log`.

### Without AWS credentials

`run-apex.ps1` reports the exact failure (for example `The config profile (x) could not be found` or `InvalidClientTokenId`) and explains how to fix it. In an interactive session it asks whether to start the **labelled local demo**; otherwise it exits with code 2. It never claims the cloud backend is healthy. Demo mode builds its own fresh lake in `.apex/demo_lake` with the current ETL code. The older `local_lake/` predates the pit-stop fixes and is not used.

## 6. Security

* The API listens on `127.0.0.1` only. It has no authentication, which is appropriate for a single-user local tool; don't expose the ports.
* Credentials stay in the AWS CLI credential chain. Nothing secret is placed in environment variables, command lines, the frontend bundle, generated HTML or logs. Tests check the scripts and the health payload for credential-looking strings.
* Account IDs are masked (`1234****9012`) in every API response and script output.
* Only read actions are used: S3 List/Get (curated and processed prefixes only, never `raw/`), DynamoDB Scan, Lambda/SQS/CloudWatch/SNS describe calls, and `GetMetricStatistics` (not `GetMetricData`, which is outside the free CloudWatch API allowance).
* Lambda environment variables and the alert email address are deliberately not returned.
* Path inputs are validated: race ids against the calendar, driver codes `^[A-Z]{3}$`, lap 1–100, dataset names allow-listed. SQL uses bound parameters.
* The telemetry source (the reference project) is opened read-only by DuckDB.

## 7. Cost

APEX adds **no resources**. Per session it makes:

* one S3 LIST pass per 10 minutes, plus GETs only for changed objects (the first sync is ~192 GETs, about $0.00008);
* a 24-item DynamoDB scan at most every 30 s while pages are open (provisioned capacity, free tier);
* a few dozen CloudWatch, SQS and SNS describe calls per minute at most while the Operations page is open (cached 60 s, inside the 1M free API requests).

This stays within the approach approved in [cost-report.md](cost-report.md).

## 8. Testing

| Suite | Result |
|---|---|
| API (`tests/test_apex_api.py`): demo mode on real sample data, cloud mode against moto (S3, DynamoDB, STS), stale-cache and no-credential paths, error mapping, account masking, OpenAPI | 21 passed |
| PowerShell (`tests/test_powershell_scripts.py`): parser check, ASCII-only, no credential strings | 15 passed |
| Frontend (`vitest`): formatting, telemetry maths (interpolation, delta, resampling), API client errors, **stale-data race regression**, provenance badges, error state, Overview render with fixtures | 17 passed |
| TypeScript `tsc -b` | clean |
| Live: run → check (all OK) → second run (no duplicates) → stop (0 server processes left); demo mode; no-credentials diagnostics; `deploy-apex.ps1` → "nothing to deploy" | done (section 9) |

## 9. Live verification (2026-10-10)

* `run-apex.ps1` passed every check: tooling, identity (account `1234****9012`), region `us-east-1`, 3 stacks `CREATE_COMPLETE`, bucket with 24 `race_results` partitions, Lambda Active, table ACTIVE 2/2, DLQ 0, 3 alarms OK. The S3 mirror reported 24/24 races, verified.
* Running it a second time detected the live processes and **did not start duplicates**.
* `check-apex.ps1` passed. It showed 6 curated datasets × 24 partitions, 24 run markers, **Lambda 34 invocations / 0 errors / 0 throttles in 24 h** (a window that includes the full-season load), and 24/24 SUCCEEDED.
* `deploy-apex.ps1`: preflight PASS. The plan found **no changes** to any stack, a Lambda package matching the repository, and the notification and budget present. **Nothing was deployed.**
* `stop-apex.ps1`: 3 server processes → 0. A second stop was a no-op.
* Demo mode: `verified=false`, warning banner, operations endpoint refused (503 `aws_not_used_in_demo`), fresh lake with current pit-stop logic.

## 10. Known limitations

* **Windows-only launcher** (PowerShell 5.1+). The API and frontend themselves are cross-platform: `uvicorn app.apex_api.main:create_app --factory` and `vite preview`.
* Don't pipe the launcher's output into another program from a non-PowerShell shell (`… | sed`). The background servers inherit the pipe, so the reader waits until APEX is stopped. Running it normally, or redirecting to a file, is fine.
* The first cloud start downloads ~2.8 MB from S3 (~45 s from India to `us-east-1`); later starts are incremental.
* The Telemetry Lab needs the local telemetry dataset (set `F1CAP_TELEMETRY_SOURCE`); without it the page explains why. Only Race sessions are in the source data.
* The gap (time-delta) chart is computed over the shared distance of two downsampled traces. It can differ slightly from the official lap-time difference, and both values are shown.
* Season 2025 only, which is what the platform processed.
