# Deployment Evidence Log

Appended automatically by the scripts in `scripts/`. Account IDs are masked. Entries are never edited after the fact.

## 2026-10-10 20:05:25 UTC - preflight (PASS)

```text
[PASS] identity: account 1234****9012, principal user/<iam-user>
[PASS] region: us-east-1
[PASS] account plan: FREE / ACTIVE, credits 179.74 USD, plan ends in 139 days (Free plan accounts close at expiry unless upgraded)
[PASS] lambda limits: concurrency 10 (reserved concurrency not possible below 100; bounded by account limit), max zipped code 50 MB
[PASS] cost guard storage: 3 resources, all on the zero-cost allowlist
[PASS] template storage: valid
[PASS] cost guard network: 9 resources, all on the zero-cost allowlist
[PASS] template network: valid
[PASS] cost guard app: 11 resources, all on the zero-cost allowlist
[PASS] template app: valid
[PASS] alarm budget: 3 alarms after deploy in us-east-1 (free tier 10)
[PASS] stack f1cap-storage: not deployed
[PASS] stack f1cap-network: not deployed
[PASS] stack f1cap-app: not deployed
[PASS] bucket name: available
[PASS] dynamodb table: available
[PASS] lambda function: available
[PASS] sqs queue: available
[PASS] log group: available
[PASS] sns topic: available
```

## 2026-10-10 20:13:21 UTC - deploy

```text
command: python scripts/deploy.py --skip-preflight
f1cap-storage: no changes
f1cap-network: no changes
lambda package: 27837 bytes, key artifacts/lambda/f1cap-race-etl-f402d8427239cdfd.zip
alert email: configured from budget subscriber (redacted)
f1cap-app: Add AlertsEmailSubscription (AWS::SNS::Subscription)
f1cap-app: Add AlertsTopic (AWS::SNS::Topic)
f1cap-app: Add DeadLetterAlarm (AWS::CloudWatch::Alarm)
f1cap-app: Add EtlAsyncInvokeConfig (AWS::Lambda::EventInvokeConfig)
f1cap-app: Add EtlDeadLetterQueue (AWS::SQS::Queue)
f1cap-app: Add EtlErrorsAlarm (AWS::CloudWatch::Alarm)
f1cap-app: Add EtlFunction (AWS::Lambda::Function)
f1cap-app: Add EtlLogGroup (AWS::Logs::LogGroup)
f1cap-app: Add EtlRole (AWS::IAM::Role)
f1cap-app: Add RejectedDatasetsAlarm (AWS::CloudWatch::Alarm)
f1cap-app: Add S3InvokePermission (AWS::Lambda::Permission)
bucket notification: configured (raw/ + _manifest.json -> ETL Lambda)
budget f1cap-credit-usage: created (gross spend incl. credit-covered, alert > USD 0.10)
```

## 2026-10-10 20:13:42 UTC - deploy attempt 1 (FAILED, recovered)

```text
command: python scripts/deploy.py --skip-preflight (preflight had passed separately just before)
result: f1cap-storage and f1cap-network stacks created; Lambda package 093b0e3fd46b34fe uploaded;
        then botocore ConnectionClosedError on cloudformation:DescribeStacks before the app stack.
cause: transient network failure; scripts had SDK retries disabled (shared ETL client config).
fix: etl/aws.py enable_sdk_retries() for scripts; re-ran deploy (idempotent) -> succeeded, see the "deploy" entry above (logged out of order).
side effect: one superseded Lambda artifact (~28 KB) remains under artifacts/lambda/.
```

## 2026-10-10 20:20:24 UTC - smoke test (PASS)

```text
command: python scripts/smoke_test.py 
ingest abu_dhabi: unchanged, 0 object(s) written
status 2025/abu_dhabi: SUCCEEDED after 4s (attempts=1, rows_in=1330, duration_ms=1229)
curated race_results: OK
curated driver_race_pace: OK
curated tyre_stints: OK
curated pit_stops: OK
curated race_conditions: OK
duplicate invoke: SKIPPED / duplicate -> OK
SMOKE TEST PASS
```

## 2026-10-10 20:20:53 UTC - note: interrupted smoke-test run (reconstructed from S3/DynamoDB timestamps)

