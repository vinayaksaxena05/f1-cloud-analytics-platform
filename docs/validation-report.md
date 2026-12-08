# Validation Report: Hosted APEX and Multi-Season Processing (2026-10-12)

The labels mean exactly this:

| Label | Meaning |
|---|---|
| **LIVE** | Verified against the deployed AWS resources |
| **TESTED** | Automated tests (moto / fixtures / vitest), no AWS |
| **NOT RUN** | Implemented, not exercised live; reason given |

## 1. Automated tests

| Suite | Before | After |
|---|---|---|
| Backend (pytest) | 121 passed, 6 skipped (live, opt-in) | **228 passed, 6 skipped** |
| Frontend (vitest) | 17 passed | **39 passed** |
| TypeScript `tsc -b` | clean | clean |
| Hosted production build (`VITE_APEX_HOSTED=1`) | — | builds |

All earlier regression tests still pass unchanged. That includes the four 2025 safeguards (safety-car pit-lane passes, Miami tyre gaps, the wet-race threshold, Grand Prix-only standings); see [multi-season-processing.md](multi-season-processing.md) section 6.

| New test file | Covers |
|---|---|
| `tests/test_jobs.py` (29) | season allow-list validation (types, range, injection strings); protected season; duplicate and **concurrent** submissions (exactly one admitted); daily quota (and lock release on refusal); completed season vs explicit reprocess; status transitions; once-only race counting under redelivery; once-only finalisation; partial failure then retry; a failed reprocess never downgrading an available season; stale-heartbeat and max-runtime recovery; dangling-lock release; never releasing another job's lock; job items invisible to race-run readers |
| `tests/test_season_worker.py` (10) | full job on **real 2024 FastF1 output** through the real ETL, validation and publisher (sprint points VER 25 + 8 = 33); S3 key separation by season; partial failure → resumable retry (completed race not re-downloaded); redelivered message processed once; transient errors redelivered, then bounded; inactive and unknown messages ignored; no completed events; sprint and qualifying parsing and validation; calendar compatibility; trigger stopped when idle |
| `tests/test_hosted_api.py` (40) | health; seasons; operator-token auth (missing, wrong, oversized, disabled); request validation (types, unknown fields, JSON, 2 KB cap); submit → SQS → poll → duplicate 409; protected and retry rules; pipeline status excluding job items; 404 routing; bounded query parameters; no account-ID leaks; trigger enabled only for an accepted job; **interim static serving** (SPA fallback, gzip, cache headers, 304, security headers, allow-list blocks `releases/`, traversal and over-long paths; read-only; off in CloudFront mode) |
| `tests/test_publish_and_validation.py` (9) | real 2024 race through unchanged contracts and ETL; curated schemas identical across seasons; season validation (coverage, injected duplicates and foreign race keys); Grand-Prix-only basis without sprints; bounded publisher output; **published files equal local API responses** |
| `tests/test_infra.py` (+10) | private site bucket; OAC-only API in CloudFront mode and invocation-restricted public URL in interim mode; HTTPS and headers; bounded worker concurrency and runtime; worker cannot write ETL-owned datasets or 2025 (the template Deny matches config); least-privilege roles; cost guard refusing logging, WAF, Lambda@Edge, Origin Shield, HTTP, an unalarmed public URL, an unbounded event source; API bundle stdlib-only |
| `frontend/src/test/hosted.test.tsx` (22) | hosted path resolution (including rejecting unvalidated input); client-side paging and filtering; "not published" errors; OAC body hash and token header; Seasons page (status per season, protected 2025, confirmation with workload and cost note, token required, POST body); job progress from reported counts only, with no percentage before planning; failure reason and retry |

## 2. Measurements that drove the design

These come from [ec2-worker.md](ec2-worker.md):

* about 15 s, 230 MB and 8.5 MB downloaded per race without telemetry;
* about 30 s, 440 MB and 101 MB per race with telemetry;
* plus 11 s to merge telemetry for all drivers;
* a 239.6 MiB pruned worker package, which fits Lambda's 250 MiB limit;
* 4 real 2024 races passing the unchanged ETL.

## 3. Live deployment (us-east-1)

