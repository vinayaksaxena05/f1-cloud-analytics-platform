# Disaster Recovery: Hosted APEX and Season Processing

This extends [backup-and-disaster-recovery.md](backup-and-disaster-recovery.md), which covers the data lake, the status table and the ETL (RPO/RTO, undelete, status rebuild, DLQ replay). Everything here concerns the components added on 2026-10-12.

## 1. What holds state

| State | Where | Protection | Rebuild from |
|---|---|---|---|
| Frontend releases | site bucket: `index.html`, `assets/*`, `releases/<id>/` | versioning (30-day noncurrent); assets never deleted; release history | git: `python scripts/deploy_site.py` |
| Published analytics | site bucket: `data/v1/<season>/` | versioning | the lake: `python scripts/publish_site.py --season <year>` (deterministic) |
| Season registry and jobs | existing DynamoDB table (`season#`, `job#`, `lock#`, `quota#` items) | table deletion protection | `season#`: re-registered by republishing (S3 data is the truth). Job history is operational metadata and is not rebuilt. |
| Raw, processed and curated data for new seasons | data lake (versioned, retained bucket) | as for 2025 | FastF1: re-run the job (completed races are skipped) |
| Worker and API code | `artifacts/lambda/*.zip` in the lake; git | content-addressed keys | `python scripts/deploy_hosting.py` |
| Operator token | `.apex/operator-token.txt` (local only) | never stored in AWS | `deploy_hosting.py --rotate-token` issues a new one |

## 2. Scenarios

| Scenario | Effect | Recovery | RTO |
|---|---|---|---|
| Worker crashes or times out mid-race | the message reappears after 20 min (visibility timeout), up to 3 receives | automatic redelivery; the final attempt records FAILED; the job continues with the other races | ≤ 1 h |
| Worker dies and never reports | job stays RUNNING with a stale heartbeat | `recover_stale` (run on any seasons/job read, or `job_ops.py recover`) marks it FAILED after 15 min and releases the lock; then **Retry** (completed races skipped) | minutes |
| Job stuck in finalisation (publish error) | `finalizing_at` set, job not completed | `python scripts/job_ops.py finalize <job>` re-queues a finalize message. If the job is already FAILED: `publish_site.py --season <year>`. | minutes |
| Message dead-lettered | alarm `f1cap-season-jobs-dlq-not-empty` | `job_ops.py dlq` to inspect; `--redrive` to retry; or fail the job and Retry | minutes |
| Bad publish (wrong JSON) | wrong numbers for a season | fix code, then `publish_site.py --season <year>` (content-addressed rewrite, 5-min TTL) | ≤ 10 min |
| Bad frontend release | UI broken | `deploy_site.py --rollback <release-id>` | ≤ 5 min |
| Hosting stack deleted or broken | site down; data intact | `deploy_hosting.py`, then `publish_site.py --season 2025`, republish other seasons, then `deploy_site.py` | about 30 min |
| Abuse or request flood | credit burn | `site_kill_switch.py --disable` | minutes |
| Registry item lost | season shows NOT_PROCESSED although its data exists | republish the season. For non-protected seasons, a new job skips every completed race. | minutes |
| Source unavailable (FastF1 / Jolpica / F1 live timing) | races FAILED with the source message | retry later; already-processed data is unaffected | depends on the source |
| Account closes (Free plan ends 2027-02-27, or credits run out) | everything unavailable | new account: `deploy.py` + ingest 2025 + `deploy_hosting.py` + publish + re-run season jobs (FastF1 is the source of truth for 2018 onwards) | hours |

## 3. Invariants that make recovery safe

* Outputs are written only on success, so a failed race never overwrites earlier good data.
* All keys are deterministic per season and race. A rerun overwrites only the same objects; identical content is not rewritten at all.
* Messages for a job that is no longer active are acknowledged and ignored.
* The lock can only be released by the job that owns it, or by lease expiry.
* 2025 is protected in the API and by an IAM Deny in the worker role.

## 4. Drills performed

Recorded in [validation-report.md](validation-report.md) section 4:

* an unsigned direct call to the function URL is rejected;
* a duplicate submission and an invalid token are refused;
* stale-job recovery runs on demand;
* the release history is listed for rollback.
