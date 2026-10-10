# Cost Report

**Bottom line:**

* Deployed cost is **₹0 out of pocket**. The account is on the AWS Free plan, which cannot incur charges.
* Metered usage is **not strictly zero**. S3 has no free allowance on this account, so storage and requests draw down Free-plan credits. Estimated total credit use through the end of the plan is **< $0.02**. The user approved this explicitly before the bucket was created.
* Every other service is within an always-free allowance, with large margins.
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
