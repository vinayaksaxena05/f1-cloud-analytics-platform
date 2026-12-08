# Multi-Season Processing

A user picks a season in APEX, confirms, and the season is processed on AWS: extracted with FastF1, validated, transformed by the **unchanged** race ETL, validated across races, and published. 2025 remains the protected, verified baseline.

| Component | Status |
|---|---|
| Season registry and jobs in the existing DynamoDB table | IMPLEMENTED + TESTED (unit, moto) + DEPLOYED (2025 registered live) |
| Worker (plan → race × N → finalize), resumable and idempotent | IMPLEMENTED + TESTED (real 2024 fixture through the real ETL) + DEPLOYED, **disabled**; no live season job yet (postponed by the user) |
| Sprint and qualifying classifications | IMPLEMENTED + TESTED (real 2024 China data) |
| Cross-season validation | IMPLEMENTED + TESTED + LIVE on 2025 (9 pass, 2 warn, 0 fail) |
| Season selector, Process Season, job monitor, cross-season page | IMPLEMENTED + TESTED (vitest) + DEPLOYED (Process Season shows "Processing disabled" until jobs are enabled) |

## 1. User workflow

1. Pick a season on **Seasons**. Each card shows AVAILABLE / PARTIAL / FAILED / NOT PROCESSED / QUEUED / RUNNING, races available against expected, the last job and the validation counts.
2. Click **Process Season**. The confirmation dialog shows:
   * the year;
   * the expected workload (20–24 events; minutes estimated from the measured per-race time and concurrency 2);
   * the compute note (Lambda always-free allowance; small credit-funded S3 usage; no out-of-pocket charge);
   * the telemetry option;
   * the operator-token field.
3. `POST /api/jobs` validates the request and creates the job record (QUEUED). It returns 202 with the job ID; the API then enables the worker trigger.
4. The worker plans the season from its own schedule (RUNNING; the race list becomes known), then processes races, two at a time.
5. **Job monitor** (polls every 10 s while active) shows:
   * the job ID, status, and the requested, started, completed and heartbeat times;
   * **races processed / expected, counted from the worker's own records**. Before planning it says "race list not known yet"; it never shows an invented percentage;
   * per-race state, sessions, telemetry, duration and errors;
   * the season validation checks;
   * the failure reasons.
6. On success, the season appears in the topbar selector and in every page (Overview, Race Intelligence, Telemetry Lab, Dataset Explorer, Cross-season comparison).
7. On failure or partial failure, **Retry failed races** starts a new job that skips completed races.

## 2. State machines

```text
Job:   QUEUED ──plan──► RUNNING ──last race recorded──► finalize ──► SUCCEEDED | PARTIAL | FAILED
         │                 │                                          ▲
         └── stale (no heartbeat 15 min) / lease (90 min) expired ────┘  FAILED + lock released
Race:  PENDING ──► RUNNING ──► SUCCEEDED | SKIPPED (already complete) | REJECTED (contract) | FAILED
Season registry: NOT_PROCESSED ─► QUEUED ─► RUNNING ─► AVAILABLE | PARTIAL | FAILED
                 (a failed reprocess of an AVAILABLE season stays AVAILABLE: data is intact)
```

## 3. Concurrency control and idempotency

All of this uses conditional writes in the **existing** status table. Race runs keep their `<season>/<race>` keys; job items use prefixes that can never collide with them. `is_race_run_key` filters job items out of every existing reader, including `check-apex.ps1`.

| Item | Purpose and condition |
|---|---|
| `lock#season-worker` | One active job. `attribute_not_exists OR lease_expires_at < now`. Released only by the owning job (`job_id = :job`). |
| `quota#<UTC date>` | ≤ 3 submissions per day (`submissions < :max`). A refused submission releases the lock. |
| `job#<id>` | Created with `attribute_not_exists`. `start_job` requires `status = QUEUED` (a redelivered plan is a no-op). |
| race entry in `job#<id>` | Recorded once: `races.<id>.status IN (PENDING, RUNNING)`. The counter update happens in the same write, so redelivery can't double-count. |
| `finalizing_at` | Claimed once (`attribute_not_exists`). Exactly one worker publishes. |
| `season#<year>` | Registry: status, data_status, races available/expected, last job, validation summary, errors, retry count, pipeline version, dataset locations. |

