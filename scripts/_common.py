"""Shared helpers for operational scripts: config, resource names, evidence log."""

from __future__ import annotations

import logging
import os
import sys
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from etl.aws import enable_sdk_retries  # noqa: E402  (needs ROOT on sys.path)

# Scripts make many unwrapped API calls; let botocore retry transient failures.
enable_sdk_retries()

CONFIG_PATH = ROOT / "config" / "project.toml"
EVIDENCE_LOG = ROOT / "docs" / "evidence" / "deployment-log.md"
# Override with F1CAP_LOCAL_LAKE to run against a scratch directory.
LOCAL_LAKE = Path(os.environ.get("F1CAP_LOCAL_LAKE", ROOT / "local_lake"))
LOCAL_STATUS = LOCAL_LAKE / "_status" / "pipeline_runs.json"
SAMPLE_DATA = ROOT / "sample_data"


def load_config() -> dict:
    with CONFIG_PATH.open("rb") as handle:
        return tomllib.load(handle)


def mask_account(account_id: str) -> str:
    return f"{account_id[:4]}****{account_id[-4:]}" if len(account_id) == 12 else account_id


@dataclass
class Names:
    """Resolved resource names for the active AWS account."""

    config: dict

    @cached_property
    def account_id(self) -> str:
        from etl.aws import client
        return client("sts", self.region).get_caller_identity()["Account"]

    @property
    def region(self) -> str:
        return self.config["aws"]["region"]

    @property
    def bucket(self) -> str:
        return self.config["resources"]["bucket"].format(account_id=self.account_id, region=self.region)

    def __getattr__(self, item: str) -> str:
        resources = self.__dict__["config"]["resources"]
        if item in resources:
            return resources[item]
        raise AttributeError(item)

    @property
    def stacks(self) -> dict[str, str]:
        return self.config["stacks"]

    @property
    def tags(self) -> dict[str, str]:
        return self.config["tags"]

    def masked(self, text: str) -> str:
        """Mask the account id wherever it appears (bucket names, ARNs)."""
        return text.replace(self.account_id, mask_account(self.account_id))


def append_evidence(title: str, lines: list[str]) -> None:
    """Append a timestamped entry to the deployment evidence log (never secrets)."""
    EVIDENCE_LOG.parent.mkdir(parents=True, exist_ok=True)
    if not EVIDENCE_LOG.exists():
        EVIDENCE_LOG.write_text(
            "# Deployment Evidence Log\n\nAppended automatically by the scripts in `scripts/`. "
            "Account IDs are masked. Entries are never edited after the fact.\n",
            encoding="utf-8",
        )
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    body = "\n".join(lines)
    with EVIDENCE_LOG.open("a", encoding="utf-8") as handle:
        handle.write(f"\n## {stamp} - {title}\n\n```text\n{body}\n```\n")


def setup_logging(verbose: bool = False) -> None:
    from etl.observability import configure_logging
    configure_logging("DEBUG" if verbose else "INFO")
    logging.getLogger("etl").setLevel(logging.DEBUG if verbose else logging.INFO)
