# Security

Every control below marked **verified** is checked by `scripts/validate_live.py` against the live account. The latest report is [`evidence/live-validation.md`](evidence/live-validation.md): 43 passed, 0 failed.

## 1. Identity and access (least privilege)

The Lambda execution role (`EtlRole` in `infra/cloudformation/app.yaml`) has only these permissions:

| Permission | Scope | Why |
|---|---|---|
| `s3:GetObject` | `raw/*` | read inputs |
| `s3:GetObject`, `s3:PutObject` | `processed/*`, `curated/*` | write outputs, check existing checksums |
| `s3:ListBucket` | the project bucket | so a missing object returns 404 instead of 403 |
| `dynamodb:GetItem`, `PutItem`, `UpdateItem` | the status table only | idempotency claims and status |
| `logs:CreateLogStream`, `PutLogEvents` | its own log group | logging |
| `sqs:SendMessage` | its own DLQ | on-failure destination |
| `ec2:*NetworkInterface*` (5 actions) | `*` | required for a Lambda in a VPC; EC2 offers no resource-level scoping for these |

Verified with the IAM policy simulator. The role is **allowed** to read `raw/`, write `curated/`, update the table and send to the DLQ. It is **denied**:

* writing `raw/`, which rules out recursion and protects inputs;
* deleting objects;
* changing the bucket policy;
* reading other buckets;
* scanning or deleting the table;
* creating IAM users.

Other identity controls:

* The trust policy restricts `sts:AssumeRole` to `lambda.amazonaws.com` with `aws:SourceAccount` set to this account, which prevents confused-deputy use.
* Lambda can be invoked by S3 only from this bucket and account (`SourceArn` + `SourceAccount`).
* The deploying identity is an IAM user in an administrators group. Recommendation: use IAM Identity Center or SSO with short-lived credentials, and keep admin rights for deployment only. **Not changed by this project**, because it's the account owner's decision.

## 2. Data protection

| Control | Implementation | Status |
|---|---|---|
| Encryption at rest, S3 | SSE-S3 (AES-256) default encryption | verified |
| Encryption at rest, DynamoDB | AWS-owned key (default) | verified |
| Encryption at rest, SQS | SQS-managed SSE | deployed |
| Encryption in transit | bucket policy denies `aws:SecureTransport = false` and TLS < 1.2; all SDK calls use HTTPS | verified (policy present) |
| Integrity | SHA-256 per object (S3 additional checksum + metadata); manifest checksums verified before processing | tested (checksum-mismatch test) |
| Public access | all four Block Public Access settings on; ACLs disabled (`BucketOwnerEnforced`); anonymous GET returns **HTTP 403** | verified live |
| Versioning | enabled; noncurrent versions expire after 30 days | verified |
| SNS topic | not KMS-encrypted (see below) | documented trade-off |

Why SSE-S3 rather than SSE-KMS: KMS adds per-request charges, and a customer-managed key costs $1/month. For public motorsport data, SSE-S3 meets the requirement at zero cost.

Why the SNS topic isn't encrypted: CloudWatch alarms can't publish to a topic encrypted with the AWS-managed key, and a customer-managed key costs $1/month. Messages carry only alarm metadata.

## 3. Network

