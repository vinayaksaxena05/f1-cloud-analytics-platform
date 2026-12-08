"""Deploy (or plan) the hosted-APEX stack: CloudFront + site bucket + API + season worker.

Builds and uploads the API and worker packages, then creates/updates the
``f1cap-hosting`` stack through a change set. The existing storage/network/app
stacks are only read (their names and outputs), never modified.

    python scripts/deploy_hosting.py --plan          # read-only: what would change
    python scripts/deploy_hosting.py                  # deploy (asks for typed confirmation)
    python scripts/deploy_hosting.py --selftest       # invoke the worker's import self-test

The operator token is generated on first deploy and written ONLY to
.apex/operator-token.txt (git-ignored). The stack receives its SHA-256.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import sys

from _cfn import TEMPLATES, deploy_stack, plan_stack, stack_outputs, stack_status
from _common import ROOT, Names, append_evidence, load_config, setup_logging
from package_lambda import build_zip, upload

from etl.aws import client

TOKEN_FILE = ROOT / ".apex" / "operator-token.txt"


def operator_token_hash(cfn, stack: str, rotate: bool) -> tuple[str, str]:
    """Return (sha256, note). Reuse the deployed hash unless asked to rotate."""
    if not rotate and stack_status(cfn, stack):
        params = {p["ParameterKey"]: p for p in cfn.describe_stacks(StackName=stack)["Stacks"][0]["Parameters"]}
        if "OperatorTokenSha256" in params and TOKEN_FILE.is_file():
            token = TOKEN_FILE.read_text(encoding="utf-8").strip()
            return hashlib.sha256(token.encode()).hexdigest(), "operator token unchanged"
    token = secrets.token_urlsafe(32)
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(token + "\n", encoding="utf-8")
    return hashlib.sha256(token.encode()).hexdigest(), f"new operator token written to {TOKEN_FILE.relative_to(ROOT)}"


def parameters(config: dict, names: Names, api_key: str, worker_key: str, token_hash: str) -> dict[str, str]:
    hosting, seasons, jobs, limits = config["hosting"], config["seasons"], config["jobs"], config["limits"]
    return {
        "EdgeMode": hosting.get("edge_mode", "cloudfront"),
        "DataBucketName": names.bucket, "SiteBucketName": hosting["site_bucket"].format(
            account_id=names.account_id, region=names.region),
        "StatusTableName": names.status_table, "EtlFunctionName": names.etl_function, "EtlDlqName": names.dlq,
        "AlertsTopicName": names.alerts_topic, "ApiFunctionName": hosting["api_function"],
        "WorkerFunctionName": hosting["worker_function"], "JobQueueName": hosting["job_queue"],
        "JobDlqName": hosting["job_dlq"], "ApiCodeS3Key": api_key, "WorkerCodeS3Key": worker_key,
        "OperatorTokenSha256": token_hash, "MinSeason": seasons["min_season"], "MaxSeason": seasons["max_season"],
        "ProtectedSeasons": ",".join(str(s) for s in seasons["protected"]),
        "PipelineVersion": seasons["pipeline_version"], "MaxJobsPerDay": jobs["max_jobs_per_day"],
        "MaxJobRuntimeSeconds": jobs["max_job_runtime_s"], "HeartbeatStaleSeconds": jobs["heartbeat_stale_s"],
        "WorkerConcurrency": jobs["worker_concurrency"], "RaceAttempts": jobs["race_attempts"],
        "WorkerMemoryMb": hosting["worker_memory_mb"], "WorkerTimeoutSeconds": hosting["worker_timeout_s"],
        "ApiMemoryMb": hosting["api_memory_mb"], "ApiTimeoutSeconds": hosting["api_timeout_s"],
        "LogRetentionDays": limits["log_retention_days"], "NoncurrentVersionDays": limits["noncurrent_version_days"],
        "CloudFrontDailyRequestAlarm": hosting["cloudfront_daily_request_alarm"],
    }


def selftest(config: dict, names: Names) -> int:
    response = client("lambda", names.region).invoke(
        FunctionName=config["hosting"]["worker_function"], Payload=json.dumps({"selftest": True}).encode())
    body = json.loads(response["Payload"].read())
    print(json.dumps(body, indent=2))
    ok = response.get("FunctionError") is None and body.get("selftest") == "ok"
    append_evidence("season worker self-test", [json.dumps(body, sort_keys=True), f"result={'PASS' if ok else 'FAIL'}"])
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--plan", action="store_true", help="read-only change-set plan")
    parser.add_argument("--yes", action="store_true", help="skip the typed confirmation")
    parser.add_argument("--rotate-token", action="store_true", help="generate a new operator token")
    parser.add_argument("--selftest", action="store_true", help="invoke the deployed worker's import self-test")
    args = parser.parse_args()
    setup_logging()
    config = load_config()
    names = Names(config)
    if args.selftest:
        return selftest(config, names)
    cfn = client("cloudformation", names.region)
    stack = config["hosting"]["stack"]
    for required in names.stacks.values():
        if stack_status(cfn, required) not in {"CREATE_COMPLETE", "UPDATE_COMPLETE"}:
            print(f"{required} is not deployed; deploy the platform first (scripts/deploy.py).")
            return 1

    api_zip, api_digest = build_zip("api")
    worker_zip, worker_digest = build_zip("worker")
    print(f"packages: api {len(api_zip) / 1024:.0f} KiB, worker {len(worker_zip) / 1048576:.1f} MiB zipped")

    if args.plan:
        from package_lambda import artifact_key
        token_hash = "0" * 64  # placeholder: the plan never needs the real hash
        changes = plan_stack(cfn, stack, TEMPLATES["hosting"], parameters(
            config, names, artifact_key(config, api_digest, "api"), artifact_key(config, worker_digest, "worker"),
            token_hash), names.tags, capabilities=["CAPABILITY_IAM"])
        print("HOSTING PLAN (read-only)")
        for change in changes:
            print(f"  {change['action']} {change['resource']} ({change['type']}) replacement={change['replacement'] or '-'}")
        append_evidence("hosting plan (read-only)", [f"{c['action']} {c['resource']} {c['type']}" for c in changes])
        return 0

    if not args.yes:
        edge = config["hosting"].get("edge_mode", "cloudfront")
        print(f"This creates/updates stack {stack} (edge mode {edge}): a PUBLIC "
              f"{'CloudFront' if edge == 'cloudfront' else 'Lambda function'} URL, a private site bucket, two Lambda\n"
              "functions, an SQS queue + DLQ and 4 alarms. See docs/cost-report.md (always-free + tiny S3).")
        if input("Type DEPLOY to continue: ").strip() != "DEPLOY":
            print("Nothing deployed.")
            return 1

    api_key = upload(config, api_zip, api_digest, "api")
    worker_key = upload(config, worker_zip, worker_digest, "worker")
    if config["jobs"].get("submission_enabled", True):
        token_hash, token_note = operator_token_hash(cfn, stack, args.rotate_token)
    else:
        token_hash, token_note = "", "season processing disabled (jobs.submission_enabled = false): no token deployed"
    log = [f"api package {api_key}", f"worker package {worker_key} ({len(worker_zip)} bytes)", token_note]
    log += deploy_stack(cfn, stack, TEMPLATES["hosting"], parameters(config, names, api_key, worker_key, token_hash),
                        names.tags, capabilities=["CAPABILITY_IAM"])
    outputs = stack_outputs(cfn, stack)
    log.append(f"site url {outputs['SiteUrl']}")
    for line in log:
        print(names.masked(line))
    append_evidence("deploy hosting", [names.masked(line) for line in log])
    print("\nNext: python scripts/publish_site.py --season 2025 && python scripts/deploy_site.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
