# Load Balancing and Scaling

The deployed platform and the production reference scale in different ways, so this document covers them separately.

| Part | Status |
|---|---|
| Serverless ETL scaling (Lambda, S3 events) | **DEPLOYED + TESTED** |
| ALB + EC2 Auto Scaling across two AZs, NAT per AZ, optional Multi-AZ RDS | **REFERENCE / FUTURE**: `infra/reference/production-ha.yaml`, never deployed |
| Health checks, instance replacement, target-tracking scale-out | **SIMULATED**: `scripts/simulate_ha.py`, output in [`evidence/ha-simulation.md`](evidence/ha-simulation.md) |
| Application tier for the reference (`app/api.py`, `/health`) | **LOCAL + TESTED** (used by the simulation) |

## 1. How the deployed platform scales

* **Horizontal by event.** Each race manifest is one S3 event and one Lambda invocation. Lambda scales out per concurrent event up to the account's concurrency limit, which is **10** on this new account. Any events beyond the limit wait in Lambda's asynchronous invocation queue until capacity frees up. During the full-season load, 23 manifests were uploaded sequentially by `ingest.py` and all 24 races succeeded on the first attempt. CloudWatch later confirmed **0 throttles and 0 errors** for the function over a 24-hour window that includes this load (`scripts/check-apex.ps1`, 2026-10-10 21:45 UTC: 34 invocations). There was no dataset contention, because each race is an independent dataset with its own status item.
* **Stateless workers.** All state lives in S3 and DynamoDB, so any invocation can process any race.
* **Bounded.** 256 MB, a 60 s timeout and 20 MB input files. A race takes ~1.1 s and produces ~120 KB of output (mostly `laps_clean.csv`).
* **Headroom.** One race-season is 24 invocations against a free allowance of 1M per month. The limiting factors at scale would be the 10-concurrency account limit (raisable through a quota request) and DynamoDB at 2 WCU. Each race needs about 3 writes, and throttles are retried with backoff.
* **What doesn't scale this way.** Telemetry, at ~165 MB per race, is processed locally with DuckDB. A production version would use chunked processing (one driver file per invocation, fan-out through SQS) or a container task. See section 5.

## 2. Production reference architecture (not deployed)

```mermaid
flowchart TB
    U["Users"] -->|"HTTPS 443"| ALB
    subgraph VPC["VPC 10.50.0.0/16"]
        subgraph AZA["Availability Zone A"]
            PA["Public subnet A<br/>ALB node, NAT GW A"]
            IA["Private subnet A<br/>EC2 app instances"]
        end
        subgraph AZB["Availability Zone B"]
            PB["Public subnet B<br/>ALB node, NAT GW B"]
            IB["Private subnet B<br/>EC2 app instances"]
        end
        ALB["Application Load Balancer<br/>HTTP→HTTPS redirect, TLS 1.3 policy"]
        TG["Target group :8080<br/>health check GET /health"]
        ASG["Auto Scaling group<br/>min 2 / max 6, HealthCheckType ELB"]
        RDS[("Optional RDS PostgreSQL<br/>Multi-AZ primary + standby")]
    end
    ALB --> TG --> IA & IB
    ASG -.manages.-> IA & IB
    IA & IB -->|"S3 gateway endpoint"| S3[("S3 curated zone")]
    IA & IB -.optional.-> RDS
```

| Component | Configuration (template) | Purpose |
|---|---|---|
| ALB | internet-facing, two public subnets, HTTPS listener (`ELBSecurityPolicy-TLS13-1-2-2021-06`), HTTP→HTTPS 301, drops invalid headers, deletion protection | single entry point, TLS termination, cross-AZ distribution |
| Target group | HTTP :8080, `GET /health` every 15 s, healthy 3 / unhealthy 2, `least_outstanding_requests`, 30 s deregistration delay | routes only to healthy instances; drains connections on scale-in |
| Launch template | AL2023 arm64, `t4g.small`, IMDSv2 only, encrypted gp3, SSM access (no SSH), user data installs and runs `app/api.py` as a systemd service | immutable, identical instances |
| Auto Scaling group | private subnets in both AZs, min 2 / max 6, `HealthCheckType: ELB`, 180 s grace period, capacity rebalance, rolling update (min 1 in service) | instance replacement and AZ balance |
| Scaling policies | target tracking: CPU 50% **and** `ALBRequestCountPerTarget` 500 | scale on whichever saturates first |
| NAT | one gateway per AZ | losing AZ-A does not cut AZ-B's egress |
| Security groups | ALB ← internet :443/:80; app ← ALB SG only :8080; DB ← app SG only :5432 | layered isolation |
| RDS (optional) | PostgreSQL `db.t4g.micro`, **Multi-AZ**, encrypted, password managed by Secrets Manager, 7-day backups, snapshot on delete | managed failover for a relational serving layer |

### 2.1 Request flow

1. The client resolves the ALB DNS name, which returns nodes in both AZs, and connects over HTTPS.
2. The ALB terminates TLS and picks a **healthy** target with the fewest outstanding requests, in either AZ.
3. The instance, running a stateless `app/api.py`, answers from its in-memory DuckDB views over the curated zone. It synced that data from S3 through the gateway endpoint at boot.
4. The response returns through the ALB. Any instance can serve any request because no session state exists.

