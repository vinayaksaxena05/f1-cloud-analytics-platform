# Cost Report

**Bottom line:**

* Deployed cost is **₹0 out of pocket**. The account is on the AWS Free plan, which cannot incur charges.
* Metered usage is **not strictly zero**. S3 has no free allowance on this account, so storage and requests draw down Free-plan credits. Estimated total credit use through the end of the plan is **< $0.02**. The user approved this explicitly before the bucket was created.
* Every other service is within an always-free allowance, with large margins.
* **Hosted APEX + multi-season processing (2026-10-12)** adds no paid service: CloudFront, Lambda, SQS and 4 alarms stay always-free. Additional S3 usage is ≈ $0.03 one-off + ≈ $0.012 per processed season, credit-funded (section 7).
* Credits are **not** used as evidence that anything is free. The table in section 3 shows the gross metered estimate.

## 1. Account facts (verified 2026-10-10, read-only API calls)

| Fact | Value | Source |
|---|---|---|
| Plan | **FREE**, ACTIVE | `aws freetier get-account-plan-state` |
| Remaining credits | USD 179.74 | same |
| Plan end | 2027-02-27; the account **closes automatically** unless upgraded | same; AWS Free plan documentation |
| Existing budget | "No-spend Budget", $1/month, alerts at > $0.01 actual, `IncludeCredit: true` | `aws budgets describe-budgets` |
| Prior usage | 20 Glue Data Catalog requests (always free) | `aws freetier get-free-tier-usage` |
| Pre-existing resources | none (only default Athena `primary` workgroups) in us-east-1/us-east-2/ap-south-1 | inventory before deployment |

**Billing safeguard gap found and fixed.** The existing budget includes credits, so credit-funded S3 usage would keep it at $0 and it would never alert. `deploy.py` adds a second budget, `f1cap-credit-usage`, with `IncludeCredit: false`. It alerts by email when gross spend exceeds $0.10 in a month. Budgets with notifications are free. **Budgets notify; they are not spending caps.** On this account the hard cap is the Free plan itself.

## 2. Allowances relied on (official sources)

| Service | Allowance used | Our usage | Source |
|---|---|---|---|
| Lambda | 1M requests + 400,000 GB-s per month | ~40 invocations × ~0.3 GB-s | aws.amazon.com/lambda/pricing |
| DynamoDB | 25 provisioned RCU + 25 WCU + 25 GB | 2 RCU + 2 WCU, < 50 KB | Price List API "free tier" price dimensions |
| CloudWatch | 10 custom metrics, 10 alarms, 5 GB logs | 6 metrics, 3 alarms, < 5 MB logs | aws.amazon.com/cloudwatch/pricing |
| SQS | 1M requests per month | < 100 | aws.amazon.com/sqs/pricing |
| SNS | 1M API requests, 1,000 email notifications per month | < 10 | Price List API (AmazonSNS) |
| VPC gateway endpoints (S3, DynamoDB) | no charge | 2 | AWS PrivateLink/VPC pricing |
| CloudFormation | no charge for `AWS::*` resource types | 3 stacks | CloudFormation pricing |
| AWS Budgets | notifications free | 1 budget added | aws.amazon.com/aws-cost-management/aws-budgets/pricing |
| Price List API, IAM policy simulator, STS | no charge | read-only checks | — |
| Data transfer in / out | inbound free; outbound ~1 MB, within the free outbound allowance | — | — |
| **S3** | **no allowance on the Free plan**; credit-funded | ~12 MiB, < 2,000 requests | aws.amazon.com/s3/pricing |

Deliberately **not used** because they would cost money or have uncertain eligibility:

| Not used | Why |
|---|---|
| EC2, ALB, NAT gateway, Elastic IP | hourly charges |
| Interface VPC endpoints | hourly charges |
| KMS customer-managed keys or KMS-based SSE | $1/month per key plus request charges |
| DynamoDB on-demand mode | has no free tier |
| DynamoDB PITR | billed per GB-month |
| DynamoDB auto scaling | would add CloudWatch alarms |
| Athena | $5/TB scanned, 10 MB minimum per query |
| AWS Glue | DPU-hours |
| Cross-Region replication | duplicates storage and transfer |
| Cost Explorer API | $0.01 per request |
| X-Ray | not needed |
| CloudWatch `GetMetricData` | outside the free API allowance |

The **cost guard** in `scripts/_cfn.py` enforces this list in code: deployment refuses any resource type that isn't on the verified allowlist.

## 3. Gross metered estimate (what the credits pay for)

S3 unit prices for us-east-1 are $0.023 per GB-month; PUT/COPY/POST/LIST at $0.005 per 1,000; GET at $0.0004 per 1,000.

| Line | Measured / estimated quantity | Estimate |
|---|---|---|
| S3 storage now | ~12 MiB across all zones and versions (`scripts/inventory.py`, 11.89 MiB before telemetry aggregates) | $0.0003 per month |
| S3 storage until 2027-02-27 | ~4.5 months | $0.0013 |
| S3 PUT-class to date | ~350 object versions written + LIST calls | ~$0.002 |
| S3 GET/HEAD to date | ~1,500 (idempotency HEADs, syncs, validation) | ~$0.0006 |
| Future reruns and tests | allowance of 1,000 PUT + 5,000 GET | ~$0.007 |
| **Total through plan end** | | **≈ $0.01 (< $0.02 with margin)** |