* **Duplicate requests:** a second submission while a job is active gets 409 `job_active`, with the active job ID.
* **Completed season:** 409 `season_available` unless `reprocess: true` is sent explicitly.
* **Protected season (2025):** 409 `season_protected`. This is enforced in the API **and** by an IAM Deny on every 2025 prefix in the worker role.
* **Re-running a race (resumability):** the race is skipped without downloading if `raw/<s>/<race>/_manifest.json` exists and the ETL run record is SUCCEEDED for exactly that manifest's fingerprint.

## 4. Data organisation

The keys are deterministic and season-scoped (`etl/lake.py`), so seasons can never overwrite each other. A test asserts that every key written by a 2024 job starts with `<zone>/2024/`.

```text
raw/<season>/<race>/{laps,results,weather}.csv     # same contracts as 2025
raw/<season>/<race>/_manifest.json                 # commit marker -> existing S3 -> ETL trigger
raw/<season>/<race>/session_{Q,S}_results.csv      # qualifying / sprint classification (raw)
raw/<season>/<race>/_provenance.json               # job, FastF1 version, schedule backend, counts (no trigger)
processed/<season>/_calendar.csv                   # the season's own schedule (completed events)
processed/<season>/_calendar_provenance.json       # schedule backend and per-backend event counts
processed/<season>/<race>/laps_clean.csv           # ETL (unchanged)
processed/<season>/_season_validation.json         # cross-race validation report
curated/<season>/<ETL datasets>/race_id=<race>/data.csv   # ETL (unchanged)
curated/<season>/session_results/race_id=<race>/data.csv  # worker
curated/<season>/driving_style/race_id=<race>/data.csv    # worker (2025: local telemetry job)
curated/<season>/telemetry_laps/race_id=<race>/<DRV>_<lap>.json + _index.json
site bucket: data/v1/<season>/**                   # published static API
```

## 5. Extraction (FastF1) and source limitations

`etl/extract.py` (`FastF1Source`):

* **Schedule:** queries the `fastf1`, `ergast` and `f1timing` backends and uses the most complete answer. It records per-backend counts and a `backends_disagree` flag in the calendar provenance.
  * Measured 2026-10-12: for 2024 the F1 live-timing index lists **only 15 of 24 rounds**, while Ergast/Jolpica lists all 24.
  * FastF1's own GitHub-hosted backend was unreachable from the development network; its failure is non-fatal.
* **Completed events only:** the Grand Prix must be at least one day in the past.
* **Race session:** `session.load(laps, weather, telemetry=<option>)` written with `DataFrame.to_csv`, exactly like the reference extraction. It is validated against the **same raw contracts** before upload and again by the ETL.
* **Event formats:** `conventional`, `sprint_shootout` (2023) and `sprint_qualifying` (2024+) are read from the schedule. Qualifying classification is fetched for every event, sprint classification only where the event has one.
* **Telemetry (optional, default on):**
  * merged car + position data per driver, the same call as the reference project;
  * driving-style aggregates computed by the existing DuckDB job (`etl.telemetry.build_driving_style`);
  * one fastest-lap trace per driver.
  * A telemetry failure is a warning, not a race failure.
* **Network:**
  * 60 s socket timeout on every request (FastF1 sets none on most calls);
  * 3 in-process attempts with backoff for network errors;
  * then SQS redelivery, at most 3 receives, then the DLQ.
* **Disk and cache:** the FastF1 cache lives in `/tmp` and is **cleared after every race**. The durable "cache" is the raw zone: completed races are never downloaded again.
* **Concurrency:** 2 races in parallel (SQS event-source maximum concurrency), never the whole season at once.

## 6. Data quality across seasons

### Preserved 2025 safeguards

