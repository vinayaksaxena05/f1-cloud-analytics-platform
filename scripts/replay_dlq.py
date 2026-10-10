"""Inspect and replay ETL events that exhausted their retries (SQS dead-letter queue).

Lambda's on-failure destination stores the original S3 event plus the error.
Replay re-invokes the function synchronously with the manifest keys; because
processing is idempotent, replaying an event whose dataset already succeeded is
a no-op. A message is deleted only after its replay succeeds.

    python scripts/replay_dlq.py            # list only (default, safe)
    python scripts/replay_dlq.py --replay   # re-invoke and delete on success
"""

from __future__ import annotations

import argparse
import json
import sys
from urllib.parse import unquote_plus

from _common import Names, append_evidence, load_config, setup_logging

from etl.aws import client


def manifest_keys_from(record: dict) -> list[str]:
    event = record.get("requestPayload", {})
    keys = list(event.get("manifest_keys", []))
    keys += [unquote_plus(r["s3"]["object"]["key"]) for r in event.get("Records", []) if "s3" in r]
    return keys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--max", type=int, default=10)
    args = parser.parse_args()
    setup_logging()
    names = Names(load_config())
    sqs = client("sqs", names.region)
    lam = client("lambda", names.region)
    queue_url = sqs.get_queue_url(QueueName=names.dlq)["QueueUrl"]

    messages = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=min(args.max, 10),
                                   WaitTimeSeconds=2, VisibilityTimeout=120).get("Messages", [])
    lines = [f"dead-letter messages received: {len(messages)}"]
    for message in messages:
        record = json.loads(message["Body"])
        keys = manifest_keys_from(record)
        condition = record.get("requestContext", {}).get("condition")
        error = record.get("responsePayload", {}).get("errorMessage", "")[:200]
        lines.append(f"- keys={keys} condition={condition} error={error}")
        if not args.replay:
            continue
        response = lam.invoke(FunctionName=names.etl_function, InvocationType="RequestResponse",
                              Payload=json.dumps({"manifest_keys": keys}).encode())
        if "FunctionError" in response:
            lines.append(f"  replay FAILED: {response['Payload'].read()[:200]!r}; message kept")
            continue
        sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=message["ReceiptHandle"])
        lines.append(f"  replay OK: {json.loads(response['Payload'].read())}; message deleted")
    print("\n".join(lines))
    if args.replay:
        append_evidence("dlq replay", lines)
    return 0


if __name__ == "__main__":
    sys.exit(main())
