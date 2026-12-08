"""Operator recovery for season jobs (see docs/ec2-worker.md and docs/disaster-recovery.md).

    python scripts/job_ops.py status                  # lock, active job, seasons, queue/DLQ depth
    python scripts/job_ops.py recover                 # fail stale jobs, release dangling locks
    python scripts/job_ops.py fail <job_id> "reason"  # stop a job (pending messages are then ignored)
    python scripts/job_ops.py finalize <job_id>       # re-run validation + publish for an interrupted job
    python scripts/job_ops.py dlq [--redrive]         # inspect (or move back) dead-lettered job messages

Every action is logged to docs/evidence/deployment-log.md. Nothing here deletes data.
"""

from __future__ import annotations

import argparse
import json
import sys

from _common import Names, append_evidence, load_config, setup_logging
from _cfn import stack_outputs

from etl.aws import client
from etl.jobs import JobStore, SeasonPolicy, public_job, valid_job_id


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("status")
    sub.add_parser("recover")
    fail = sub.add_parser("fail")
    fail.add_argument("job_id")
    fail.add_argument("reason")
    fin = sub.add_parser("finalize")
    fin.add_argument("job_id")
    dlq = sub.add_parser("dlq")
    dlq.add_argument("--redrive", action="store_true")
    args = parser.parse_args()
    setup_logging()
    config = load_config()
    names = Names(config)
    jobs = JobStore(names.status_table, client("dynamodb", names.region), SeasonPolicy.from_config(config))
    outputs = stack_outputs(client("cloudformation", names.region), config["hosting"]["stack"])
    sqs = client("sqs", names.region)
    lines: list[str] = [f"command: python scripts/job_ops.py {' '.join(sys.argv[1:])}"]

    if getattr(args, "job_id", None) and not valid_job_id(args.job_id):
        print("invalid job id")
        return 1

    if args.action == "status":
        lock = jobs.get_lock()
        lines.append(f"lock: {json.dumps(lock, default=str) if lock else 'free'}")
        for season, item in sorted(jobs.list_seasons().items()):
            lines.append(f"season {season}: {item.get('status')} data={item.get('data_status')} "
                         f"races={item.get('races_available')}/{item.get('races_expected')} last_job={item.get('last_job_id')}")
        for job in jobs.list_jobs(limit=5):
            view = public_job(job)
            lines.append(f"job {view['job_id']}: {view['status']} {view['race_states']} errors={view['errors'][:1]}")
        for name, url in (("queue", outputs["JobQueueUrl"]), ("dlq", outputs["JobDlqUrl"])):
            attrs = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=[
                "ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"])["Attributes"]
            lines.append(f"{name}: visible={attrs['ApproximateNumberOfMessages']} "
                         f"in_flight={attrs['ApproximateNumberOfMessagesNotVisible']}")
    elif args.action == "recover":
        lines += jobs.recover_stale() or ["nothing to recover"]
    elif args.action == "fail":
        job = jobs.fail_job(args.job_id, f"stopped by operator: {args.reason}"[:300])
        lines.append(f"{args.job_id}: {job.get('status') if job else 'not found'}")
    elif args.action == "finalize":
        job = jobs.get_job(args.job_id)
        if not job or job.get("status") not in {"QUEUED", "RUNNING"}:
            print("job is not active; to republish a finished season use scripts/publish_site.py --season <year>")
            return 1
        # Clear the finalization claim of the interrupted attempt so a new one can run.
        client("dynamodb", names.region).update_item(
            TableName=names.status_table, Key={"dataset_id": {"S": f"job#{args.job_id}"}},
            UpdateExpression="REMOVE finalizing_at")
        sqs.send_message(QueueUrl=outputs["JobQueueUrl"], MessageBody=json.dumps(
            {"type": "finalize", "job_id": args.job_id}))
        lines.append(f"{args.job_id}: finalize message enqueued")
    elif args.action == "dlq":
        messages = sqs.receive_message(QueueUrl=outputs["JobDlqUrl"], MaxNumberOfMessages=10,
                                       VisibilityTimeout=30).get("Messages", [])
        for message in messages:
            lines.append(f"dead-lettered: {message['Body']}")
            if args.redrive:
                sqs.send_message(QueueUrl=outputs["JobQueueUrl"], MessageBody=message["Body"])
                sqs.delete_message(QueueUrl=outputs["JobDlqUrl"], ReceiptHandle=message["ReceiptHandle"])
                lines.append("  -> moved back to the job queue")
        if not messages:
            lines.append("job DLQ is empty")
    print("\n".join(lines))
    if args.action != "status":
        append_evidence(f"job ops: {args.action}", [names.masked(line) for line in lines])
    return 0


if __name__ == "__main__":
    sys.exit(main())
