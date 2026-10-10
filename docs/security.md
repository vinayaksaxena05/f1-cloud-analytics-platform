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
