"""Response models (OpenAPI-documented at /api/docs)."""

from __future__ import annotations

from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")

Source = Literal["aws-s3", "aws-dynamodb", "aws-ops", "local-telemetry", "local-demo", "aws-telemetry"]


class Meta(BaseModel):
    source: Source = Field(description="Where the data came from")
    verified: bool = Field(description="True only for data read from the deployed AWS platform or the local "
                                       "telemetry source; False for demo data")
    mode: Literal["cloud", "demo", "hosted"]
    generated_at: str
    synced_at: str | None = Field(None, description="When the local S3 mirror was last refreshed")
    cache_age_s: float | None = None
    stale: bool = Field(False, description="True when the latest refresh failed and older cached data is served")
    warning: str | None = None
    total: int | None = None
    limit: int | None = None
    offset: int | None = None


class Envelope(BaseModel, Generic[T]):
    data: T
    meta: Meta


class ErrorBody(BaseModel):
    error: str
    code: str
    message: str


class SeasonSummary(BaseModel):
    season: int
    races_in_calendar: int
    races_processed: int
    drivers: int
    teams: int
    laps: int
    clean_laps: int
    pit_stops: int
    leader: dict[str, Any] | None
    constructor_leader: dict[str, Any] | None
    latest_race: dict[str, Any] | None
    last_processed_at: str | None


class RaceListItem(BaseModel):
    race_id: str
    round: int
    name: str
    country: str
    location: str
    event_date: str
    event_format: str = ""
    processed: bool
    winner: str | None = None
    winner_team: str | None = None
    pole: str | None = None
    rainfall: bool | None = None
    laps: int | None = None


class RunStatus(BaseModel):
    dataset_id: str
    status: str
    attempts: int | None = None
    rows_in: int | None = None
    rows_rejected: int | None = None
    duration_ms: int | None = None
    objects_written: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    updated_at: str | None = None
    input_fingerprint: str | None = None
    quality_warnings: list[str] = []
    errors: list[str] = []
    stats: dict[str, Any] = {}


class DatasetInfo(BaseModel):
    name: str
    zone: Literal["curated", "processed"]
    description: str
    grain: list[str]
    columns: list[dict[str, str]]
    partitions: list[str]
    objects: int
    bytes: int
    rows: int
    last_modified: str | None
    produced_by: str
    validation: str


class LapTrace(BaseModel):
    race_id: str
    driver: str
    lap: int
    lap_time_s: float | None
    compound: str | None
    tyre_life: int | None
    samples_total: int
    samples_returned: int
    lap_distance_m: float
    max_speed_kph: float
    cached: bool
    trace: dict[str, list[float | int | None]]
