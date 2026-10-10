# Backup and Disaster Recovery

## 1. What holds state, and how it is protected

| State | Primary copy | Protection | Recreatable from |
|---|---|---|---|
| Raw race files | S3 `raw/` | versioning (30-day noncurrent retention), `DeletionPolicy: Retain`, ETL role can't write or delete them | local source data (reference project, read-only) via `ingest.py` |
| Processed and curated outputs | S3 `processed/`, `curated/` | versioning; content-addressed writes | **fully derivable** from raw by re-running the ETL |
| Driving-style aggregates | S3 `curated/<season>/driving_style/` | versioning | local telemetry via `process_telemetry.py` |
| Pipeline status | DynamoDB | deletion protection | **rebuildable** from `_SUCCESS.json` markers (`rebuild_status.py`) |
| Infrastructure | CloudFormation stacks | templates in git | `deploy.py` |
| Configuration | `config/project.toml` in git | git history | git |
| Code | git repository | git history (push to a remote recommended) | git |
| Lambda artifact | S3 `artifacts/` | content hash in key | `package_lambda.py` (byte-reproducible zip) |

**Deliberately not used: DynamoDB PITR/backups, cross-Region replication, AWS Backup.** All three are billed. Every piece of state here is regenerable, so they would add cost without adding recoverability.

## 2. Recovery objectives

| Objective | Target | Basis |
|---|---|---|
| RPO, raw data | 0 for anything ingested; local source is the system of record | versioning plus local source |
| RPO, derived data | 0: fully regenerable | deterministic ETL |
| RTO, one failed dataset | minutes | replay or re-ingest one race (~1 s of processing) |
| RTO, full rebuild in the same Region | ~15–20 minutes (estimate) | deploy (~6 min observed) + ingest and processing of 24 races (a few minutes) + telemetry (~40 s observed) |
| RTO, Region outage | ~30 minutes to another Region (manual) | change one config value and redeploy from git and local data |

## 3. Scenarios and procedures

### 3.1 Failed ETL job — **TESTED (live and unit)**

* *Transient*: retried in-function, then by Lambda (×2), then sent to the DLQ.
  Recovery: `python scripts/replay_dlq.py --replay`. Replay is idempotent.
* *Crash mid-run*: the claim lease expires, or the same request id resumes (`resumed_after_crash`). Unit-tested.
* Evidence: `test_transient_failure_records_failed_then_retry_succeeds`, `test_handler_raises_on_failure_so_lambda_retries`, and the DynamoDB lease-expiry test.

### 3.2 Invalid or corrupted outputs — **TESTED (unit); procedure documented**

* Outputs are validated before publishing (schema, non-null keys, unique grain). Invalid output is never written, and the dataset becomes REJECTED.
* If a logic bug published wrong but *valid-looking* outputs: fix the code, bump `TRANSFORM_VERSION`, deploy and re-ingest. The new fingerprint forces reprocessing and the old versions remain for 30 days.
* To restore a previous object version immediately:

```bash
aws s3api list-object-versions --bucket <bucket> --prefix curated/2025/pit_stops/race_id=monaco/
aws s3api copy-object --bucket <bucket> --key <key> --copy-source "<bucket>/<key>?versionId=<id>"
```

### 3.3 Accidental object deletion — **TESTED LIVE (`scripts/dr_drill.py`)**

A delete in a versioned bucket only adds a *delete marker*. Removing the marker restores the object:

```bash
aws s3api list-object-versions --bucket <bucket> --prefix raw/2025/monaco/ --query 'DeleteMarkers[?IsLatest]'
aws s3api delete-object --bucket <bucket> --key <key> --version-id <delete-marker-version-id>
```

Drill result: a curated object was deleted, GET returned 404, and removing the delete marker restored it with an **identical SHA-256** (evidence log, "DR drill (PASS)"). After 30 days the noncurrent versions expire. From then on, recovery is a re-ingest from local source, followed by reprocessing.

### 3.4 Lost configuration — **covered by git**

All resource names, limits and tags live in `config/project.toml`. Templates are in `infra/`. The S3 notification and the budget are re-applied by `deploy.py`. `scripts/preflight.py` detects drift such as name collisions and failed stacks.

### 3.5 Metadata (status table) failure — **TESTED LIVE (`scripts/dr_drill.py`)**

```bash
python scripts/rebuild_status.py            # dry run: lists the 24 markers it would restore
python scripts/rebuild_status.py --apply    # writes missing SUCCEEDED items
```

Drill result: the `2025/abu_dhabi` item was deleted, restored from `_SUCCESS.json` with a **matching fingerprint**, and a duplicate event afterwards was still SKIPPED/duplicate. Without the table, every dataset would simply be reprocessed on its next event, which is safe and cheap. The rebuild only avoids that work.

### 3.6 Regional service disruption — **documented, not tested**

1. Set `[aws].region` to the target Region in `config/project.toml`. The bucket name embeds the Region, so it won't collide.
2. Run `python scripts/deploy.py`.
3. Run `python scripts/ingest.py --target s3 --all --source <local raw>` and `process_telemetry.py`.
4. Repoint the dashboard: `sync_curated.py` + `dashboard.py`.

Limitations: until the Region recovers, objects in the failed Region are unavailable. The design doesn't depend on them because the local source is authoritative. Cross-Region replication would cut RTO to about 0 for reads, but it is **optional and not enabled**, since it doubles storage and adds transfer charges.

### 3.7 Account closure — **specific to this account**

The account is on the AWS **Free plan**, which **closes automatically on 2027-02-27** unless upgraded. Data is retained for 90 days and then deleted. Before that date, either upgrade the plan or run cleanup. The project remains fully reproducible from git plus the local source data in any new account.

## 4. Limitations

* No offsite copy of the S3 data beyond the local source files; deliberate, for cost.
* Recovering a deleted object needs a manual CLI step (demonstrated by `dr_drill.py`); there's no general restore tool.
* Telemetry raw data exists only on the local disk. Back it up separately if it matters; it can also be re-downloaded with FastF1.
* The git repository is local only and hasn't been pushed. **Push it to a remote** so the code has an offsite copy.