| Safeguard | Where | Regression test |
|---|---|---|
| Safety-car pit-lane passes are not pit stops | `etl/transform.py` (tyre change required) | `test_safety_car_pit_lane_pass_is_not_a_stop` |
| Miami 2025: no tyre data on laps 1–24, so a 50 % null budget, stops flagged `tyre_data_known=false` | `etl/schemas.py`, `etl/transform.py` | `test_unknown_tyre_data_assumes_stop_and_flags_it` |
| Wet-race filter must not discard 407 laps (per-condition outlier threshold) | `etl/transform.py` | `test_wet_laps_use_their_own_outlier_threshold` |
| Standings are Grand Prix points unless sprint results are ingested | `app/apex_api/service.py::standings` | `test_season_without_sprint_results_reports_grand_prix_points_only` |

The ETL Lambda code was **not redeployed**: `transform.py`, `validation.py`, `pipeline.py`, `parsing.py` and `status.py` are byte-identical to the deployed version.

### Not applied blindly to other years

* No 2025 fact is hard-coded in validation.
* Coverage is measured against the season's own calendar.
* Sprint points are claimed only when **every** sprint event of the season has an ingested and validated sprint classification. Otherwise the API says, for example, "Grand Prix points only: sprint results ingested for 4/6 sprints".
* A real cross-season observation: **Canada 2024** (wet start, drying track) excludes 213 laps as slow outliers. Those laps are on slicks at the start of the drying phase, which is the expected behaviour of the per-condition rule, and the counts are recorded in the run statistics rather than hidden. São Paulo 2024 shows one pit-lane pass without a tyre change, correctly not counted as a stop.

### Season validation (`app/season_validation.py`)

| Check | Fails / warns when |
|---|---|
| race coverage | races missing against the calendar (warn) or races outside it (fail) |
| season and race keys | any row's season, round or race_id disagrees with the calendar |
| duplicate keys | any dataset's grain is duplicated anywhere in the season |
| driver and team dimensions | implausible counts, null keys, malformed codes, unusual entry lists |
| lap times | invalid (≤ 0 or > 600 s) fail; > 25 % missing per race warns |
| tyre stint integrity | non-contiguous or overlapping stints fail; unknown compounds warn |
| pit-stop plausibility | > 6 stops per driver-race warns; counts untimed and unknown-tyre stops and excluded pit-lane passes |
| championship points per race | a race total other than 101–102 warns (shortened races are legitimate) |
| sprint results | sprint events without an ingested classification |
| telemetry availability | processed races without driving-style metrics |
| curated schemas | any dataset's columns differ from its contract |

Missing data is reported, never fabricated. A season with a failed check is still published, because the per-race data passed every per-race contract. The failure is shown on the job, on the season card and in `validation.json`, and recorded in the job errors.

## 7. API

| Method | Path | Auth | Result |
|---|---|---|---|
| GET | `/api/seasons` | none | supported seasons, registry state, policy limits, active job; runs stale-job recovery |
| GET | `/api/jobs?season=&limit=` | none | recent jobs |
| GET | `/api/jobs/<id>` | none | job with per-race progress, validation, errors |
| POST | `/api/jobs` `{"season": 2024, "include_telemetry": true, "reprocess": false}` | operator token | 202 + job; 400 / 401 / 403 / 409 / 413 / 429 / 503 with stable codes |
| POST | `/api/jobs/<id>/retry` | operator token | 202 + new job (FAILED/PARTIAL only) |

Bodies are capped at 2 KB. Unknown fields are rejected, types are strict (`true` is not a season), and the season must be an integer inside the allow-listed range.

## 8. Operating it

```bash
python scripts/job_ops.py status     # lock, jobs, queue and DLQ depth
python scripts/job_ops.py recover    # stale-job recovery on demand
python scripts/publish_site.py --season 2024   # republish a season (e.g. after a publisher change)
```

See [ec2-worker.md](ec2-worker.md) for the worker lifecycle and operator recovery, and [disaster-recovery.md](disaster-recovery.md) for failure scenarios.