| Step | Result |
|---|---|
| Preflight (read-only) | PASS: identity, region, Free plan (USD 179.74), cost guard on 4 templates, all valid, 7 alarms of 10 |
| First deploy, `EdgeMode=cloudfront` | **FAILED at the Distribution**: CloudFront requires AWS Support account verification for new accounts. Automatic rollback; cleanup (failed stack record, empty site bucket). Existing stacks untouched. |
| Redeploy, `EdgeMode=lambda-url` (user decision) | **CREATE_COMPLETE**, with job submission disabled (no token hash deployed) |
| Publish 2025 (`publish_site.py`) | 1,285 files (31.5 MiB) and **463 fastest-lap traces** cut from the local telemetry; validation **9 pass, 2 warn, 0 fail**; `season#2025` registered AVAILABLE (protected). A local network outage (DNS) interrupted the first runs; content-addressed rerun resumed. |
| Frontend release (`deploy_site.py`) | release `20261012074226-11787e4-dirty`: 90 assets + `index.html`; rollback copy stored |
| Worker self-test in Lambda | **NOT RUN**: season processing is disabled at the user's request. `python scripts/deploy_hosting.py --selftest` is ready. |
| Live season job (2024) | **NOT RUN**, at the user's request ("don't process the 2024 data right now") |

### Validation warnings (2025, expected)

* **Tyre stint integrity:** 19 stints have an unknown compound. These are the Miami laps 1–24 source gap, kept and flagged.
* **Sprint results:** the 2025 calendar records no event formats and sprint results were not ingested, so standings use Grand Prix points only.

## 4. Live verification (public URL)

All results are **LIVE**, measured from India against us-east-1. Size is bytes as transferred, gzip where applicable.

| Request | Result |
|---|---|
| `GET /`, `/races`, `/index.html` | 200 `text/html` (SPA fallback works) |
| `GET /assets/index-*.js` | 200, `content-encoding: gzip`, `cache-control: public, max-age=31536000, immutable`, HSTS, `x-frame-options: DENY`, nosniff |
| `GET /data/v1/2025/{summary,standings,progression,races,validation,datasets}.json` | 200 each (~1 s; first request ~3 s cold start) |
| `GET /data/v1/2025/races/monaco/{results,stints,pit-stops}.json`, `laps/LEC.json` | 200 |
| `GET /data/v1/2025/telemetry/monaco/drivers.json`, then a trace | 200; ALB lap 74: 567 points, 74.597 s, 288 km/h |
| `GET /data/v1/2025/datasets/pit_stops/miami.json` | 200 |
| `GET /data/v1/2024/summary.json` | **404** (not published; the UI shows "Not published for this season") |
| `GET /releases/x/index.html` | **404** (private release copies not reachable) |
| `GET /api/health` | 200, mode `hosted`, account masked `1234****9012` |
| `GET /api/seasons` | 200; 2025 AVAILABLE 24/24, protected, validation 9/2/0; 2018–2024 NOT_PROCESSED |
| `GET /api/pipeline/status` | 200; 24 datasets, all SUCCEEDED (job items excluded) |
| `GET /api/pipeline/operations` | 200; ETL function, DLQ, alarms and the worker section |
| `POST /api/jobs` (no token) | **503 `jobs_disabled`**: compute cannot be started |
| Numbers vs the verified baseline | NOR 394, VER 389, PIA 381; constructors' leader McLaren; same as the reference warehouse (Grand Prix points) |

Browser walkthrough and screenshots: **NOT RUN**. The Claude-in-Chrome extension was not connected in this session. Every request the pages make was verified over HTTPS instead, and the UI is covered by the vitest suite.

## 5. Not verified, and why

| Item | Why | How to verify |
|---|---|---|
| CloudFront mode live | account verification pending with AWS Support | after verification: `edge_mode = "cloudfront"`, then `deploy_hosting.py`, then `deploy_site.py` |
| Season worker in Lambda (FastF1 import, 2024 job) | the user postponed processing | set `jobs.submission_enabled = true`, then `deploy_hosting.py` (writes `.apex/operator-token.txt`), `--selftest`, then Seasons → Process 2024 |
| Alarm notifications for the new alarms | no threshold breach occurred | — |
| Kill switch | not executed, to keep the site up | `python scripts/site_kill_switch.py --status` is read-only |
