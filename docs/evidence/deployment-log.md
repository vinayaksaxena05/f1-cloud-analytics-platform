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

## 2026-10-10 20:29:53 UTC - ingest

```text
command: python scripts/ingest.py --target s3 --all --source D:/Projects/formula1-data-analysis/data/raw
target: s3://f1cap-datalake-1234****9012-us-east-1
summary: {'uploaded': 23, 'unchanged': 1, 'rejected': 0, 'missing': 0}
australian: uploaded (4 object(s) written)
chinese: uploaded (4 object(s) written)
japanese: uploaded (4 object(s) written)
bahrain: uploaded (4 object(s) written)
saudi_arabian: uploaded (4 object(s) written)
miami: uploaded (4 object(s) written)
emilia_romagna: uploaded (4 object(s) written)
monaco: uploaded (4 object(s) written)
spanish: uploaded (4 object(s) written)
canadian: uploaded (4 object(s) written)
austrian: uploaded (4 object(s) written)
british: uploaded (4 object(s) written)
belgian: uploaded (4 object(s) written)
hungarian: uploaded (4 object(s) written)
dutch: uploaded (4 object(s) written)
italian: uploaded (4 object(s) written)
azerbaijan: uploaded (4 object(s) written)
singapore: uploaded (4 object(s) written)
united_states: uploaded (4 object(s) written)
mexico_city: uploaded (4 object(s) written)
sao_paulo: uploaded (4 object(s) written)
las_vegas: uploaded (4 object(s) written)
qatar: uploaded (4 object(s) written)
abu_dhabi: unchanged (0 object(s) written)
```

## 2026-10-10 20:30:28 UTC - inventory

