# Hosting Architecture: APEX on AWS

APEX now runs entirely on AWS. A browser loads it from a CloudFront URL, reads published analytics, and can request processing of additional seasons. Nothing runs on a laptop. The original local runtime (`scripts/run-apex.ps1`) still works unchanged for development.

| Component | Status (2026-10-12) |
|---|---|
| **Interim edge mode (`EdgeMode=lambda-url`)**: public HTTPS Lambda function URL serving the site from the private site bucket, with security headers | **DEPLOYED + TESTED (live)** |
| Private site bucket, hosted API (seasons, jobs, pipeline status) | **DEPLOYED + TESTED (live)** |
| Static analytics publishing (`data/v1/2025/`, incl. fastest-lap traces) | **DEPLOYED + TESTED (live)** |
| CloudFront distribution, OAC, router function, response-headers policy (`EdgeMode=cloudfront`) | **IMPLEMENTED + TESTED (static) / BLOCKED live**: account needs AWS Support verification for CloudFront |
| Season worker (Lambda + SQS) | **DEPLOYED, disabled**: `jobs.submission_enabled = false`, so no token is deployed and `POST /api/jobs` returns 503. No live season job was run, at the user's request. |
| Multi-AZ load-balanced application tier | **REFERENCE ONLY**: `infra/reference/production-ha.yaml`, section 8 |

## 0. Why the live site currently runs in interim mode

The first deployment failed at the CloudFront distribution with:

> Access denied for operation 'AWS::CloudFront::Distribution': Your account must be verified before you can add new CloudFront resources. To verify your account, please contact AWS Support … (request 0b6b1d0e-2bcc-4897-9c52-fb43f6ca288b)

This gate applies to new accounts. CloudFormation rolled back cleanly; the failed stack record and the empty site bucket were then deleted (see [evidence-log.md](evidence-log.md)).

At the user's choice, the same stack was redeployed with `EdgeMode=lambda-url`:

* The API function's URL is **public (`AuthType NONE`)**. The `lambda:InvokeFunction` permission is restricted with `InvokedViaFunctionUrl`, so the Lambda Invoke API stays closed.
* For non-`/api` paths, the function serves only allow-listed objects from the private site bucket:
  * `index.html`, `assets/*` and `data/v1/<year>/*.json`;
  * the SPA fallback for extension-less paths.
* It adds the same security headers the CloudFront policy would: HSTS, CSP, `X-Frame-Options: DENY`, nosniff and Referrer-Policy.
* Text responses are gzip-compressed, and `If-None-Match` returns 304.

**Differences from the target design, while interim:**

* There is no edge cache, so every request is one Lambda invocation (always-free 1M/month). Browsers cache assets for a year (`immutable`) and data for 5 minutes.
* There is no edge filtering. The function applies the same allow-list itself, after being invoked.
* The flood alarm is `f1cap-apex-api-invocations-daily` (> 200,000 invocations/day), not the CloudFront request alarm.
* The kill switch throttles the function to zero reserved concurrency (HTTP 429, immediate).

**Switching to CloudFront after verification** is one setting and one command:

1. Set `edge_mode = "cloudfront"` in `config/project.toml`.
2. Run `python scripts/deploy_hosting.py`.

The site bucket, published data and API are reused. The function URL becomes `AWS_IAM` behind CloudFront OAC, and `deploy_site.py` invalidates as usual. The public URL then changes to the CloudFront domain.

## 1. Diagram

