"""Runtime settings for the APEX API, derived from config/project.toml + environment.

Environment overrides (all optional):
    F1CAP_APEX_MODE         cloud (default) | demo
    F1CAP_TELEMETRY_SOURCE  directory containing <season>/<race>/telemetry/*.csv
    F1CAP_APEX_CACHE        local cache directory (default: data_cache)
    F1CAP_DEMO_LAKE         local lake used in demo mode (default: .apex/demo_lake)
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "config" / "project.toml"

MODES = ("cloud", "demo")


@dataclass(frozen=True)
class Settings:
    mode: str
    season: int
    region: str
    bucket_template: str
    status_table: str
    etl_function: str
    dlq: str
    alerts_topic: str
    alarm_prefix: str
    cache_dir: Path
    demo_lake: Path
    telemetry_source: Path
    calendar_csv: Path
    mirror_ttl_s: int = 600
    status_ttl_s: int = 30
    ops_ttl_s: int = 60

    @property
    def lake_root(self) -> Path:
        """Directory holding curated/ and processed/ for DuckDB."""
        return self.cache_dir if self.mode == "cloud" else self.demo_lake

    @property
    def data_source(self) -> str:
        return "aws-s3" if self.mode == "cloud" else "local-demo"

    def bucket(self, account_id: str) -> str:
        return self.bucket_template.format(account_id=account_id, region=self.region)


def load_settings() -> Settings:
    with CONFIG_PATH.open("rb") as handle:
        config = tomllib.load(handle)
    mode = os.environ.get("F1CAP_APEX_MODE", "cloud").strip().lower()
    if mode not in MODES:
        raise ValueError(f"F1CAP_APEX_MODE must be one of {MODES}, got {mode!r}")
    apex = config.get("apex", {})
    telemetry = Path(os.environ.get("F1CAP_TELEMETRY_SOURCE", apex.get("telemetry_source", "")))
    if not telemetry.is_absolute():
        telemetry = (ROOT / telemetry).resolve()
    return Settings(
        mode=mode,
        season=int(config["project"]["season"]),
        region=config["aws"]["region"],
        bucket_template=config["resources"]["bucket"],
        status_table=config["resources"]["status_table"],
        etl_function=config["resources"]["etl_function"],
        dlq=config["resources"]["dlq"],
        alerts_topic=config["resources"]["alerts_topic"],
        alarm_prefix=config["project"]["name"],
        cache_dir=Path(os.environ.get("F1CAP_APEX_CACHE", ROOT / "data_cache")),
        demo_lake=Path(os.environ.get("F1CAP_DEMO_LAKE", ROOT / ".apex" / "demo_lake")),
        telemetry_source=telemetry,
        calendar_csv=ROOT / "sample_data" / str(config["project"]["season"]) / "races.csv",
        mirror_ttl_s=int(apex.get("mirror_ttl_s", 600)),
        status_ttl_s=int(apex.get("status_ttl_s", 30)),
        ops_ttl_s=int(apex.get("ops_ttl_s", 60)),
    )