```text
stack f1cap-storage: CREATE_COMPLETE
  AWS::S3::Bucket                        DataLakeBucket                   CREATE_COMPLETE
  AWS::S3::BucketPolicy                  DataLakeBucketPolicy             CREATE_COMPLETE
  AWS::DynamoDB::Table                   StatusTable                      CREATE_COMPLETE
stack f1cap-network: CREATE_COMPLETE
  AWS::EC2::VPCEndpoint                  DynamoDbGatewayEndpoint          CREATE_COMPLETE
  AWS::EC2::SecurityGroup                LambdaSecurityGroup              CREATE_COMPLETE
  AWS::EC2::RouteTable                   PrivateRouteTable                CREATE_COMPLETE
  AWS::EC2::Subnet                       PrivateSubnetA                   CREATE_COMPLETE
  AWS::EC2::Subnet                       PrivateSubnetB                   CREATE_COMPLETE
  AWS::EC2::VPCEndpoint                  S3GatewayEndpoint                CREATE_COMPLETE
  AWS::EC2::SubnetRouteTableAssociation  SubnetARouteTableAssociation     CREATE_COMPLETE
  AWS::EC2::SubnetRouteTableAssociation  SubnetBRouteTableAssociation     CREATE_COMPLETE
  AWS::EC2::VPC                          Vpc                              CREATE_COMPLETE
stack f1cap-app: CREATE_COMPLETE
  AWS::SNS::Subscription                 AlertsEmailSubscription          CREATE_COMPLETE
  AWS::SNS::Topic                        AlertsTopic                      CREATE_COMPLETE
  AWS::CloudWatch::Alarm                 DeadLetterAlarm                  CREATE_COMPLETE
  AWS::Lambda::EventInvokeConfig         EtlAsyncInvokeConfig             CREATE_COMPLETE
  AWS::SQS::Queue                        EtlDeadLetterQueue               CREATE_COMPLETE
  AWS::CloudWatch::Alarm                 EtlErrorsAlarm                   CREATE_COMPLETE
  AWS::Lambda::Function                  EtlFunction                      CREATE_COMPLETE
  AWS::Logs::LogGroup                    EtlLogGroup                      CREATE_COMPLETE
  AWS::IAM::Role                         EtlRole                          CREATE_COMPLETE
  AWS::CloudWatch::Alarm                 RejectedDatasetsAlarm            CREATE_COMPLETE
  AWS::Lambda::Permission                S3InvokePermission               CREATE_COMPLETE
tagged resources (Project=f1-cloud-analytics-platform): 19
  arn:aws:cloudformation:us-east-1:1234****9012:stack/f1cap-app/411e1a10-c4e6-11f1-873b-1225c12ab7e7
  arn:aws:cloudformation:us-east-1:1234****9012:stack/f1cap-network/147db1a0-c4e6-11f1-b2e3-12fffe53b205
  arn:aws:cloudformation:us-east-1:1234****9012:stack/f1cap-storage/01e4a580-c4e6-11f1-aeb3-0afff6af3b59
  arn:aws:cloudwatch:us-east-1:1234****9012:alarm:f1cap-race-etl-datasets-rejected
  arn:aws:cloudwatch:us-east-1:1234****9012:alarm:f1cap-race-etl-dlq-not-empty
  arn:aws:cloudwatch:us-east-1:1234****9012:alarm:f1cap-race-etl-errors
  arn:aws:dynamodb:us-east-1:1234****9012:table/f1cap-pipeline-runs
  arn:aws:ec2:us-east-1:1234****9012:route-table/rtb-075201aa2314bcc83
  arn:aws:ec2:us-east-1:1234****9012:security-group/sg-00844054bb7980bdb
  arn:aws:ec2:us-east-1:1234****9012:subnet/subnet-00110e9abe6e5b42d
  arn:aws:ec2:us-east-1:1234****9012:subnet/subnet-0db21e240e38ad84d
  arn:aws:ec2:us-east-1:1234****9012:vpc-endpoint/vpce-0904e8577bb898ffb
  arn:aws:ec2:us-east-1:1234****9012:vpc-endpoint/vpce-0e9a5b7937f70893a
  arn:aws:ec2:us-east-1:1234****9012:vpc/vpc-0d0febe052bc78615
  arn:aws:lambda:us-east-1:1234****9012:function:f1cap-race-etl
  arn:aws:logs:us-east-1:1234****9012:log-group:/aws/lambda/f1cap-race-etl
  arn:aws:s3:::f1cap-datalake-1234****9012-us-east-1
  arn:aws:sns:us-east-1:1234****9012:f1cap-alerts
  arn:aws:sqs:us-east-1:1234****9012:f1cap-race-etl-dlq
created outside CloudFormation: S3 bucket notification (deploy.py), budget 'f1cap-credit-usage' (deploy.py)
s3 artifacts: 2 object versions, 54 KiB
s3 curated: 120 object versions, 196 KiB
s3 processed: 48 object versions, 2529 KiB
s3 processed (noncurrent): 1 object versions, 0 KiB
s3 raw: 96 object versions, 9003 KiB
s3 raw (noncurrent): 4 object versions, 390 KiB
s3 total stored: 11.89 MiB (~USD 0.00027/month at USD 0.023/GB-month)
pipeline runs: 24 datasets, {'SUCCEEDED': 24}
datasets needing >1 attempt: none
ETL duration ms: min 884, median 1104, max 1278
datasets with data-quality warnings: 18
```

## 2026-10-10 20:35:17 UTC - telemetry processing

