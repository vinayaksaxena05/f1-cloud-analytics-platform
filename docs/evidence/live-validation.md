# Live Validation Report

_Generated 2026-10-10 20:49 UTC by `scripts/validate_live.py` against region `us-east-1`. Account ID masked. Re-run the script to refresh._

**Result: 43 passed, 0 failed.**

| Area | Check | Result | Detail |
|---|---|---|---|
| S3 | default encryption | PASS | SSE algorithm AES256 |
| S3 | block public access | PASS | {'BlockPublicAcls': True, 'IgnorePublicAcls': True, 'BlockPublicPolicy': True, 'RestrictPublicBuckets': True} |
| S3 | ACLs disabled | PASS | BucketOwnerEnforced |
| S3 | versioning | PASS | Enabled |
| S3 | noncurrent version expiry | PASS | 30 days |
| S3 | TLS-only bucket policy | PASS | denies non-TLS and TLS < 1.2 |
| S3 | event notification | PASS | raw/ + _manifest.json -> ETL Lambda only |
| S3 | anonymous read denied | PASS | anonymous GET -> HTTP 403 |
| S3 | current objects | INFO | 290 objects, 11824 KiB |
| DynamoDB | billing mode | PASS | PROVISIONED |
| DynamoDB | capacity within free tier | PASS | 2 RCU / 2 WCU (free tier 25/25) |
| DynamoDB | encryption at rest (no KMS fees) | PASS | AWS_OWNED_KEY (default) |
| DynamoDB | deletion protection | PASS | True |
| DynamoDB | PITR off (billed feature) | PASS | DISABLED |
| DynamoDB | no auto scaling (would add alarms) | PASS | 0 scalable targets |
| Lambda | runtime/arch | PASS | python3.13 ['arm64'] |
| Lambda | memory/timeout | PASS | 256 MB / 60 s |
| Lambda | package size | PASS | 27837 bytes |
| Lambda | private subnets in 2 AZs | PASS | us-east-1a, us-east-1b |
| Lambda | async retries + DLQ | PASS | retries=2, max age 3600s, on-failure -> SQS |
| Lambda | no secrets in environment | PASS | variables: ['DATA_BUCKET', 'LEASE_S', 'LOG_LEVEL', 'MAX_RAW_MB', 'STATUS_TABLE'] |
| Tagging | project tags on Lambda | PASS | Project=f1-cloud-analytics-platform, CostCenter=college-project |
| Logs | retention | PASS | /aws/lambda/f1cap-race-etl: 14 days |
| IAM | s3:GetObject on arn:aws:s3:::f1cap-datalake-<acct>-us-east-1/raw/2025/x/laps.csv | PASS | expected allow, got allowed |
| IAM | s3:PutObject on arn:aws:s3:::f1cap-datalake-<acct>-us-east-1/raw/2025/x/laps.csv | PASS | expected deny, got implicitDeny |
| IAM | s3:PutObject on arn:aws:s3:::f1cap-datalake-<acct>-us-east-1/curated/2025/x/data.csv | PASS | expected allow, got allowed |
| IAM | s3:DeleteObject on arn:aws:s3:::f1cap-datalake-<acct>-us-east-1/curated/2025/x/data.csv | PASS | expected deny, got implicitDeny |
| IAM | s3:GetObject on arn:aws:s3:::some-other-bucket/x | PASS | expected deny, got implicitDeny |
| IAM | s3:PutBucketPolicy on arn:aws:s3:::f1cap-datalake-<acct>-us-east-1 | PASS | expected deny, got implicitDeny |
| IAM | dynamodb:UpdateItem on arn:aws:dynamodb:us-east-1:<acct>:table/f1cap-pipeline-runs | PASS | expected allow, got allowed |
| IAM | dynamodb:Scan on arn:aws:dynamodb:us-east-1:<acct>:table/f1cap-pipeline-runs | PASS | expected deny, got implicitDeny |
| IAM | dynamodb:DeleteTable on arn:aws:dynamodb:us-east-1:<acct>:table/f1cap-pipeline-runs | PASS | expected deny, got implicitDeny |
| IAM | sqs:SendMessage on arn:aws:sqs:us-east-1:<acct>:f1cap-race-etl-dlq | PASS | expected allow, got allowed |
| IAM | iam:CreateUser on * | PASS | expected deny, got implicitDeny |
| Network | no internet gateway | PASS | 0 attached |
| Network | no NAT gateway | PASS | 0 found |
| Network | gateway endpoints only | PASS | dynamodb:Gateway, s3:Gateway |
| Network | no default route to internet | PASS | 4 routes, none 0.0.0.0/0 |
| Network | no Elastic IPs (public IPv4 is billed) | PASS | 0 in region |
| Monitoring | alarms wired to SNS | PASS | f1cap-race-etl-datasets-rejected=OK; f1cap-race-etl-dlq-not-empty=OK; f1cap-race-etl-errors=OK |
| Monitoring | alarm count within free tier | PASS | 3 alarms in region |
| Monitoring | f1cap-race-etl-datasets-rejected history | INFO | entered ALARM at 2026-10-10 20:23 UTC |
| Monitoring | custom metrics within free tier | PASS | 6 custom metrics: ['DatasetsRejected', 'DatasetsSkipped', 'DatasetsSucceeded', 'DurationMs', 'RowsIn', 'RowsRejected'] |
| Monitoring | email subscription confirmed | PASS | confirmed |
| Cost | credit-usage budget | PASS | exists, excludes credits so credit-funded usage is visible |
| Cost | budget 'No-spend Budget' | INFO | actual 0.0 USD this month (IncludeCredit=True) |
| Cost | budget 'f1cap-credit-usage' | INFO | actual 0.0 USD this month (IncludeCredit=False) |
