"""Compare on-demand unit prices for this project's services across candidate Regions.

Uses the AWS Price List Query API (read-only, no charge) so the region decision in
docs/region-comparison.md can be re-derived at any time:

    python scripts/compare_region_pricing.py --regions us-east-1 us-east-2 ap-south-1

Output is a Markdown table written to stdout (and optionally to --output).
"""

from __future__ import annotations

import argparse
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import boto3

logger = logging.getLogger(__name__)

# The Price List API is only served from a few endpoints; us-east-1 is one of them.
PRICING_ENDPOINT_REGION = "us-east-1"


@dataclass(frozen=True)
class PriceItem:
    label: str
    service_code: str
    # Regex applied to the usagetype after stripping the regional prefix (e.g. "APS3-").
    usage_type_pattern: str
    # Regex applied to the price-dimension description to pick the right tier.
    description_pattern: str = ".*"


PRICE_ITEMS: tuple[PriceItem, ...] = (
    PriceItem("S3 Standard storage (first 50 TB), per GB-month", "AmazonS3",
              r"^TimedStorage-ByteHrs$", r"first 50 TB"),
    PriceItem("S3 PUT/COPY/POST/LIST, per 1,000 requests", "AmazonS3", r"^Requests-Tier1$"),
    PriceItem("S3 GET and other, per 10,000 requests", "AmazonS3", r"^Requests-Tier2$"),
    PriceItem("Lambda requests (arm64), per 1M", "AWSLambda", r"^Request-ARM$"),
    PriceItem("Lambda compute (arm64, tier 1), per GB-second", "AWSLambda",
              r"^Lambda-GB-Second-ARM$", r"Tier-1"),
    PriceItem("DynamoDB provisioned WCU-hour beyond free tier", "AmazonDynamoDB",
              r"^WriteCapacityUnit-Hrs$", r"beyond the free tier"),
    PriceItem("DynamoDB provisioned RCU-hour beyond free tier", "AmazonDynamoDB",
              r"^ReadCapacityUnit-Hrs$", r"beyond the free tier"),
    PriceItem("DynamoDB storage beyond 25 GB, per GB-month", "AmazonDynamoDB",
              r"^TimedStorage-ByteHrs$", r"beyond"),
    PriceItem("CloudWatch Logs ingestion (Standard), per GB", "AmazonCloudWatch",
              r"^DataProcessing-Bytes$", r"Standard log class"),
    PriceItem("CloudWatch Logs storage, per GB-month", "AmazonCloudWatch",
              r"^TimedStorage-ByteHrs$", r"log storage"),
    PriceItem("CloudWatch standard alarm, per alarm-month", "AmazonCloudWatch",
              r"^CW:AlarmMonitorUsage$", r"standard resolution"),
    # SQS usage types are named inconsistently across Regions (Requests-RBP vs
    # APS3-Requests-Tier1), so match on the description instead.
    PriceItem("SQS standard requests, per 1M (after free tier)", "AWSQueueService",
              r"^Requests(-RBP|-Tier1)$", r"standard requests in Tier1"),
)

# Multipliers so the table shows human-friendly units.
UNIT_MULTIPLIER = {
    "S3 PUT/COPY/POST/LIST, per 1,000 requests": 1_000,
    "S3 GET and other, per 10,000 requests": 10_000,
    "Lambda requests (arm64), per 1M": 1_000_000,
    "SQS standard requests, per 1M (after free tier)": 1_000_000,
}

_REGION_PREFIX = re.compile(r"^[A-Z]{3}\d?-")


def _strip_region_prefix(usage_type: str) -> str:
    return _REGION_PREFIX.sub("", usage_type)


def fetch_price(client, item: PriceItem, region: str) -> float | None:
    """Return the first non-zero USD unit price matching the item, or None."""
    paginator = client.get_paginator("get_products")
    pages = paginator.paginate(
        ServiceCode=item.service_code,
        Filters=[{"Type": "TERM_MATCH", "Field": "regionCode", "Value": region}],
    )
    for page in pages:
        for raw in page["PriceList"]:
            product = json.loads(raw)
            usage_type = _strip_region_prefix(product["product"]["attributes"].get("usagetype", ""))
            if not re.search(item.usage_type_pattern, usage_type):
                continue
            for term in product["terms"].get("OnDemand", {}).values():
                for dimension in term["priceDimensions"].values():
                    if not re.search(item.description_pattern, dimension["description"]):
                        continue
                    price = float(dimension["pricePerUnit"].get("USD", "0"))
                    if price > 0:
                        return price
    logger.warning("No price found for %s in %s", item.label, region)
    return None


def build_table(regions: list[str]) -> str:
    client = boto3.client("pricing", region_name=PRICING_ENDPOINT_REGION)
    header = "| Item | " + " | ".join(regions) + " |"
    divider = "|---|" + "---|" * len(regions)
    rows = [header, divider]
    for item in PRICE_ITEMS:
        multiplier = UNIT_MULTIPLIER.get(item.label, 1)
        cells = []
        for region in regions:
            price = fetch_price(client, item, region)
            cells.append("n/a" if price is None else f"${price * multiplier:.10g}")
        rows.append(f"| {item.label} | " + " | ".join(cells) + " |")
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"_Generated {generated} from the AWS Price List Query API._\n\n" + "\n".join(rows) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--regions", nargs="+", default=["us-east-1", "us-east-2", "ap-south-1"])
    parser.add_argument("--output", type=Path, help="Optional Markdown file to write")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    table = build_table(args.regions)
    print(table)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(table, encoding="utf-8")
        logger.info("Wrote %s", args.output)


if __name__ == "__main__":
    main()