```text
command: python scripts/process_telemetry.py --races australian chinese japanese bahrain saudi_arabian miami emilia_romagna monaco spanish canadian austrian british belgian hungarian dutch italian azerbaijan singapore united_states mexico_city sao_paulo las_vegas qatar abu_dhabi --target s3 --source D:/Projects/formula1-data-analysis/data/raw
australian: 19 drivers from 156 MiB telemetry in 2.2s; curated output written
chinese: 20 drivers from 163 MiB telemetry in 1.4s; curated output written
japanese: 20 drivers from 155 MiB telemetry in 1.3s; curated output written
bahrain: 20 drivers from 179 MiB telemetry in 1.4s; curated output written
saudi_arabian: 20 drivers from 139 MiB telemetry in 1.3s; curated output written
miami: 20 drivers from 149 MiB telemetry in 1.4s; curated output written
emilia_romagna: 20 drivers from 165 MiB telemetry in 1.4s; curated output written
monaco: 20 drivers from 176 MiB telemetry in 1.6s; curated output written
spanish: 19 drivers from 160 MiB telemetry in 1.8s; curated output written
canadian: 20 drivers from 166 MiB telemetry in 1.3s; curated output written
austrian: 19 drivers from 129 MiB telemetry in 1.4s; curated output written
british: 19 drivers from 147 MiB telemetry in 1.4s; curated output written
belgian: 20 drivers from 162 MiB telemetry in 1.5s; curated output written
hungarian: 20 drivers from 178 MiB telemetry in 1.6s; curated output written
dutch: 20 drivers from 173 MiB telemetry in 1.7s; curated output written
italian: 19 drivers from 128 MiB telemetry in 1.4s; curated output written
azerbaijan: 20 drivers from 169 MiB telemetry in 1.6s; curated output written
singapore: 20 drivers from 190 MiB telemetry in 1.4s; curated output written
united_states: 20 drivers from 170 MiB telemetry in 1.5s; curated output written
mexico_city: 20 drivers from 165 MiB telemetry in 1.6s; curated output written
sao_paulo: 20 drivers from 155 MiB telemetry in 1.4s; curated output written
las_vegas: 20 drivers from 138 MiB telemetry in 1.7s; curated output written
qatar: 20 drivers from 149 MiB telemetry in 1.2s; curated output written
abu_dhabi: 20 drivers from 164 MiB telemetry in 1.4s; curated output written
```

## 2026-10-10 20:47:56 UTC - alarm verification (from CloudWatch alarm history)

```text
f1cap-race-etl-datasets-rejected: INSUFFICIENT_DATA->OK 20:08:52 UTC; OK->ALARM 20:23:52 UTC; ALARM->OK 20:38:52 UTC
action: "Successfully executed action arn:aws:sns:us-east-1:1234****9012:f1cap-alerts" at 20:23:52 UTC
trigger: smoke_test.py --malformed (zz_smoke_malformed REJECTED) -> EMF DatasetsRejected=1
SNS email subscription: confirmed by the user (exact confirmation time unknown);
  delivery of this particular alarm email to the inbox was NOT verified by tooling.
other alarms (errors, dlq-not-empty): never left OK - no Lambda errors, DLQ empty (verified).
```

## 2026-10-10 20:48:28 UTC - live validation (0 failed)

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
PASS Monitoring/email subscription confirmed
PASS Cost/credit-usage budget
full report: docs/evidence/live-validation.md
```

## 2026-10-10 20:49:13 UTC - live validation (0 failed)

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
PASS Monitoring/email subscription confirmed
PASS Cost/credit-usage budget
full report: docs/evidence/live-validation.md
```

## 2026-10-10 20:57:43 UTC - rebuild status

```text
run markers found: 24
2025/abu_dhabi: restored from processed/2025/abu_dhabi/_SUCCESS.json
2025/australian: exists (SUCCEEDED), kept
2025/austrian: exists (SUCCEEDED), kept
2025/azerbaijan: exists (SUCCEEDED), kept
2025/bahrain: exists (SUCCEEDED), kept
2025/belgian: exists (SUCCEEDED), kept
2025/british: exists (SUCCEEDED), kept
2025/canadian: exists (SUCCEEDED), kept
2025/chinese: exists (SUCCEEDED), kept
2025/dutch: exists (SUCCEEDED), kept
2025/emilia_romagna: exists (SUCCEEDED), kept
2025/hungarian: exists (SUCCEEDED), kept
2025/italian: exists (SUCCEEDED), kept
2025/japanese: exists (SUCCEEDED), kept
2025/las_vegas: exists (SUCCEEDED), kept
2025/mexico_city: exists (SUCCEEDED), kept
2025/miami: exists (SUCCEEDED), kept
2025/monaco: exists (SUCCEEDED), kept
2025/qatar: exists (SUCCEEDED), kept
2025/sao_paulo: exists (SUCCEEDED), kept
2025/saudi_arabian: exists (SUCCEEDED), kept
2025/singapore: exists (SUCCEEDED), kept
2025/spanish: exists (SUCCEEDED), kept
2025/united_states: exists (SUCCEEDED), kept
items written: 1
```

## 2026-10-10 20:57:46 UTC - DR drill (PASS)

