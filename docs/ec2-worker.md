# EC2 Worker Evaluation (and the Serverless Worker Actually Deployed)

**Decision:** season processing runs on **AWS Lambda** (`f1cap-season-worker`), started only when a job is accepted. **No EC2 instance was created.**

* Every measured workload fits Lambda with a wide margin.
* On this Free-plan account, EC2 instance-hours, EBS and public IPv4 are not always-free: they draw down credits.
* EC2 would add a server lifecycle (boot, patch, shutdown, orphaned volumes) with no benefit at this workload size.

This document records:

* the measurements;
* the three-way comparison the work order asked for;
* a complete costed EC2 design that can be adopted later if a workload outgrows Lambda.

| Component | Status |
|---|---|
| Lambda season worker, SQS queue, job registry, operator recovery | **IMPLEMENTED + TESTED** (deployed with job submission disabled; no live season job yet, at the user's request; see [validation-report.md](validation-report.md)) |
| EC2 worker (start/stop or start/terminate) | **PROPOSED** (costed design below; not provisioned, needs explicit approval) |

## 1. Measured workload (2026-10-12, laptop, FastF1 3.8.3, cold cache)

| Workload per race | Wall time | CPU time | Peak memory (RSS) | Downloaded |
|---|---|---|---|---|
| Race session: laps + results + weather (2024 Bahrain) | 16.2 s | 3.6 s | 224 MB | 8.4 MB |
| Same (2024 Dutch GP) | 14.7 s | 4.0 s | 239 MB | 8.8 MB |
| Race session **with telemetry** (car + position data) | 29.9 s | 9.4 s | 436 MB | 101 MB |
| Merging telemetry for all 20 drivers (`get_telemetry()`, the reference method) | +11.3 s | — | 323 MB (cached run) | — |
| Sprint or qualifying classification (results only) | 2.0–2.3 s | — | — | < 1 MB |
| Real 2024 races through the **unchanged** ETL (Bahrain, China, Canada, São Paulo) | 10–40 s each end to end | — | — | — |

What this means:

* A full season of 24 races with telemetry is about 24 × 60 s of work. At 2 races in parallel that is roughly **12–20 minutes**.
* The work needs about 1 GB of memory per worker and about 120 MB of temporary disk per race; the FastF1 cache is cleared after every race.
* The work is network-bound, not CPU-bound: CPU is only about 30 % of wall time.

## 2. Packaging finding

The full FastF1 dependency tree is **468 MB** for Linux arm64, which is over Lambda's 250 MiB unzipped limit. FastF1 imports its plotting and live-timing extras lazily. A complete `session.load(laps, telemetry, weather)` plus `get_telemetry()` was therefore run with these modules **blocked at import**, and it succeeded:

* matplotlib, fontTools, PIL;
* signalrcore, websockets, cryptography;
* pydantic, jwt.

Pruning them gives a **239.6 MiB** package (`scripts/package_lambda.py --bundle worker`), so no container registry is needed. SciPy *is* needed for telemetry interpolation and stays in.

## 3. Comparison

Prices are us-east-1 on-demand, from the AWS Price List API on 2026-10-12:

* t4g.small $0.0168/h;
* gp3 $0.08/GB-month;
* public IPv4 $0.005/h.

| | **A. EC2, start → stop** | **B. EC2, start → terminate** | **C. Lambda (deployed)** |
|---|---|---|---|
| Fits the workload | yes (t4g.small, 2 GB) | yes | yes: 2 GB, 600 s timeout per race, ~60–120 s used |
| Compute per 2024 job (24 races, ~0.5 h) | ~$0.008 instance + ~$0.0025 IPv4 | same | 24 × ~90 s × 2 GB ≈ 4,300 GB-s; **always free** (400,000 GB-s/month) |
| Persistent cost between jobs | **8 GB gp3 root volume ≈ $0.64/month**, plus AMI/snapshot if used; a stopped instance is **not** free | none if the volume is deleted on termination; a launch template is free | none (the trigger is disabled between jobs, so nothing even polls) |
| Internet egress for FastF1 | public subnet + public IPv4 ($0.005/h while running), or a NAT gateway (~$33/month: rejected) | same | built in: Lambda outside a VPC has egress, no IP charge |
| Start-up | 30–60 s boot + bootstrap | 60–90 s (fresh instance, install or AMI) | ~1–3 s cold start |
| Runaway risk | instance left running after a crash: needs a watchdog + max-lifetime alarm | needs the same watchdog until terminated | impossible: a hard 600 s per invocation, and the queue retries at most 3 times |
| Operations | OS patching, AMI updates, SSM agent, disk checks, shutdown script | same, minus disk drift | none beyond the code package |
| Free-plan account | consumes credits | consumes credits | always-free allowance; credits untouched |

Recommendation: C (implemented). B is the right EC2 shape if a future workload needs it, for example full-season raw-telemetry retention or a > 15-minute single unit of work. Always prefer B over A: terminating removes the persistent EBS cost.

## 4. How the deployed worker meets the work order's worker requirements

| Requirement | Lambda implementation |
|---|---|
| Started only when necessary | SQS event-source mapping **disabled by default**. The API enables it when a job is accepted; the worker disables it once no job holds the lock. |
| Defined size from measurement | 2048 MB (measured peak ~0.45 GB + pandas headroom), arm64, 600 s timeout |
| Least-privilege role | `WorkerRole` in `infra/cloudformation/hosting.yaml`: read lake; write `raw/*` and only the worker-owned curated datasets; **explicit Deny on every 2025 prefix**; job items via `dynamodb:LeadingKeys`; invoke only the ETL function |
| Secure configuration and log handling | no secrets in the function (the operator token's hash lives in the *API*, not the worker); JSON logs to a 14-day log group |
| Job retrieval from an authenticated queue | SQS queue writable only by the API role and the worker role; the API admits jobs only with the operator token |
| S3 input/output | `etl.storage.S3Storage`: content-addressed writes, SHA-256 metadata |
| Temporary workspace with disk checks | `/tmp` (512 MB, not extended: extra ephemeral storage is billed); FastF1 cache **cleared after every race**; the self-test reports free space |
| Heartbeat and progress | every race transition updates `heartbeat_at`; per-race state and counters live in the job item |
| Idempotent, bounded retries | races skipped when manifest + SUCCEEDED run record match; 3 in-process attempts for network errors; 3 SQS deliveries max, then the DLQ |
| Graceful shutdown | the invocation ends after the race is recorded; the last race finalises (validate → publish → complete → release lock → disable trigger) |
| Safe failure | a failed race is recorded and the job continues; completed data is never overwritten by a failure (outputs are written only on success) |
| Never run arbitrary commands or code | messages carry only `type`, `job_id`, `race_id`. Every value is re-read or re-validated from the job record and the season's own calendar; keys are built by `etl.lake`. |

## 5. Maximum runtime, leases and stale-job recovery

* **Per invocation:** 600 s (Lambda hard limit for this function).
* **Per job:** the lock lease is `max_job_runtime_s` = 5,400 s (90 min). `recover_stale()` fails the job when the lease expires or when no heartbeat arrives for 900 s. It runs on every `GET /api/seasons` and `GET /api/jobs/{id}`, and from `scripts/job_ops.py recover`.
* **Messages for a failed or finished job** are acknowledged and ignored (`ignored_inactive`), so a stale job's leftover messages can never resume work.

### Operator recovery for an interrupted job

Scenarios: Lambda crash, timeout, account throttling, or a publish failure.

```bash
python scripts/job_ops.py status            # lock, active job, seasons, queue/DLQ depth
python scripts/job_ops.py recover           # fail stale jobs, release dangling locks
python scripts/job_ops.py finalize <job_id> # re-run validation + publish for a job stuck in finalisation
python scripts/job_ops.py fail <job_id> "reason"
python scripts/job_ops.py dlq [--redrive]   # inspect / move back dead-lettered messages
```

Afterwards press **Retry** in APEX, or `POST /api/jobs/<id>/retry`. Completed races are skipped (no re-download), and only the rest is redone.

## 6. Proposed EC2 design (not provisioned)

This is the shape to use if Lambda ever stops fitting. Costs are per job unless stated.

* **Launch:** the API (or an SQS-triggered Lambda) calls `RunInstances` from a launch template:
  * t4g.small, Amazon Linux 2023 arm64;
  * 8 GB gp3 root volume with `DeleteOnTermination: true`;
  * `InstanceInitiatedShutdownBehavior: terminate`;
  * IMDSv2 required;
  * instance profile = the same `WorkerRole` permissions.
* **Bootstrap (user data):**
  * install the pinned wheels from an S3 artifact, or bake an AMI (snapshot storage ≈ $0.05/GB-month extra);
  * run `python -m app.ec2_poller`, a loop over SQS `ReceiveMessage` calling the same `SeasonWorker.handle()`;
  * schedule `shutdown -h +100` at boot as a hard stop.
* **Networking:** a public subnet with an auto-assigned IPv4 ($0.005/h) and a security group with no inbound rules. NAT is rejected (~$33/month).
* **Stop policy:**
  * the poller exits when the queue has been empty for 5 minutes and no job holds the lock, then shuts down, which terminates the instance;
  * a CloudWatch alarm on instance age above 2 h notifies;
  * operator recovery terminates by tag.
* **Cost per 2024 job (~0.5 h):**
  * $0.0084 instance;
  * $0.0025 IPv4;
  * ~$0.0001 EBS (8 GB for 0.5 h);
  * **≈ $0.011, credit-funded, plus nothing persistent** (option B).
* Option A (stop instead of terminate) would add **≈ $0.64/month** for the retained volume, even with no jobs.

Deploying this needs (1) explicit cost approval and (2) moving `AWS::EC2::LaunchTemplate` / instance types onto the cost-guard allowlist deliberately. The cost guard refuses both today.