### 2.2 Failure handling

| Failure | Detection | Automatic response |
|---|---|---|
| App process crash | ALB health check fails 2× (~30 s) | target removed from rotation; systemd restarts the process; it re-enters service after 3 passes |
| Instance failure | ALB health check plus EC2 status checks | the ASG (`HealthCheckType: ELB`) terminates it and launches a replacement **in the same AZ** to keep balance |
| Entire AZ lost | all targets in that AZ unhealthy | the ALB sends everything to the surviving AZ; the ASG launches in the remaining AZ up to max; the other NAT gateway keeps working |
| Traffic spike | CPU > 50% or > 500 requests per target | target tracking adds instances; scale-in is gradual and drains connections |
| Database primary failure | RDS Multi-AZ monitoring | automatic failover to the synchronous standby, typically 1–2 minutes; same endpoint DNS |
| Bad deployment | instances fail health checks during the rolling update | the update pauses or rolls back; at least 1 instance stays in service |

### 2.3 Cost (why it is not deployed)

About **$128/month**, or **$156/month** with Multi-AZ RDS. Unit prices come from the Price List API; see [cost-report.md §5a](cost-report.md). That breaks the ₹0 constraint, so the template is guarded twice:

* It has a parameter `AcknowledgeBillableResources` with **no default** and a single allowed value, plus a `Rules` assertion.
* `scripts/_cfn.py`'s cost guard refuses `AWS::ElasticLoadBalancingV2::*`, `AWS::AutoScaling::*`, `AWS::EC2::NatGateway`, `AWS::EC2::EIP`, `AWS::RDS::*` and the rest. A unit test (`test_reference_ha_template_is_refused_by_cost_guard`) proves it.

AWS accepted the template's syntax (`aws cloudformation validate-template`, a free call that creates nothing).

## 3. Simulation (what was actually demonstrated)

`python scripts/simulate_ha.py` runs locally with no AWS calls:

* **Instances**: real `app/api.py` processes, labelled by AZ.
* **ALB**: an in-process round-robin balancer that health-checks `/health` every 1 s (compressed from 15–30 s), with healthy 2 / unhealthy 2.
* **ASG**: a control loop that replaces failed instances in the same AZ and scales out on requests per target.

Recorded run ([`evidence/ha-simulation.md`](evidence/ha-simulation.md)):

```text
t+  1.7s  LB  i-sim001-az-a -> healthy (in service)
t+  1.7s  LB  i-sim002-az-b -> healthy (in service)
t+  4.9s  40 requests: {'ok': 40, '502': 0} distribution {'i-sim001-az-a': 20, 'i-sim002-az-b': 20}
t+  4.9s  FAULT INJECTION: killed i-sim001-az-a (simulated instance/AZ failure)
t+  6.6s  LB  i-sim001-az-a -> UNHEALTHY after 2 failed checks (removed from rotation)
t+ 22.0s  20 requests during failure: {'ok': 19, '502': 1} (502s until health checks remove the target)
t+ 22.8s  ASG launch i-sim003-az-a in az-a on :8203 (replacement, same AZ)
t+ 24.9s  capacity restored: in service ['i-sim002-az-b', 'i-sim003-az-a']
t+ 26.6s  20 requests after replacement: {'ok': 20, '502': 0}
t+ 31.6s  traffic spike: 60 requests in window -> 30 per target (target 15)
t+ 31.6s  ASG launch i-sim004-az-a in az-a on :8204 (target-tracking scale-out)
t+ 33.1s  scaled out: 3 in service across ['az-a', 'az-b']
```

What it shows:

* **Even distribution.**
* A **single 502** in the window between the instance dying and the health check removing it. A real ALB behaves the same way.
* **Replacement in the same AZ.**
* **Target-tracking scale-out.**

Limitations: there's no real network partition, no cross-AZ latency, no connection draining, and timings are compressed. It demonstrates the control logic, not AWS's implementation.

## 4. Zero-cost alternative for a public API (future option)

To publish the API without an ALB, a **Lambda function URL** or an **API Gateway HTTP API** in front of a Lambda that queries the curated CSVs would scale to zero. However, API Gateway's free tier isn't among the always-free allowances verified for this account, so its usage would need its own cost check, and a public endpoint means open exposure. **Not deployed**; it would need the same cost assessment first.

## 5. Scaling the data volume (future work)

| Growth | Change |
|---|---|
| Many seasons | the lake is already partitioned by season and race; the fingerprint/status model is per dataset |
| Telemetry in the cloud | fan out one SQS message per driver file to Lambda (≤ 10 MB per invocation), or use an ECS/Fargate task; write Parquet; query with Athena using partition projection. All billed, so assess first |
| Frequent reprocessing | raise the DynamoDB WCU (free up to 25) or use conditional writes per stage |
| Concurrency | request a Lambda concurrency quota increase, then set reserved concurrency to cap the blast radius |