```text
command: python scripts/dr_drill.py
object deleted: delete marker created, GET now 404 (gone)
delete marker removed: object restored, sha256 IDENTICAL (2c37aa2e3eed6295)
status item 2025/abu_dhabi deleted: confirmed missing
rebuild_status.py --apply: 2025/abu_dhabi: restored from processed/2025/abu_dhabi/_SUCCESS.json
restored item: status SUCCEEDED, fingerprint MATCHES
duplicate event after restore: SKIPPED / duplicate
DR DRILL PASS
```

## 2026-10-10 21:01:25 UTC - inventory

```text
stack f1cap-storage: CREATE_COMPLETE
  AWS::S3::Bucket                        DataLakeBucket                   CREATE_COMPLETE
  AWS::S3::BucketPolicy                  DataLakeBucketPolicy             CREATE_COMPLETE
  AWS::DynamoDB::Table                   StatusTable                      CREATE_COMPLETE
stack f1cap-network: CREATE_COMPLETE
  AWS::EC2::VPCEndpoint                  DynamoDbGatewayEndpoint          CREATE_COMPLETE
  AWS::EC2::SecurityGroup                LambdaSecurityGroup              CREATE_COMPLETE
  AWS::EC2::RouteTable                   PrivateRouteTable                CREATE_COMPLETE
  AWS::EC2::Subnet                       PrivateSubnetA                   CREATE_COMPLETE
  AWS::EC2::Subnet                       PrivateSubnetB                   CREATE_COMPLETE
  AWS::EC2::VPCEndpoint                  S3GatewayEndpoint                CREATE_COMPLETE
  AWS::EC2::SubnetRouteTableAssociation  SubnetARouteTableAssociation     CREATE_COMPLETE
  AWS::EC2::SubnetRouteTableAssociation  SubnetBRouteTableAssociation     CREATE_COMPLETE
  AWS::EC2::VPC                          Vpc                              CREATE_COMPLETE
stack f1cap-app: CREATE_COMPLETE
  AWS::SNS::Subscription                 AlertsEmailSubscription          CREATE_COMPLETE
  AWS::SNS::Topic                        AlertsTopic                      CREATE_COMPLETE
  AWS::CloudWatch::Alarm                 DeadLetterAlarm                  CREATE_COMPLETE
  AWS::Lambda::EventInvokeConfig         EtlAsyncInvokeConfig             CREATE_COMPLETE
  AWS::SQS::Queue                        EtlDeadLetterQueue               CREATE_COMPLETE
  AWS::CloudWatch::Alarm                 EtlErrorsAlarm                   CREATE_COMPLETE
  AWS::Lambda::Function                  EtlFunction                      CREATE_COMPLETE
  AWS::Logs::LogGroup                    EtlLogGroup                      CREATE_COMPLETE
  AWS::IAM::Role                         EtlRole                          CREATE_COMPLETE
  AWS::CloudWatch::Alarm                 RejectedDatasetsAlarm            CREATE_COMPLETE
  AWS::Lambda::Permission                S3InvokePermission               CREATE_COMPLETE
tagged resources (Project=f1-cloud-analytics-platform): 19
  arn:aws:cloudformation:us-east-1:1234****9012:stack/f1cap-app/411e1a10-c4e6-11f1-873b-1225c12ab7e7
  arn:aws:cloudformation:us-east-1:1234****9012:stack/f1cap-network/147db1a0-c4e6-11f1-b2e3-12fffe53b205
  arn:aws:cloudformation:us-east-1:1234****9012:stack/f1cap-storage/01e4a580-c4e6-11f1-aeb3-0afff6af3b59
  arn:aws:cloudwatch:us-east-1:1234****9012:alarm:f1cap-race-etl-datasets-rejected
  arn:aws:cloudwatch:us-east-1:1234****9012:alarm:f1cap-race-etl-dlq-not-empty
  arn:aws:cloudwatch:us-east-1:1234****9012:alarm:f1cap-race-etl-errors
  arn:aws:dynamodb:us-east-1:1234****9012:table/f1cap-pipeline-runs
  arn:aws:ec2:us-east-1:1234****9012:route-table/rtb-075201aa2314bcc83
  arn:aws:ec2:us-east-1:1234****9012:security-group/sg-00844054bb7980bdb
  arn:aws:ec2:us-east-1:1234****9012:subnet/subnet-00110e9abe6e5b42d
  arn:aws:ec2:us-east-1:1234****9012:subnet/subnet-0db21e240e38ad84d
  arn:aws:ec2:us-east-1:1234****9012:vpc-endpoint/vpce-0904e8577bb898ffb
  arn:aws:ec2:us-east-1:1234****9012:vpc-endpoint/vpce-0e9a5b7937f70893a
  arn:aws:ec2:us-east-1:1234****9012:vpc/vpc-0d0febe052bc78615
  arn:aws:lambda:us-east-1:1234****9012:function:f1cap-race-etl
  arn:aws:logs:us-east-1:1234****9012:log-group:/aws/lambda/f1cap-race-etl
  arn:aws:s3:::f1cap-datalake-1234****9012-us-east-1
  arn:aws:sns:us-east-1:1234****9012:f1cap-alerts
  arn:aws:sqs:us-east-1:1234****9012:f1cap-race-etl-dlq
created outside CloudFormation: S3 bucket notification (deploy.py), budget 'f1cap-credit-usage' (deploy.py)
s3 artifacts: 2 object versions, 54 KiB
s3 curated: 144 object versions, 237 KiB
s3 processed: 48 object versions, 2529 KiB
s3 processed (noncurrent): 1 object versions, 0 KiB
s3 raw: 96 object versions, 9003 KiB
s3 raw (noncurrent): 4 object versions, 390 KiB
s3 total stored: 11.93 MiB (~USD 0.00027/month at USD 0.023/GB-month)
pipeline runs: 24 datasets, {'SUCCEEDED': 24}
datasets needing >1 attempt: none
ETL duration ms: min 884, median 1091, max 1278
datasets with data-quality warnings: 18
```

