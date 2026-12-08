"""Emergency stop for public traffic and compute (alarms notify; they do not stop usage).

    python scripts/site_kill_switch.py --status
    python scripts/site_kill_switch.py --disable
    python scripts/site_kill_switch.py --enable

cloudfront edge mode: disables the CloudFront distribution (all viewer requests
stop within minutes).
lambda-url edge mode (interim): sets the public API function's reserved
concurrency to 0, so every request is throttled (HTTP 429) without running code.

Both modes also disable the worker's SQS trigger. --enable re-enables only the
public entry point: the worker trigger is job-driven (the API enables it when it
accepts a job). Nothing is deleted.
"""

from __future__ import annotations

import argparse
import sys

from _common import Names, append_evidence, load_config, setup_logging
from _cfn import stack_outputs

from etl.aws import client


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--status", action="store_true")
    group.add_argument("--disable", action="store_true")
    group.add_argument("--enable", action="store_true")
    args = parser.parse_args()
    setup_logging()
    config = load_config()
    names = Names(config)
    outputs = stack_outputs(client("cloudformation", names.region), config["hosting"]["stack"])
    lam = client("lambda", names.region)
    api = config["hosting"]["api_function"]
    mappings = lam.list_event_source_mappings(FunctionName=config["hosting"]["worker_function"])["EventSourceMappings"]
    lines = [f"edge mode {outputs.get('EdgeMode', 'cloudfront')}"]

    distribution = None
    if outputs.get("DistributionId"):
        cloudfront = client("cloudfront")
        distribution = cloudfront.get_distribution_config(Id=outputs["DistributionId"])
        lines.append(f"distribution enabled={distribution['DistributionConfig']['Enabled']}")
    else:
        reserved = lam.get_function_concurrency(FunctionName=api).get("ReservedConcurrentExecutions")
        lines.append(f"public API function {'THROTTLED (reserved concurrency 0)' if reserved == 0 else 'serving'}")
    lines += [f"worker trigger {m['UUID'][:8]} state={m['State']}" for m in mappings]

    if not args.status:
        enabled = bool(args.enable)
        if distribution is not None:
            body = distribution["DistributionConfig"]
            if body["Enabled"] != enabled:
                body["Enabled"] = enabled
                cloudfront.update_distribution(Id=outputs["DistributionId"], IfMatch=distribution["ETag"],
                                               DistributionConfig=body)
        elif enabled:
            lam.delete_function_concurrency(FunctionName=api)
        else:
            lam.put_function_concurrency(FunctionName=api, ReservedConcurrentExecutions=0)
        if not enabled:
            for mapping in mappings:
                lam.update_event_source_mapping(UUID=mapping["UUID"], Enabled=False)
        lines.append(f"{'ENABLED' if enabled else 'DISABLED'}: public entry point"
                     f"{'' if enabled else ' and worker trigger'} (CloudFront takes minutes to propagate; "
                     "a Lambda throttle applies immediately)")
    print("\n".join(lines))
    if not args.status:
        append_evidence("site kill switch", lines)
    return 0


if __name__ == "__main__":
    sys.exit(main())