```text
                                   Browser (anywhere)
                                          │ HTTPS only (HTTP → 301 → HTTPS), HTTP/2 + HTTP/3
                                          ▼
                        CloudFront  https://<id>.cloudfront.net   (PriceClass_200, always-free tier)
                        ├─ viewer-request CloudFront Function "f1cap-apex-router"
                        │     · SPA fallback (paths without '.' → /index.html)
                        │     · allow-lists /api/*, /data/v1/*, /assets/*  → anything else 404 at the edge
                        │     · method checks (only GET/HEAD for static, +POST for /api)
                        ├─ response-headers policy: HSTS, CSP, X-Frame-Options DENY, nosniff, Referrer-Policy
                        │
       ┌────────────────┼──────────────────────────────┬──────────────────────────────────────────┐
       │ default (/*)   │ /data/*                      │ /api/*                                   │
       ▼                ▼                              ▼                                          │
  S3 site bucket (private, OAC)                Lambda function URL (AuthType AWS_IAM, OAC SigV4)  │
  f1cap-site-<acct>-us-east-1                  f1cap-apex-api (python3.13 arm64, 256 MB, 15 s)    │
  ├─ index.html (no-cache)                     ├─ GET  /api/health                                │
  ├─ assets/* (hashed, immutable 1 y)          ├─ GET  /api/seasons        (registry + recovery)  │
  ├─ releases/<id>/index.html (rollback)       ├─ GET  /api/jobs[?season] /api/jobs/<id>          │
  └─ data/v1/<season>/*.json (5 min cache) ◄─┐ ├─ POST /api/jobs           (operator token)       │
                                              │ ├─ POST /api/jobs/<id>/retry (operator token)      │
                                              │ ├─ GET  /api/pipeline/status · /api/pipeline/operations
                                              │ └─ reads/writes job items in the EXISTING table    │
                                              │          │ SendMessage + enable trigger            │
                                              │          ▼                                         │
                                              │   SQS f1cap-season-jobs ── 3 receives ──► f1cap-season-jobs-dlq
                                              │          │ event-source mapping (max concurrency 2, enabled only during a job)
                                              │          ▼
                                              │   Lambda f1cap-season-worker (2 GB, 600 s, no VPC → internet egress)
                                              │   FastF1 ─► validate ─► S3 raw/<season>/<race>/ + _manifest.json
                                              │                                │ S3 event (existing notification)
                                              │                                ▼
                                              │                existing ETL Lambda f1cap-race-etl (UNCHANGED)
                                              │                                ▼
                                              │                processed/<season>/ + curated/<season>/
                                              └── publish (validate season, render JSON) ◄──┘
```

The existing private data-lake bucket is **not** a CloudFront origin. Only the separate site bucket is, and it holds only:

* the frontend build;
* deliberately published derived JSON.

Raw inputs, processed laps and curated CSVs stay private.

## 2. Why this design (alternatives evaluated)

| Option | Verdict | Reason |
|---|---|---|
| **S3 (private) + CloudFront with OAC, pay-as-you-go** | **chosen** | Always-free allowance of 1 TB transfer, 10M requests and 2M CloudFront Function invocations per month. OAC keeps the bucket private. HTTPS on the default domain needs no certificate. |
| CloudFront flat-rate "Free" plan ($0, includes WAF rate limiting) | not available | The plan documentation says accounts *using AWS Free Tier* are not eligible. |
| S3 static website hosting (public bucket) | rejected | Requires a public bucket and serves HTTP only; the work order requires private origins. |
| AWS Amplify Hosting | rejected | Not in the always-free set on this account; build minutes and hosting are billed or credit-funded. |
| **API: Lambda function URL behind CloudFront (OAC)** | **chosen** | Lambda always-free; the URL itself is free; AWS_IAM auth means only CloudFront can call it; same origin as the site (no CORS). |
| API Gateway HTTP/REST API | rejected | On the Free plan, API Gateway is not an always-free service for this account (it would draw credits per request). It adds nothing the function URL + CloudFront path doesn't provide here. |
| Run the existing FastAPI app in Lambda for every read | rejected | Every anonymous page view would run DuckDB in Lambda. Static publishing makes reads compute-free, bounded and cacheable, and anonymous traffic can never consume compute. |
| AWS WAF rate-based rules | not deployed | A web ACL costs $5/month plus $1 per rule on pay-as-you-go. Mitigations used instead are in section 5. |