Line items this small may display as $0.00 on the bill; that's why this report uses the metered estimate rather than the bill. The budget's "actual spend" figure lags by up to 24 hours. On 2026-10-10 both budgets reported $0.00 actual, as recorded in [`evidence/live-validation.md`](evidence/live-validation.md).

## 4. Ancillary cost checks

| Potential hidden cost | Status |
|---|---|
| Public IPv4 ($0.005 per IP-hour) | **none**: no EIPs and no public subnets (verified live) |
| NAT data processing | no NAT |
| Lambda VPC ENIs | no charge |
| CloudWatch Logs | 14-day retention; JSON logs are a few KB per run |
| S3 versioning growth | noncurrent versions expire after 30 days; identical outputs are not rewritten |
| Incomplete multipart uploads | aborted after 1 day by a lifecycle rule |
| S3 request amplification | one HEAD per output before PUT (cheap GET-class) avoids PUTs and new versions on reruns |
| Lambda retries | at most 2 async retries; deterministic data errors are not retried (REJECTED) |
| Recursive invocation | impossible: the role cannot write `raw/`, plus prefix/suffix filter and handler guard |
| Data transfer | uploads are free; downloads are only curated (~300 KB) |

## 5. Risks and uncertainty

| Risk | Mitigation |
|---|---|
| AWS changes Free-plan terms or allowances | `scripts/preflight.py` re-reads the plan state; the region-pricing script can be re-run |
| DynamoDB free tier is counted per account across Regions | we use 2/2 of 25/25 |
| **Account closes on 2027-02-27** if not upgraded; data is deleted after 90 days | everything is reproducible from git + local source data; see [backup-and-disaster-recovery.md](backup-and-disaster-recovery.md) |
| Upgrading to the Paid plan makes overages billable | budgets alert on gross spend; run `scripts/cleanup.py` when the project is finished |

## 5a. Production reference (not deployed): monthly estimate

From the Price List API, us-east-1, 730 hours per month:

| Component | Unit price | Monthly |
|---|---|---|
| ALB | $0.0225/h + ~1 LCU × $0.008/h | ~$22.27 |
| 2 × NAT gateway (one per AZ) | $0.045/h each + $0.045/GB | ~$65.70 + data |
| 4 × public IPv4 (ALB × 2 AZs, 2 NAT EIPs) | $0.005/h each | ~$14.60 |
| 2 × EC2 t4g.small | $0.0168/h each | ~$24.53 |
| 2 × 8 GB gp3 EBS | $0.08/GB-month | ~$1.28 |
| **Subtotal** | | **≈ $128.4 per month** |
| Optional RDS PostgreSQL db.t4g.micro Multi-AZ + 20 GB gp3 | $0.032/h + $0.23/GB-month | ~$27.96 |
| **With database** | | **≈ $156.3 per month** |

This is why the production tier is a reference template plus a local simulation. Deploying it would need explicit approval of this estimate.

## 6. Cleanup cost

`python scripts/cleanup.py --execute --confirm <bucket> --delete-data` removes everything. After cleanup the recurring cost is $0.

## 7. Hosted APEX and multi-season processing (added 2026-10-12)

### 7.1 Account facts re-verified (read-only, 2026-10-12)

| Fact | Value | Source |
|---|---|---|
| Plan | FREE / ACTIVE, **USD 179.74 credits**, plan ends 2027-02-27 (138 days) | `aws freetier get-account-plan-state` |
| Always-free usage this month | Lambda 9.0 of 400,000 GB-s; 36 of 1M requests · SQS 36 of 1M · DynamoDB 54 of 18,600 RCU-h and WCU-h · CloudWatch 0.11 of 10 alarms | `aws freetier get-free-tier-usage` |
| Lambda account concurrency | 10 (new-account limit) | `aws lambda get-account-settings` |
| Free-tier-eligible EC2 types | t3/t4g micro and small, t8i micro and small, c7i-flex.large, m7i-flex.large. On the Free plan these **consume credits**; they are not always-free. | `aws ec2 describe-instance-types --filters free-tier-eligible` |
| CloudFront flat-rate "Free" plan | **not eligible**: AWS documentation excludes accounts using the AWS Free Tier | CloudFront developer guide, flat-rate plans |
| CloudFront pay-as-you-go always-free | 1 TB transfer out, 10M HTTP/HTTPS requests, 2M CloudFront Function invocations per month | aws.amazon.com/cloudfront/pricing/pay-as-you-go |
| EC2 / EBS / IPv4 prices (us-east-1) | t4g.small $0.0168/h · t4g.micro $0.0084/h · t3.small $0.0208/h · gp3 $0.08/GB-month · public IPv4 $0.005/h | AWS Price List API |

### 7.2 Existing (approved) vs incremental