```text
A first run of "python scripts/smoke_test.py --malformed" was interrupted by the user mid-execution and wrote no log entry.
Reconstructed from S3 LastModified and the DynamoDB item:
  20:14:02-20:14:09 UTC raw/2025/abu_dhabi/{laps,results,weather}.csv then _manifest.json uploaded
  20:14:11 UTC Lambda claimed 2025/abu_dhabi (attempts=1)
  20:14:13 UTC processed/ and curated/ outputs written; status SUCCEEDED, Lambda duration_ms=1229
  => end-to-end latency manifest upload -> curated outputs ~4 s (includes VPC cold start)
The --malformed step never started (no zz_smoke_malformed objects exist).
The later smoke-test PASS entry therefore found ingest unchanged and the status already SUCCEEDED from this run.
```

## 2026-10-10 20:22:28 UTC - smoke test (PASS)

```text
command: python scripts/smoke_test.py --malformed --cleanup
ingest abu_dhabi: unchanged, 0 object(s) written
status 2025/abu_dhabi: SUCCEEDED after 4s (attempts=1, rows_in=1330, duration_ms=1229)
curated race_results: OK
curated driver_race_pace: OK
curated tyre_stints: OK
curated pit_stops: OK
curated race_conditions: OK
duplicate invoke: SKIPPED / duplicate -> OK
malformed dataset: status REJECTED, curated outputs 0, rejection reports 1 -> OK
cleanup: deleted 5 test object(s) and the test status item
SMOKE TEST PASS
```

## 2026-10-10 20:24:01 UTC - live validation (1 failed)

```text
PASS S3/default encryption
PASS S3/block public access
PASS S3/ACLs disabled
PASS S3/versioning
PASS S3/noncurrent version expiry
PASS S3/TLS-only bucket policy
PASS S3/event notification
PASS S3/anonymous read denied
PASS DynamoDB/billing mode
PASS DynamoDB/capacity within free tier
PASS DynamoDB/encryption at rest (no KMS fees)
PASS DynamoDB/deletion protection
PASS DynamoDB/PITR off (billed feature)
PASS DynamoDB/no auto scaling (would add alarms)
PASS Lambda/runtime/arch
PASS Lambda/memory/timeout
PASS Lambda/package size
PASS Lambda/private subnets in 2 AZs
PASS Lambda/async retries + DLQ
PASS Lambda/no secrets in environment
PASS Tagging/project tags on Lambda
PASS Logs/retention
PASS IAM/s3:GetObject on arn:aws:s3:::f1cap-datalake-<acct>-us-east-1/raw/2025/x/laps.csv
PASS IAM/s3:PutObject on arn:aws:s3:::f1cap-datalake-<acct>-us-east-1/raw/2025/x/laps.csv
PASS IAM/s3:PutObject on arn:aws:s3:::f1cap-datalake-<acct>-us-east-1/curated/2025/x/data.csv
PASS IAM/s3:DeleteObject on arn:aws:s3:::f1cap-datalake-<acct>-us-east-1/curated/2025/x/data.csv
PASS IAM/s3:GetObject on arn:aws:s3:::some-other-bucket/x
PASS IAM/s3:PutBucketPolicy on arn:aws:s3:::f1cap-datalake-<acct>-us-east-1
PASS IAM/dynamodb:UpdateItem on arn:aws:dynamodb:us-east-1:<acct>:table/f1cap-pipeline-runs
PASS IAM/dynamodb:Scan on arn:aws:dynamodb:us-east-1:<acct>:table/f1cap-pipeline-runs
PASS IAM/dynamodb:DeleteTable on arn:aws:dynamodb:us-east-1:<acct>:table/f1cap-pipeline-runs
PASS IAM/sqs:SendMessage on arn:aws:sqs:us-east-1:<acct>:f1cap-race-etl-dlq
PASS IAM/iam:CreateUser on *
PASS Network/no internet gateway
PASS Network/no NAT gateway
PASS Network/gateway endpoints only
PASS Network/no default route to internet
PASS Network/no Elastic IPs (public IPv4 is billed)
PASS Monitoring/alarms wired to SNS
PASS Monitoring/alarm count within free tier
PASS Monitoring/custom metrics within free tier
FAIL Monitoring/email subscription confirmed
PASS Cost/credit-usage budget
full report: docs/evidence/live-validation.md
```