## 3. Static read API (published analytics)

`app/publish.py` renders every read endpoint of the local APEX API with the **same** `AnalyticsService` code (`app/apex_api/service.py`). A test compares local API responses with the published files (`tests/test_publish_and_validation.py::test_published_files_match_the_local_api`).

| Route the frontend requests | Hosted file |
|---|---|
| `/season/<s>/{summary,standings,progression,pace,tyres,driving-style}` | `/data/v1/<s>/<name>.json` |
| `/races?season=<s>` | `/data/v1/<s>/races.json` |
| `/races/<race>/{results,pace,stints,pit-stops,weather,driving-style}` | `/data/v1/<s>/races/<race>/<kind>.json` |
| `/races/<race>/laps?driver=<D>` | `/data/v1/<s>/races/<race>/laps/<D>.json` (paged in the browser) |
| `/telemetry/<race>/drivers` | `/data/v1/<s>/telemetry/<race>/drivers.json` (lists the published laps) |
| `/telemetry/<race>/<D>/laps/<n>` | `/data/v1/<s>/telemetry/<race>/<D>/<n>.json` |
| `/datasets` (search done in the browser) | `/data/v1/<s>/datasets.json` |
| `/datasets/<name>/preview?race_id=<r>` | `/data/v1/<s>/datasets/<name>/<r>.json` (paged and filtered in the browser) |
| validation report | `/data/v1/<s>/validation.json` |

Bounds are enforced by construction: one file is at most one race, or one driver in one race. The largest is a race's lap table, about 300 KB uncompressed and much less with CloudFront compression. `frontend/src/api/hosted.ts` maps each path; inputs are validated by regex before a URL is built, and anything unrecognised goes to `/api`, where the router function returns 404.

### Telemetry delivery

The 5.7 GB telemetry is **not** uploaded. What is published is one representative lap per driver per race:

* the fastest timed lap that is not lap 1, not an in-lap or out-lap, and not deleted;
* downsampled to at most 900 points, about 60 KB of JSON, served compressed.

| Season | Source of the traces |
|---|---|
| 2025 | Cut locally from the reference dataset by `scripts/publish_site.py --telemetry-source …` with the same DuckDB slicing the local API uses (`etl.telemetry.lap_trace`). |
| 2024+ | Produced in the cloud by the worker from FastF1 car + position data. Each race's ~100 MB download is discarded after use; only driving-style aggregates and the traces are kept. |

The Telemetry Lab in hosted mode offers only published laps. Other laps are disabled in the selector, and the page says so.

## 4. Frontend deployment, caching and rollback

`scripts/deploy_site.py` builds with `VITE_APEX_HOSTED=1` and then releases:

1. Hashed `assets/*` are uploaded with `Cache-Control: public, max-age=31536000, immutable` and are never deleted.
2. `releases/<UTC timestamp>-<git sha>/index.html` is stored.
3. `index.html` is replaced, with `no-cache`.
4. `/index.html` and `/` are invalidated (well inside the 1,000 free invalidation paths per month).
5. `releases/history.json` is appended.

| Object | Cache-Control | CloudFront TTL |
|---|---|---|
| `assets/*` | immutable, 1 year | honoured (CachingOptimized) |
| `index.html` | no-cache | revalidated on every load |
| `data/v1/**` | `public, max-age=300` | 5 min. A finished job's new data is visible within 5 minutes; no invalidation is needed. |
| `/api/*` | `no-store` (jobs, seasons) · `max-age=10–15` (health, pipeline) | custom policy, max 60 s, query strings in the cache key |

**Rollback:**

```bash
python scripts/deploy_site.py --list
python scripts/deploy_site.py --rollback <release-id>
```

Rollback re-points `index.html` to an earlier release; the old assets still exist. The site bucket is also versioned, with noncurrent versions kept for 30 days.

