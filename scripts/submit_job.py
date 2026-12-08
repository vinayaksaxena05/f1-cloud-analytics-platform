"""Submit or inspect a season job through the PUBLIC hosted endpoint (CloudFront -> OAC -> Lambda).

Sends exactly the request the APEX frontend sends (JSON body, its SHA-256 in
x-amz-content-sha256, the operator token in X-Apex-Operator-Token). The token is
read from .apex/operator-token.txt and is never printed.

    python scripts/submit_job.py --season 2024
    python scripts/submit_job.py --watch <job_id>          # poll until finished
    python scripts/submit_job.py --season 2024 --token-file other.txt
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from _common import ROOT, Names, append_evidence, load_config, setup_logging
from _cfn import stack_outputs

from etl.aws import client

TOKEN_FILE = ROOT / ".apex" / "operator-token.txt"


def request(url: str, method: str = "GET", body: dict | None = None, token: str | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
        headers["x-amz-content-sha256"] = hashlib.sha256(data).hexdigest()
    if token:
        headers["X-Apex-Operator-Token"] = token
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def summarize(job: dict) -> str:
    done = job["races_succeeded"] + job["races_failed"]
    expected = job["races_expected"]
    return (f"{job['job_id']} {job['status']} races {done}/{expected if expected is not None else '?'} "
            f"states={job['race_states']} errors={job['errors'][:2]}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--season", type=int)
    parser.add_argument("--no-telemetry", action="store_true")
    parser.add_argument("--watch", metavar="JOB_ID")
    parser.add_argument("--token-file", type=Path, default=TOKEN_FILE)
    parser.add_argument("--interval", type=int, default=30)
    args = parser.parse_args()
    setup_logging()
    config = load_config()
    names = Names(config)
    site = stack_outputs(client("cloudformation", names.region), config["hosting"]["stack"])["SiteUrl"].rstrip("/")
    lines = []

    job_id = args.watch
    if args.season:
        token = args.token_file.read_text(encoding="utf-8").strip()
        status, body = request(f"{site}/api/jobs", "POST",
                               {"season": args.season, "include_telemetry": not args.no_telemetry}, token)
        lines.append(f"POST /api/jobs season={args.season} -> HTTP {status}")
        if status != 202:
            lines.append(json.dumps(body))
            print("\n".join(lines))
            append_evidence("job submission via public endpoint", lines)
            return 1
        job_id = body["data"]["job_id"]
        lines.append(summarize(body["data"]))
        print("\n".join(lines))
        append_evidence("job submission via public endpoint", lines)
    if not job_id:
        parser.error("--season or --watch is required")

    started = time.monotonic()
    while True:
        status, body = request(f"{site}/api/jobs/{job_id}")
        if status != 200:
            print(f"HTTP {status}: {body}")
            return 1
        job = body["data"]
        print(f"[{int(time.monotonic() - started):>5}s] {summarize(job)}", flush=True)
        if job["status"] in {"SUCCEEDED", "PARTIAL", "FAILED"}:
            final = [summarize(job), f"requested {job['requested_at']} started {job['started_at']} "
                     f"completed {job['completed_at']}",
                     f"validation: {json.dumps({k: (job['validation'] or {}).get(k) for k in ('passed', 'warnings', 'failures')})}"]
            final += [f"  {r['round']:>2} {r['race_id']:<16} {r['status']:<9} {r.get('duration_s', '')}s "
                      f"sessions={r.get('sessions')} telemetry={r.get('telemetry')} {r.get('error') or ''}"
                      for r in job["races"]]
            print("\n".join(final))
            append_evidence(f"job {job_id} finished", final)
            return 0 if job["status"] == "SUCCEEDED" else 1
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
