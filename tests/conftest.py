from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

SAMPLE_DATA = ROOT / "sample_data"
SEASON = 2025

LIVE = os.environ.get("F1CAP_LIVE_TESTS") == "1"

if not LIVE:
    # Unit tests must never pick up real credentials or hit real endpoints.
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        os.environ[name] = "testing"
    os.environ["AWS_DEFAULT_REGION"] = "us-east-1"
    os.environ.pop("AWS_PROFILE", None)


def pytest_collection_modifyitems(config, items):
    skip_live = pytest.mark.skip(reason="live AWS test: set F1CAP_LIVE_TESTS=1 to run")
    for item in items:
        if "live" in item.keywords and not LIVE:
            item.add_marker(skip_live)


def make_lap(
    driver: str = "VER",
    lap: int = 2,
    time: float | None = 90.0,
    compound: str | None = "MEDIUM",
    life: int | None = None,
    stint: int | None = 1,
    pit_in: float | None = None,
    pit_out: float | None = None,
    status: str = "1",
    deleted: bool = False,
    team: str = "Red Bull Racing",
    number: int = 1,
) -> dict[str, Any]:
    """A typed lap row as produced by etl.validation (contract column names)."""
    return {
        "Driver": driver, "DriverNumber": number, "Team": team, "LapNumber": lap,
        "LapTime": time, "Stint": stint, "Compound": compound,
        "TyreLife": life if life is not None else lap, "FreshTyre": True,
        "PitInTime": pit_in, "PitOutTime": pit_out, "Sector1Time": None, "Sector2Time": None,
        "Sector3Time": None, "TrackStatus": status, "Position": 1, "Deleted": deleted,
        "IsAccurate": True,
    }


@pytest.fixture
def sample_lake(tmp_path):
    """A local data lake with the three sample races ingested (raw zone only)."""
    from etl.ingest import ingest_race, load_calendar
    from etl.storage import LocalStorage

    storage = LocalStorage(tmp_path / "lake")
    calendar = load_calendar(SAMPLE_DATA / str(SEASON) / "races.csv")
    for race_id in ("australian", "monaco", "abu_dhabi"):
        result = ingest_race(storage, SAMPLE_DATA / str(SEASON), SEASON, calendar[race_id], 20 * 1024 * 1024)
        assert result.status == "uploaded", result.errors
    return storage