| Item | Existing, approved 2026-10-10 | **Incremental from this change** | Allowance / price | Expected monthly |
|---|---|---|---|---|
| S3 data lake storage | ~12 MiB | + ~9 MiB raw / ~3 MiB curated per extra season; + ~15 MiB of 2025 lap traces | credit-funded, $0.023/GB-month | < $0.001 |
| S3 site bucket storage | — | frontend ~3 MiB + published JSON ~5–8 MiB per season + releases | credit-funded | < $0.001 |
| S3 Lambda artifacts | 2 × ~28 KB | + worker package ~72 MiB (+ ~72 MiB per changed release) + API ~25 KB | credit-funded | ~$0.002 |
| S3 PUT/LIST | ~350 to date | ~2,400 per season job (raw, curated, traces, publish) + ~2,600 for the 2025 publish + ~150 per frontend release | $0.005 per 1,000 | ~$0.03 one-off, then ~$0.012 per season job |
| S3 GET | ~1,500 | CloudFront cache misses only (5-min TTL); worker reads | $0.0004 per 1,000 | < $0.001 |
| CloudFront requests and transfer | — | demo traffic: ≪ 100k requests, ≪ 1 GB | **always-free** 10M requests / 1 TB | $0 |
| CloudFront Function | — | one per viewer request | **always-free** 2M | $0 |
| Lambda (API) | — | ~1–10k invocations × 256 MB × < 1 s | **always-free** | $0 |
| Lambda (worker) | — | ~4,300 GB-s per 24-race job with telemetry | **always-free** 400,000 GB-s | $0 |
| Lambda (ETL) | ~40 invocations | + ~24 per season | always-free | $0 |
| SQS | DLQ only | ~100 requests per job; **no idle polling** (trigger disabled between jobs; an always-on trigger would cost ~650k requests/month) | **always-free** 1M | $0 |
| DynamoDB | 2 RCU / 2 WCU provisioned | same table, same capacity (job items, eventually consistent polling) | always-free 25 / 25 | $0 |
| CloudWatch alarms | 3 | **+4 = 7** | always-free 10 | $0 |
| CloudWatch Logs | < 5 MB | + ~1–3 MB per job | always-free 5 GB | $0 |
| CloudFront invalidations | — | 2 paths per frontend release | first 1,000 paths/month free | $0 |
| EC2, EBS, public IPv4, NAT, ALB, WAF, API Gateway, ECR, KMS | — | **none provisioned** | — | $0 |
| **Total incremental** | | | | **≈ $0.03 one-off + ≈ $0.012 per processed season, credit-funded. ₹0 out of pocket.** |

### 7.3 EC2 (evaluated, not provisioned)

See [ec2-worker.md](ec2-worker.md). Per 24-race job (~0.5 h), all credit-funded:

| Option | Per job | Persistent |
|---|---|---|
| A: start → stop | ≈ $0.011 | 8 GB gp3 root **≈ $0.64/month** even with no jobs (a stopped instance is not free) |
| B: start → terminate | ≈ $0.011 | $0 (volume deleted on termination) |

Lambda does the same work inside the always-free allowance, so EC2 was not deployed. Adopting it needs explicit approval and a deliberate cost-guard change.

### 7.4 Risks and safeguards specific to a public URL

| Risk | Safeguard | Limitation |
|---|---|---|
| Request flood | static reads cached at the edge; router function rejects junk; 10–15 s edge cache on dynamic GETs | Above 10M requests/month, CloudFront bills $0.01 per 10k against credits. **Alarms notify; they do not stop traffic.** |
| Detection | `f1cap-cloudfront-requests-daily` alarm (> 200k/day) → SNS email; the credit-usage budget alerts on gross spend > $0.10/month | Budget data lags up to 24 h |
| Stop | `python scripts/site_kill_switch.py --disable` (distribution + worker trigger) | Manual |
| Runaway compute | token-gated jobs; 1 active; 3/day; 2 workers; 600 s per invocation; 3 deliveries per message; 90-min job lease | — |
| Credits exhausted | the Free plan cannot bill; the account would **close** | Everything is reproducible from git + source data; see [disaster-recovery.md](disaster-recovery.md) |

### 7.5 Interim edge mode (deployed 2026-10-12)

CloudFront could not be created: the account needs AWS Support verification. The live site is therefore served by the public function URL of `f1cap-apex-api`. The incremental cost is unchanged in kind:

* **Lambda requests:** always-free 1M/month. A first visit is about 15 invocations (HTML, JS, CSS, fonts, data); later visits hit the browser cache for assets.
* **Data transfer out:** always-free 100 GB/month across services. The JS bundle is about 186 KB gzip.
* **S3 GET:** one per invocation, credit-funded at $0.0004 per 1,000.

Flood detection is the `f1cap-apex-api-invocations-daily` alarm (> 200,000 per day). The kill switch throttles the function to zero (immediate). Measured publish footprint for 2025: 1,285 files, 31.5 MiB in the site bucket, plus 463 lap traces (~15 MiB) in the lake. That is about $0.0011/month storage and about 1,750 PUTs (~$0.009) once.