The Lambda runs in private subnets. The VPC has no internet gateway, no NAT and no default route, and the security group allows no inbound traffic. The S3 and DynamoDB gateway endpoints carry **endpoint policies limited to this project's bucket and table**, so code inside the VPC can't move data to another bucket. All verified live; see [architecture.md §6](architecture.md#6-networking).

## 4. Secrets and configuration

* **No secrets exist in this project.** AWS credentials live in the AWS CLI's own store (`~/.aws/`) and are never read, printed or copied by the code.
* The Lambda environment holds only resource names. Live validation checks that no variable name looks like a secret.
* The alert email address is read from an existing AWS Budgets subscriber at deploy time. It is passed to CloudFormation as a parameter and **never written to source control or logs**.
* `config/project.toml` holds only names and limits. `.env` is git-ignored and `.env.example` contains no values.
* Account IDs are masked (`1234****9012`) in all evidence files written by the scripts.
* `.gitignore` excludes `.venv/`, `.env*`, generated data (`local_lake/`, `data_cache/`, `dist/`, `build/`) and zip files.
* The production reference database would use `ManageMasterUserPassword: true`, which keeps the password in Secrets Manager rather than the template.

## 5. Bounded execution (abuse and cost safety)

| Bound | Value |
|---|---|
| Lambda timeout / memory | 60 s / 256 MB |
| Async retries / max event age | 2 / 1 hour, then the DLQ |
| Raw file size limit | 20 MB (rejected before processing) |
| Row-count bounds | laps 20–5,000; results 10–30; weather 1–2,000 |
| Concurrency | the account limit is 10 (new account). Reserved concurrency can't be set at this limit, so it's documented rather than configured |
| Telemetry processing | DuckDB `memory_limit = 1GB`, 60 MB per-file limit |
| Infrastructure | cost guard refuses non-allowlisted resource types |

## 6. Threats considered

| Threat | Mitigation |
|---|---|
| Malformed or malicious CSV | strict parsing and contracts; rejected inputs never reach curated; no `eval` or dynamic SQL from data |
| Recursive S3 → Lambda loop | prefix/suffix filter, handler key guard, and an IAM role that can't write `raw/` |
| Replayed or duplicate events | fingerprinted claims in DynamoDB |
| Stale run overwriting newer data | ownership check before publish; conditional status updates |
| Accidental public exposure | Block Public Access, no ACLs, TLS-only policy, anonymous-access check |
| Path traversal in local storage | `LocalStorage` refuses keys resolving outside its root |
| Credential leakage | no secrets in code, config, environment or logs; masked account IDs |
| Destructive cleanup | dry-run default, exact-bucket confirmation, name-scoped deletion only |

## 7. Hosted APEX and season processing (added 2026-10-12)

Template: `infra/cloudformation/hosting.yaml`. Static checks: `tests/test_infra.py`. Behaviour: `tests/test_hosted_api.py`, `tests/test_jobs.py`, `tests/test_season_worker.py`.

### 7.1 Exposure

| Surface | Who can reach it | Control |
|---|---|---|
| `https://<id>.cloudfront.net` | anyone | HTTPS only (HTTP is redirected); TLS 1.2+ to origins; security headers (HSTS 1 y, CSP `default-src 'self'`, `frame-ancestors 'none'`, nosniff, strict referrer) |
| Site bucket | **CloudFront only** | Block Public Access on; bucket policy allows `s3:GetObject` (and `ListBucket` for honest 404s) to `cloudfront.amazonaws.com` **only with `AWS:SourceArn` = this distribution**; TLS-only deny |
| Data-lake bucket | unchanged: **never** a CloudFront origin | raw inputs, processed laps and curated CSVs are not reachable from the internet |
| API function URL | **CloudFront only** | `AuthType: AWS_IAM`; CloudFront signs with origin access control (SigV4); the Lambda permissions name the distribution ARN. A direct unsigned call is rejected (verified live, [validation-report.md](validation-report.md)). |
| Edge router (CloudFront Function) | every request | allow-lists `/api/<known routes>`, `/data/v1/<year>/<safe path>.json`, `/assets/*`; only GET/HEAD (+POST for `/api`); URIs at most 200 characters; everything else is answered at the edge |

Only these are published: the frontend build and **deliberately derived** JSON (summaries, per-race tables, one lap trace per driver). No raw files, no credentials, no account IDs (masked in every response), no Lambda environment.

### 7.2 Who can start compute

* `POST /api/jobs` and `POST /api/jobs/<id>/retry` require the **operator token** in `X-Apex-Operator-Token`. This is a custom header, because the CloudFront origin-access signature uses `Authorization`.
* The function stores only the SHA-256 of the token (a NoEcho stack parameter) and compares in constant time (`hmac.compare_digest`). An empty hash disables submission entirely (503 `jobs_disabled`).
* The token is a 256-bit random value (`secrets.token_urlsafe(32)`), written only to `.apex/operator-token.txt` (git-ignored) and kept by the browser in `sessionStorage` for one tab session.
* Even with the token: one active job, 3 per UTC day, seasons 2018 to 2025 only, 2025 refused, 2 workers, 600 s per invocation, 90-minute job lease.
* **No user input becomes code, a command or a path.** The body is at most 2 KB of JSON with three typed fields (`season: int`, `reprocess: bool`, `include_telemetry: bool`); unknown fields are rejected. Workers take the season from the job record, races from the season's own calendar, and build every S3 key in `etl/lake.py`. Message types other than plan/race/finalize are ignored.

Limitation: a shared operator token suits a single-operator demo, not multiple users. The production path is Cognito sign-in with per-user authorisation ([hosting-architecture.md](hosting-architecture.md) section 8).

### 7.3 New roles (least privilege)

| Role | Allowed | Notably not allowed |
|---|---|---|
| `ApiRole` | job/season/lock/quota items only (`dynamodb:LeadingKeys` condition); `Scan` for status lists; `sqs:SendMessage` to the job queue; enable **only the worker's** event-source mapping (`lambda:FunctionArn` condition); read-only describe of the ETL and worker functions, queues and topic subscriptions; CloudWatch reads | any S3 access; writing race-run items; invoking functions |
| `WorkerRole` | read the lake; write `raw/*` (as the operator ingest script does); write **only** worker-owned outputs (`driving_style`, `session_results`, `telemetry_laps`, calendar and validation files); **explicit Deny on `raw/2025/*`, `processed/2025/*`, `curated/2025/*`**; job items via `LeadingKeys`; invoke the ETL function; consume and produce on its own queue; toggle its own trigger; publish `data/v1/*` to the site bucket | writing the ETL-owned curated datasets; deleting anything; any other bucket, table, function or queue |
| `EtlRole` | **unchanged**: still cannot write `raw/`, so the recursion guard holds | none |

The worker can write `raw/`, but S3 events never trigger it: its only trigger is the SQS queue, which only the API and the worker can write to. So no loop exists.

### 7.4 Threats added by hosting

| Threat | Mitigation |
|---|---|
| Anonymous user triggers unlimited compute | token + lock + daily quota + concurrency cap + runtime limits; refused requests never enable the worker trigger (tested) |
| Token brute force | 256-bit token, constant-time compare. Limitation: no lockout without WAF |
| Path traversal or injection through the URL | edge allow-list; frontend resolver regexes; API regexes; S3 keys built server-side |
| Overwriting the verified 2025 baseline | API refuses (409); IAM Deny in the worker role; a failed reprocess never downgrades a season's registry status |
| Data exposure through the site bucket | separate bucket; only derived JSON published; the lake is never an origin |
| Credit exhaustion by a request flood | [cost-report.md](cost-report.md) section 7.4: edge caching, alarm, kill switch. Residual risk: no automatic stop |
| Clickjacking, MIME sniffing, protocol downgrade | response-headers policy (frame DENY, nosniff, HSTS) |