## 2026-10-10 21:37:57 UTC - deploy plan (read-only)

```text
has_changes=False
stack_changes=0
lambda_code_change=no
risky=0
```

## 2026-10-10 21:43:40 UTC - preflight (PASS)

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
[PASS] stack f1cap-storage: CREATE_COMPLETE
[PASS] stack f1cap-network: CREATE_COMPLETE
[PASS] stack f1cap-app: CREATE_COMPLETE
[PASS] bucket name: exists, owned by this account and managed by our stack
[PASS] dynamodb table: exists and managed by our stack
[PASS] lambda function: exists and managed by our stack
[PASS] sqs queue: exists and managed by our stack
[PASS] log group: managed by our stack
[PASS] sns topic: managed by our stack
```

## 2026-10-10 21:43:56 UTC - deploy plan (read-only)

```text
has_changes=False
stack_changes=0
lambda_code_change=no
risky=0
```

## 2026-10-10 22:02:39 UTC - APEX frontend + local runtime verification

```text
No AWS resources created for APEX. deploy-apex.ps1 plan: no stack changes, Lambda package matches repo, notification + budget present -> nothing deployed.
run-apex.ps1 (cloud): tooling OK; identity 1234****9012 user/<iam-user>; region us-east-1; 3 stacks CREATE_COMPLETE;
  bucket 24 race_results partitions; Lambda Active/Successful; table ACTIVE 2/2; DLQ 0; 3 alarms OK; S3 mirror 24/24 races verified.