**SPA routing:** the router function rewrites extension-less paths to `/index.html` at the edge, so `/races` and `/seasons` deep links work. API 404s are not masked by a blanket error-page rewrite.

## 5. Abuse and cost controls for a public URL

* **Reads are static.** Floods of reads hit CloudFront's cache, not Lambda or DynamoDB. The data cache key excludes query strings, so cache-busting parameters do not reach S3.
* **The edge rejects junk.** Unknown paths, methods and over-long URIs are answered by the router function and never reach an origin (2M function invocations/month free, then $0.10 per million).
* **Dynamic GETs are cached for 10–15 s at the edge.** A request flood on `/api/pipeline/*` reaches Lambda at most a few times a minute per edge location.
* **Compute requires the operator token**, plus:
  * one active job;
  * 3 jobs per UTC day;
  * an allow-listed season range;
  * a 2-worker cap;
  * a 90-minute job lease.
* **An alarm on CloudFront daily requests** (> 200,000/day) emails the existing SNS topic.
* **A kill switch, `scripts/site_kill_switch.py --disable`**, disables the distribution and the worker trigger within minutes.
* Account-level Lambda concurrency is 10 (a new-account limit). Reserved concurrency cannot be set below the 10-unreserved minimum. The worker uses at most 2; the API uses short (< 1 s) invocations.

**Residual risk:** a large, sustained, cache-busting flood above 10M requests/month would bill CloudFront requests against the Free-plan credits at $0.01 per 10,000. Credits are not out-of-pocket, but if they run out the account closes. The alarm plus kill switch is the mitigation; WAF rate limiting is the production fix, at $6+/month (section 8).

## 6. Deploy, verify, clean up

```bash
python scripts/preflight.py                          # read-only, includes the hosting template
python scripts/deploy_hosting.py --plan              # read-only change-set plan
python scripts/deploy_hosting.py                      # typed DEPLOY confirmation; writes .apex/operator-token.txt
python scripts/deploy_hosting.py --selftest           # worker imports FastF1/DuckDB in Lambda
python scripts/publish_site.py --season 2025 --telemetry-source ../formula1-data-analysis/data/raw
python scripts/deploy_site.py
```

Cleanup, in order:

1. `python scripts/site_kill_switch.py --disable`
2. Empty the site bucket (versions included).
3. `aws cloudformation delete-stack --stack-name f1cap-hosting`. The site bucket has `DeletionPolicy: Retain`; delete it afterwards with `aws s3 rb`.

The data lake and the three original stacks are unaffected. `scripts/cleanup.py` still covers those.

## 7. Configuration

All names and limits are in `config/project.toml`, sections `[hosting]`, `[seasons]` and `[jobs]`. The stack receives only the SHA-256 of the operator token, as a NoEcho parameter. The token itself exists only in `.apex/operator-token.txt` (git-ignored) and in the operator's browser tab session. Rotate it with `deploy_hosting.py --rotate-token`.

## 8. Production reference: multi-AZ availability and load balancing (not deployed)

The deployed design is already multi-AZ and regional by construction:

* CloudFront is global;
* S3, Lambda, SQS and DynamoDB are regional services spread across AZs.

There is no server to fail over. If APEX had to run server-rendered or stateful application code, the reference design is `infra/reference/production-ha.yaml`:

* ALB across 2 AZs;
* Auto Scaling group of t4g.small, min 2;
* NAT gateway per AZ;
* optional Multi-AZ RDS.

It costs **≈ $128–156/month** (docs/cost-report.md section 5a) and stays refused by the cost guard. For this product, the production upgrades worth paying for, in order, would be:

1. AWS WAF with a rate-based rule on `/api/*` and `/data/*` (~$6/month).
2. A custom domain with an ACM certificate (the certificate is free; Route 53 is $0.50/month).
3. Cognito user pool sign-in instead of a shared operator token.
4. A second Region for the site bucket with CloudFront origin failover.
