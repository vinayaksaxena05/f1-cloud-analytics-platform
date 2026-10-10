# Monitoring and Operations

## 1. What is observed

| Signal | Mechanism | Status |
|---|---|---|
| Execution status per dataset | DynamoDB item: `status`, `attempts`, `rows_in`, `duration_ms`, `outputs`, `quality_warnings`, `errors` | **DEPLOYED + TESTED** |
| Structured logs | JSON lines (`etl/observability.py`) in `/aws/lambda/f1cap-race-etl`, 14-day retention | **DEPLOYED + TESTED** |
| Custom metrics | CloudWatch Embedded Metric Format, namespace `F1CloudAnalytics`, dimension `Pipeline=race-etl`: `DatasetsSucceeded`, `DatasetsRejected`, `DatasetsSkipped`, `RowsIn`, `RowsRejected`, `DurationMs`. That's 6 of the 10 free custom metrics, and the code refuses unregistered metric names | **DEPLOYED + TESTED** |
| Built-in metrics | `AWS/Lambda` (Errors, Duration, Throttles), `AWS/SQS` | available, free |
| Rejection reports | `processed/<season>/_rejections/<race>/<fingerprint>.json` | **DEPLOYED + TESTED** |
| Run markers | `processed/<season>/<race>/_SUCCESS.json` | **DEPLOYED + TESTED** |
| Billing | budget `f1cap-credit-usage` (gross, excludes credits) and the existing "No-spend Budget" | **DEPLOYED**; alerts at > $0.10 gross |

## 2. Alarms (3 of the 10 free)

| Alarm | Condition | Meaning / action |
|---|---|---|
| `f1cap-race-etl-errors` | `AWS/Lambda Errors` ≥ 1 in 5 min | unexpected or transient failure; Lambda retries automatically; check the logs |
| `f1cap-race-etl-dlq-not-empty` | DLQ visible messages ≥ 1 | an event exhausted its retries; run `scripts/replay_dlq.py` |
| `f1cap-race-etl-datasets-rejected` | `DatasetsRejected` ≥ 1 in 5 min | input failed validation; read the rejection report, fix the source, re-ingest |

All three send to SNS topic `f1cap-alerts`. The email subscription is confirmed (verified live). `TreatMissingData = notBreaching`, so a quiet pipeline doesn't alarm.

**Verified firing.** The live malformed-dataset test produced a REJECTED status. `f1cap-race-etl-datasets-rejected` went **OK → ALARM at 20:23:52 UTC on 2026-10-10**, CloudWatch recorded *"Successfully executed action … f1cap-alerts"*, and the alarm returned to OK 15 minutes later. That the email actually arrived in the inbox wasn't verified by tooling. The other two alarms have never left OK, which matches the facts: no Lambda errors and an empty DLQ.

## 3. Measured behaviour (from the deployed system)

| Measure | Value | Source |
|---|---|---|
| Datasets processed | 24 of 24 SUCCEEDED, all on the first attempt | `scripts/inventory.py` |
| Lambda processing time per race | 884–1,278 ms (median 1,104 ms) | DynamoDB `duration_ms` |
| Manifest upload → curated outputs | ~4 s, including VPC cold start | S3 timestamps (evidence log) |
| Data-quality warnings | 18 of 24 races have nulls within budget in constrained columns (e.g. Miami tyre data) | run status |
| Duplicate-event handling | SKIPPED / duplicate, no writes | live smoke test + live integration test |

## 4. Runbook

| Situation | Command / action |
|---|---|
| Health of everything | `python scripts/validate_live.py` (config) and `python scripts/inventory.py --status-only` (pipeline) |
| A race was REJECTED | read `processed/2025/_rejections/<race>/*.json` or the `errors` attribute; fix the source; `python scripts/ingest.py --target s3 --races <race>`. The changed checksum makes a new fingerprint, which triggers reprocessing |
| Lambda errors / DLQ alarm | `aws logs tail /aws/lambda/f1cap-race-etl --since 1h`; fix the cause; `python scripts/replay_dlq.py --replay` |
| Reprocess after changing transform logic | bump `TRANSFORM_VERSION` in `etl/lake.py`, deploy, then re-ingest (the fingerprint changes) |
| Status table lost | `python scripts/rebuild_status.py --apply` |
| Deploy a code change | `python scripts/deploy.py`. The new zip hash changes the artifact key; CloudFormation updates only the function |
| Refresh the dashboard | `python scripts/sync_curated.py && python app/dashboard.py` |
| Check cost exposure | `python scripts/inventory.py` (S3 bytes plus an estimate); the Budgets console |
| Tear down | `python scripts/cleanup.py` (dry run) → `--execute --confirm <bucket>` |

## 5. Failure handling summary

```text
transient error (throttle, 5xx, timeout) ─► with_retry: up to 4 attempts, jittered backoff
                                           └─► still failing: status FAILED, raise
                                               └─► Lambda async retry ×2 (claim allowed: retry_after_failure / resumed_after_crash)
                                                   └─► SQS DLQ + alarm ─► replay_dlq.py
bad data (schema, types, nulls, checksum) ─► status REJECTED + rejection report + metric + alarm
                                             (no retry: same input → "already_rejected")
Lambda killed mid-run (timeout)           ─► lease expires (120 s) or same request id resumes
newer input arrives mid-run               ─► old run loses ownership before publishing ("superseded")
```

## 6. Not implemented (documented future work)

* CloudWatch dashboard. Three are free, but alarms and the inventory script already cover a project this size.
* X-Ray tracing.
* Anomaly detection on `RowsIn`. A static row-count bound is enforced instead.
* Log-based metric filters. EMF already covers the same need.