run-apex.ps1 second invocation: detected live tracked processes, started no duplicates.
check-apex.ps1: PASSED (read-only). 6 curated datasets x 24 partitions; 24 run markers; Lambda 24h: 34 invocations, 0 errors, 0 throttles; 24/24 SUCCEEDED.
stop-apex.ps1: stopped tracked process trees; server processes 3 -> 0; second stop no-op.
demo mode: meta.verified=false + warning on every response; /api/pipeline/operations -> 503 aws_not_used_in_demo.
no-credential paths: bogus profile -> "The config profile (...) could not be found"; invalid key -> InvalidClientTokenId; exit 2, cloud never reported healthy.
tests: backend 121 passed / 6 live skipped; live 6 passed; frontend 17 passed; tsc clean.
```

## 2026-10-12 06:47:22 UTC - hosting plan (read-only)

```text
CreateStack (entire stack) 
```

## 2026-10-12 07:12:33 UTC - preflight (PASS)

```text
[PASS] identity: account 1234****9012, principal user/<iam-user>
[PASS] region: us-east-1
[PASS] account plan: FREE / ACTIVE, credits 179.74 USD, plan ends in 138 days (Free plan accounts close at expiry unless upgraded)
[PASS] lambda limits: concurrency 10 (reserved concurrency not possible below 100; bounded by account limit), max zipped code 50 MB
[PASS] cost guard storage: 3 resources, all on the zero-cost allowlist
[PASS] template storage: valid
[PASS] cost guard network: 9 resources, all on the zero-cost allowlist
[PASS] template network: valid
[PASS] cost guard app: 11 resources, all on the zero-cost allowlist
[PASS] template app: valid
[PASS] cost guard hosting: 24 resources, all on the zero-cost allowlist
[PASS] template hosting: valid
[PASS] alarm budget: 7 alarms after deploy in us-east-1 (free tier 10)
[PASS] stack f1cap-storage: CREATE_COMPLETE
[PASS] stack f1cap-network: CREATE_COMPLETE
[PASS] stack f1cap-app: CREATE_COMPLETE
[PASS] bucket name: exists, owned by this account and managed by our stack
[PASS] dynamodb table: exists and managed by our stack
[PASS] lambda function: exists and managed by our stack
[PASS] sqs queue: exists and managed by our stack
[PASS] log group: managed by our stack
[PASS] sns topic: managed by our stack
```

## 2026-10-12 07:34:12 UTC - hosting deploy blocked: CloudFront account verification

```text
f1cap-hosting CREATE failed at Distribution: CloudFront AccessDenied - "Your account must be verified before you can add new CloudFront resources. To verify your account, please contact AWS Support" (request 0b6b1d0e-2bcc-4897-9c52-fb43f6ca288b)
automatic rollback: ROLLBACK_COMPLETE; only the empty retained site bucket remained (0 object versions, 0 delete markers)
cleanup: failed stack record deleted; empty site bucket deleted; existing stacks and data lake untouched
decision (user): interim public Lambda function URL now (EdgeMode=lambda-url), CloudFront after AWS Support verification
```

## 2026-10-12 07:40:18 UTC - deploy hosting

```text
api package artifacts/lambda/f1cap-apex-api-86038dddd2dd6040.zip
worker package artifacts/lambda/f1cap-season-worker-83df4bb9d5e5ef96.zip (75547907 bytes)
season processing disabled (jobs.submission_enabled = false): no token deployed
f1cap-hosting: Add ApiErrorsAlarm (AWS::CloudWatch::Alarm)
f1cap-hosting: Add ApiFunctionUrl (AWS::Lambda::Url)
f1cap-hosting: Add ApiFunction (AWS::Lambda::Function)
f1cap-hosting: Add ApiInvocationsAlarm (AWS::CloudWatch::Alarm)
f1cap-hosting: Add ApiLogGroup (AWS::Logs::LogGroup)
f1cap-hosting: Add ApiRole (AWS::IAM::Role)
f1cap-hosting: Add JobDeadLetterQueue (AWS::SQS::Queue)
f1cap-hosting: Add JobDlqAlarm (AWS::CloudWatch::Alarm)
f1cap-hosting: Add JobQueue (AWS::SQS::Queue)
f1cap-hosting: Add PublicInvokeViaUrlPermission (AWS::Lambda::Permission)
f1cap-hosting: Add PublicUrlPermission (AWS::Lambda::Permission)
f1cap-hosting: Add SiteBucketPolicy (AWS::S3::BucketPolicy)
f1cap-hosting: Add SiteBucket (AWS::S3::Bucket)
f1cap-hosting: Add WorkerErrorsAlarm (AWS::CloudWatch::Alarm)
f1cap-hosting: Add WorkerEventSource (AWS::Lambda::EventSourceMapping)
f1cap-hosting: Add WorkerFunction (AWS::Lambda::Function)
f1cap-hosting: Add WorkerLogGroup (AWS::Logs::LogGroup)
f1cap-hosting: Add WorkerRole (AWS::IAM::Role)
site url https://nuzvgktnt6tgecmgkm55n6cb3q0hgvjw.lambda-url.us-east-1.on.aws/
```

## 2026-10-12 08:04:35 UTC - site release

```text
release 20261012074226-11787e4-dirty
90 assets (90 new)
index.html changed=True
invalidation not needed (lambda-url edge mode: no CDN cache; index.html is no-cache)
url https://nuzvgktnt6tgecmgkm55n6cb3q0hgvjw.lambda-url.us-east-1.on.aws/
```

## 2026-10-12 08:25:36 UTC - publish season 2025

```text
command: python scripts/publish_site.py --season 2025 --telemetry-source ../formula1-data-analysis/data/raw
australian: 17 lap traces
chinese: 20 lap traces
japanese: 20 lap traces
bahrain: 20 lap traces
saudi_arabian: 18 lap traces
miami: 19 lap traces
emilia_romagna: 20 lap traces
monaco: 20 lap traces
spanish: 19 lap traces
canadian: 20 lap traces
austrian: 17 lap traces
british: 18 lap traces
belgian: 20 lap traces
hungarian: 20 lap traces
dutch: 20 lap traces
italian: 19 lap traces
azerbaijan: 19 lap traces
singapore: 20 lap traces
united_states: 20 lap traces
mexico_city: 20 lap traces
sao_paulo: 19 lap traces
las_vegas: 18 lap traces
qatar: 20 lap traces
abu_dhabi: 20 lap traces
published 1285 files (1285 written, 31527 KiB), 24 races, 463 lap traces
validation: 9 pass, 2 warn, 0 fail
  [pass] race coverage: 24/24 calendar races have curated results
  [pass] season and race keys: every row's season, round and race_id match the calendar
  [pass] duplicate keys: no duplicate keys in any dataset
  [pass] driver and team dimensions: 21 drivers, 10 team names, 0 null keys, 0 malformed codes; races with unusual entry counts: none
  [pass] lap times: 26689 laps, 352 without a time, 0 invalid, 22095 clean; races above 25% missing: none
  [warn] tyre stint integrity: 0 non-contiguous stints; 19 stints with unknown compound (source tyre data missing, kept and flagged)
  [pass] pit-stop plausibility: 726 stops (0 without a plausible pit-lane time, 29 with unknown tyre data); 0 driver-races above 6 stops; 94 pit-lane passes without a tyre change excluded
  [pass] championship points per race: every race awards 101-102 Grand Prix points
  [warn] sprint results: calendar does not record event formats; sprint points are not ingested, standings use Grand Prix points only
  [pass] telemetry availability: driving-style metrics for 24/24 processed races
  [pass] curated schemas: all datasets match their contracts
