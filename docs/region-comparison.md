# Region Comparison

**Decision: `us-east-1` (N. Virginia).**

## 1. Method

1. Identified the services this workload actually uses: S3, Lambda, DynamoDB, CloudWatch Logs/metrics/alarms, SQS, SNS, VPC gateway endpoints, CloudFormation and Budgets.
2. Pulled on-demand unit prices for each from the **AWS Price List Query API**, which is read-only and free. The script is `scripts/compare_region_pricing.py`, and it writes [`evidence/region-pricing.md`](evidence/region-pricing.md).
3. Checked how **account-specific allowances** apply per Region. The account is on the AWS **Free plan** (created after 15 July 2025):
   * the always-free allowances for Lambda, SNS, SQS and CloudWatch are account-wide, not per Region;
   * DynamoDB's free tier covers provisioned capacity;
   * **S3 has no free allowance** on this plan, so S3 is the only metered item and it draws down credits.
4. Estimated the workload in each Region (section 3).
5. Considered practical factors: latency from India, service availability, and where billing metrics live.

## 2. Unit prices (Price List API, 2026-10-10)

| Item | us-east-1 | us-east-2 | ap-south-1 |
|---|---|---|---|
| S3 Standard storage, per GB-month | $0.023 | $0.023 | **$0.025** |
| S3 PUT/COPY/POST/LIST, per 1,000 | $0.005 | $0.005 | $0.005 |
| S3 GET, per 10,000 | $0.004 | $0.004 | $0.004 |
| Lambda requests (arm64), per 1M | $0.20 | $0.20 | $0.20 |
| Lambda compute (arm64), per GB-s | $0.0000133 | $0.0000133 | $0.0000133 |
| DynamoDB WCU-hour beyond free tier | $0.00065 | $0.00065 | **$0.00074** |
| DynamoDB RCU-hour beyond free tier | $0.00013 | $0.00013 | **$0.000148** |
| CloudWatch Logs ingestion, per GB | $0.50 | $0.50 | **$0.67** |
| CloudWatch Logs storage, per GB-month | $0.03 | $0.03 | $0.03 |
| CloudWatch alarm, per alarm-month | $0.10 | $0.10 | $0.10 |
| SQS requests, per 1M (after free tier) | $0.40 | $0.40 | $0.40 |

The only items that are actually billed in this design are S3 storage and requests. Everything else stays inside always-free allowances in every Region.

## 3. Workload estimate per Region (full 2025 season, held until the plan ends)

| Cost line | Quantity | us-east-1 | us-east-2 | ap-south-1 |
|---|---|---|---|---|
| S3 storage | ~0.013 GB × 4.5 months | $0.0013 | $0.0013 | $0.0015 |
| S3 PUT-class requests | ~1,000 (initial load, reruns, tests) | $0.0050 | $0.0050 | $0.0050 |
| S3 GET-class requests | ~5,000 | $0.0020 | $0.0020 | $0.0020 |
| Lambda, DynamoDB, CloudWatch, SQS, SNS | far below free allowances | $0 | $0 | $0 |
| VPC gateway endpoints, CloudFormation, Budgets | no charge | $0 | $0 | $0 |
| **Total (credit-funded)** | | **≈ $0.008** | **≈ $0.008** | **≈ $0.009** |

The cost difference between Regions is a fraction of a cent. **Cost alone does not decide the Region; the practical factors do.**

## 4. Practical factors

| Factor | us-east-1 | us-east-2 | ap-south-1 |
|---|---|---|---|
| Latency from India | ~200–250 ms | ~250 ms | ~20–40 ms |
| Does latency matter for this workload? | No: batch ETL and S3 uploads, ~10 MB total | No | — |
| Billing metrics (`AWS/Billing`) for CloudWatch billing alarms | **only here** | no | no |
| Free Tier / Budgets / Price List APIs | served here | — | — |
| Service availability (Lambda arm64 Python 3.13, gateway endpoints) | yes | yes | yes |
| Already the CLI default for this account | **yes** | no | no |
| Data residency requirement | none: public motorsport data | none | — |

## 5. Decision and trade-offs

**`us-east-1`** wins on several counts:

* It ties for the lowest unit price on every billed item.
* It keeps the option of a CloudWatch billing alarm in the same Region as everything else.
* It matches the account's existing default.

Mumbai (`ap-south-1`) would be the right choice for a latency-sensitive interactive application serving Indian users, such as the production HA reference. Moving there is a single setting (`[aws].region` in `config/project.toml`) followed by `scripts/deploy.py`. The Mumbai premium is 8–34% on S3, DynamoDB and log ingestion. At this scale it doesn't matter.

**Uncertainty.** Prices were taken from the Price List API on 2026-10-10 and can change. The plan-level facts (S3 has no free allowance on the Free plan; Lambda, SQS, SNS and CloudWatch have monthly free usage) come from the official AWS pricing and Free Tier pages; see [cost-report.md](cost-report.md).