season#2025 registered AVAILABLE (protected)
```

## 2026-10-12 08:44:14 UTC - deploy hosting

```text
api package artifacts/lambda/f1cap-apex-api-86038dddd2dd6040.zip
worker package artifacts/lambda/f1cap-season-worker-10decb83a947114d.zip (75548621 bytes)
operator token unchanged
f1cap-hosting: Modify ApiFunctionUrl (AWS::Lambda::Url) replacement=Conditional
f1cap-hosting: Modify ApiFunction (AWS::Lambda::Function) replacement=False
f1cap-hosting: Modify WorkerFunction (AWS::Lambda::Function) replacement=False
site url https://nuzvgktnt6tgecmgkm55n6cb3q0hgvjw.lambda-url.us-east-1.on.aws/
```

## 2026-10-12 08:44:44 UTC - season worker self-test

```text
{"duckdb": "1.5.6", "duckdb_query": 42, "fastf1": "3.8.3", "pandas": "2.3.3", "scipy": "1.18.1", "selftest": "ok", "tmp_free_mb": 513}
result=PASS
```

## 2026-10-12 08:44:58 UTC - job submission via public endpoint

```text
POST /api/jobs season=2024 -> HTTP 202
2024-20261012084446-a4db27 QUEUED races 0/? states={} errors=[]
```
