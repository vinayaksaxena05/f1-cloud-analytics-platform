"""Pure transformations from validated raw rows to processed and curated datasets.

No I/O happens here: functions take typed rows (see ``etl.validation``) and return
lists of dicts whose keys follow the schemas in ``etl.schemas``. Output ordering is
deterministic so reruns over the same input produce byte-identical files.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any

from etl.schemas import CURATED_SCHEMAS, KNOWN_COMPOUNDS, UNKNOWN_COMPOUND

GREEN_FLAG_STATUS = "1"
# Laps slower than this multiple of the fastest green-flag lap *in the same
# conditions* (slick vs wet-weather tyres) are treated as outliers: traffic,
# damage, slow laps behind incidents not captured by TrackStatus. 110% rather
# than the sporting 107% so heavy-fuel opening stints are not discarded; per
# condition class so a mixed-weather race does not discard every wet lap.
OUTLIER_FACTOR = 1.10
WET_COMPOUNDS = frozenset({"INTERMEDIATE", "WET"})
MIN_CLEAN_LAPS_FOR_PACE = 5
MIN_CLEAN_LAPS_FOR_DEGRADATION = 5
# Pit-lane times outside this window are almost always red-flag stoppages or
# retirements in the pit lane, not pit stops; they are kept as stops with a null
# duration rather than dropped.
PIT_LANE_TIME_RANGE_S = (5.0, 120.0)

PROCESSED_LAPS_COLUMNS: tuple[str, ...] = (
    "season", "round", "race_id", "driver", "driver_number", "team", "lap_number",
    "lap_time_s", "sector1_s", "sector2_s", "sector3_s", "tyre_stint", "source_stint", "compound",
    "tyre_life", "fresh_tyre", "track_status", "position", "is_clean_lap",
    "exclusion_reason",
)


@dataclass(frozen=True)
class RaceContext:
    season: int
    round: int
    race_id: str

    def key(self) -> dict[str, Any]:
        return {"season": self.season, "round": self.round, "race_id": self.race_id}


@dataclass
class TransformResult:
    processed_laps: list[dict[str, Any]]
    curated: dict[str, list[dict[str, Any]]]
    stats: dict[str, int]


def normalise_compound(value: str | None) -> str:
    if value is None:
        return UNKNOWN_COMPOUND
    text = value.strip().upper()
    return text if text in KNOWN_COMPOUNDS else UNKNOWN_COMPOUND


def _round(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


def condition_class(compound: str | None) -> str:
    return "wet" if normalise_compound(compound) in WET_COMPOUNDS else "dry"


def _exclusion_reason(lap: dict[str, Any], outlier_threshold: float | None) -> str | None:
    """Why a lap is not representative of race pace (None = clean)."""
    if lap["LapTime"] is None:
        return "no_lap_time"
    if lap["LapNumber"] == 1:
        return "opening_lap"
    if lap["PitInTime"] is not None or lap["PitOutTime"] is not None:
        return "pit_lap"
    if lap["Deleted"] is True:
        return "deleted"
    if (lap["TrackStatus"] or "") != GREEN_FLAG_STATUS:
        return "not_green_flag"
    if outlier_threshold is not None and lap["LapTime"] > outlier_threshold:
        return "slow_outlier"
    return None


def build_processed_laps(laps: list[dict[str, Any]], ctx: RaceContext) -> list[dict[str, Any]]:
    # First pass without the outlier rule: fastest representative lap per condition class.
    fastest: dict[str, float] = {}
    for lap in laps:
        if _exclusion_reason(lap, outlier_threshold=None) is None:
            cls = condition_class(lap["Compound"])
            fastest[cls] = min(fastest.get(cls, lap["LapTime"]), lap["LapTime"])

    tyre_stints = assign_tyre_stints(laps)
    processed = []
    for lap in sorted(laps, key=lambda row: (row["Driver"], row["LapNumber"])):
        best = fastest.get(condition_class(lap["Compound"]))
        reason = _exclusion_reason(lap, best * OUTLIER_FACTOR if best is not None else None)
        processed.append({
            **ctx.key(),
            "driver": lap["Driver"],
            "driver_number": lap["DriverNumber"],
            "team": lap["Team"],
            "lap_number": lap["LapNumber"],
            "lap_time_s": _round(lap["LapTime"], 3),
            "sector1_s": _round(lap["Sector1Time"], 3),
            "sector2_s": _round(lap["Sector2Time"], 3),
            "sector3_s": _round(lap["Sector3Time"], 3),
            "tyre_stint": tyre_stints[(lap["Driver"], lap["LapNumber"])],
            "source_stint": lap["Stint"],
            "compound": normalise_compound(lap["Compound"]),
            "tyre_life": lap["TyreLife"],
            "fresh_tyre": lap["FreshTyre"],
            "track_status": lap["TrackStatus"],
            "position": lap["Position"],
            "is_clean_lap": reason is None,
            "exclusion_reason": reason,
        })
    return processed


def build_driver_race_pace(processed: list[dict[str, Any]], ctx: RaceContext) -> list[dict[str, Any]]:
    by_driver: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for lap in processed:
        by_driver[lap["driver"]].append(lap)

    all_clean = [lap["lap_time_s"] for lap in processed if lap["is_clean_lap"]]
    if not all_clean:
        return []
    race_median = statistics.median(all_clean)

    rows = []
    for driver in sorted(by_driver):
        laps = by_driver[driver]
        clean = [lap["lap_time_s"] for lap in laps if lap["is_clean_lap"]]
        if len(clean) < MIN_CLEAN_LAPS_FOR_PACE:
            continue
        mean = statistics.fmean(clean)
        std = statistics.stdev(clean)
        teams = Counter(lap["team"] for lap in laps if lap["team"])
        rows.append({
            **ctx.key(),
            "driver": driver,
            "team": teams.most_common(1)[0][0] if teams else None,
            "laps_total": len(laps),
            "clean_laps": len(clean),
            "median_lap_s": round(statistics.median(clean), 3),
            "mean_lap_s": round(mean, 3),
            "fastest_lap_s": round(min(clean), 3),
            "lap_std_s": round(std, 3),
            "consistency_cv": round(std / mean, 5),
            "relative_pace": round(statistics.median(clean) / race_median, 5),
            "gap_to_best_median_s": None,  # filled below once all medians are known
        })
    if rows:
        best = min(row["median_lap_s"] for row in rows)
        for row in rows:
            row["gap_to_best_median_s"] = round(row["median_lap_s"] - best, 3)
    return rows


def is_pit_transit(in_lap: dict[str, Any], out_lap: dict[str, Any]) -> bool:
    """Consecutive laps where the car entered the pit lane and came out again."""
    return (
        in_lap["PitInTime"] is not None
        and out_lap["PitOutTime"] is not None
        and out_lap["LapNumber"] == in_lap["LapNumber"] + 1
    )


def tyres_changed(in_lap: dict[str, Any], out_lap: dict[str, Any]) -> bool | None:
    """Whether tyres were changed during a pit transit (None = cannot tell).

    FastF1's ``Stint`` increments on *any* pit-lane transit, including the field
    being routed through the pit lane under a safety car (2025 Australian GP laps
    2-4) where tyres are not changed, so it is not used. A real change shows as a
    compound change or TyreLife not advancing by exactly one lap: a reset to a
    new set, or a jump onto a used set (2025 Monaco, SAI lap 53: life 5 -> 9).
    A drive-through keeps advancing (Monaco, RUS lap 62: 9 -> 10).
    """
    before, after = normalise_compound(in_lap["Compound"]), normalise_compound(out_lap["Compound"])
    if UNKNOWN_COMPOUND not in (before, after) and before != after:
        return True
    if in_lap["TyreLife"] is not None and out_lap["TyreLife"] is not None:
        return out_lap["TyreLife"] - in_lap["TyreLife"] != 1
    return None


def drivers_with_incomplete_tyre_data(laps: list[dict[str, Any]]) -> set[str]:
    """Drivers with any lap missing compound or tyre life in this race.

    Their remaining tyre fields are not trustworthy either: in 2025 Miami the
    recovered data shows pit transits with tyre life still counting up, so for
    these drivers every pit transit is treated as a stop (tyre change unknown).
    """
    return {
        lap["Driver"] for lap in laps
        if normalise_compound(lap["Compound"]) == UNKNOWN_COMPOUND or lap["TyreLife"] is None
    }


def _transit_tyre_change(in_lap: dict[str, Any], out_lap: dict[str, Any], untrusted: set[str]) -> bool | None:
    return None if in_lap["Driver"] in untrusted else tyres_changed(in_lap, out_lap)


def assign_tyre_stints(laps: list[dict[str, Any]]) -> dict[tuple[str, int], int]:
    """Number each driver's tyre sets 1..n in lap order -> {(driver, lap): stint}.

    A new stint starts only at a pit transit where tyres changed. When tyre data
    is missing at a transit (e.g. 2025 Miami laps 1-24) the transit is assumed to
    be a stop, because the large majority of pit transits are.
    """
    untrusted = drivers_with_incomplete_tyre_data(laps)
    by_driver: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for lap in laps:
        by_driver[lap["Driver"]].append(lap)
    stints: dict[tuple[str, int], int] = {}
    for driver, driver_laps in by_driver.items():
        driver_laps.sort(key=lambda lap: lap["LapNumber"])
        stint = 1
        for index, lap in enumerate(driver_laps):
            previous = driver_laps[index - 1] if index else None
            if (previous and is_pit_transit(previous, lap)
                    and _transit_tyre_change(previous, lap, untrusted) is not False):
                stint += 1
            stints[(driver, lap["LapNumber"])] = stint
    return stints


def build_tyre_stints(processed: list[dict[str, Any]], ctx: RaceContext) -> list[dict[str, Any]]:
    stints: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for lap in processed:
        stints[(lap["driver"], lap["tyre_stint"])].append(lap)

    rows = []
    for (driver, stint) in sorted(stints):
        laps = sorted(stints[(driver, stint)], key=lambda lap: lap["lap_number"])
        clean = [lap for lap in laps if lap["is_clean_lap"]]
        compounds = Counter(lap["compound"] for lap in laps)
        degradation = None
        if len(clean) >= MIN_CLEAN_LAPS_FOR_DEGRADATION:
            x = [float(lap["tyre_life"] if lap["tyre_life"] is not None else lap["lap_number"]) for lap in clean]
            y = [lap["lap_time_s"] for lap in clean]
            if len(set(x)) > 1:
                degradation = round(statistics.linear_regression(x, y).slope, 4)
        rows.append({
            **ctx.key(),
            "driver": driver,
            "stint": stint,
            "compound": compounds.most_common(1)[0][0],
            "start_lap": laps[0]["lap_number"],
            "end_lap": laps[-1]["lap_number"],
            "laps": len(laps),
            "clean_laps": len(clean),
            "fresh_tyre": laps[0]["fresh_tyre"],
            "avg_clean_lap_s": round(statistics.fmean(l["lap_time_s"] for l in clean), 3) if clean else None,
            "degradation_s_per_lap": degradation,
        })
    return rows


def build_pit_stops(laps: list[dict[str, Any]], ctx: RaceContext) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """A stop is a pit transit (in-lap + out-lap) where tyres changed.

    Transits without a tyre change (drive-through penalties, the field routed
    through the pit lane under a safety car) are not stops; they are counted in
    the returned stats so the exclusion is visible. Transits with unknown tyre
    data are kept as stops with ``tyre_data_known = false``.
    """
    untrusted = drivers_with_incomplete_tyre_data(laps)
    by_driver: dict[str, dict[int, dict[str, Any]]] = defaultdict(dict)
    for lap in laps:
        by_driver[lap["Driver"]][lap["LapNumber"]] = lap

    rows = []
    stats = {"pit_lane_passes_without_tyre_change": 0, "pit_stops_with_unknown_tyres": 0}
    for driver in sorted(by_driver):
        driver_laps = by_driver[driver]
        stop_number = 0
        for lap_number in sorted(driver_laps):
            lap = driver_laps[lap_number]
            next_lap = driver_laps.get(lap_number + 1)
            if next_lap is None or not is_pit_transit(lap, next_lap):
                continue
            changed = _transit_tyre_change(lap, next_lap, untrusted)
            if changed is False:
                stats["pit_lane_passes_without_tyre_change"] += 1
                continue
            if changed is None:
                stats["pit_stops_with_unknown_tyres"] += 1
            stop_number += 1
            duration = next_lap["PitOutTime"] - lap["PitInTime"]
            low, high = PIT_LANE_TIME_RANGE_S
            rows.append({
                **ctx.key(),
                "driver": driver,
                "stop_number": stop_number,
                "in_lap": lap_number,
                "compound_before": normalise_compound(lap["Compound"]),
                "compound_after": normalise_compound(next_lap["Compound"]),
                "pit_lane_time_s": round(duration, 3) if low <= duration <= high else None,
                "tyre_data_known": changed is not None,
            })
    return rows, stats


def build_race_results(results: list[dict[str, Any]], ctx: RaceContext) -> list[dict[str, Any]]:
    rows = []
    for result in results:
        grid, finish = result["GridPosition"], result["Position"]
        gained = grid - finish if grid and finish else None  # grid 0 = pit-lane start
        rows.append({
            **ctx.key(),
            "driver": result["Abbreviation"],
            "driver_number": result["DriverNumber"],
            "full_name": result["FullName"],
            "team": result["TeamName"],
            "grid_position": grid,
            "finish_position": finish,
            "classified_position": result["ClassifiedPosition"],
            "status": result["Status"],
            "points": result["Points"],
            "laps_completed": result["Laps"],
            "positions_gained": gained,
        })
    return sorted(rows, key=lambda row: (row["finish_position"] is None, row["finish_position"] or 0, row["driver"]))


def build_race_conditions(weather: list[dict[str, Any]], ctx: RaceContext) -> list[dict[str, Any]]:
    def mean_of(column: str) -> float | None:
        values = [row[column] for row in weather if row[column] is not None]
        return round(statistics.fmean(values), 2) if values else None

    track = [row["TrackTemp"] for row in weather if row["TrackTemp"] is not None]
    return [{
        **ctx.key(),
        "weather_samples": len(weather),
        "air_temp_avg_c": mean_of("AirTemp"),
        "track_temp_avg_c": mean_of("TrackTemp"),
        "track_temp_max_c": max(track) if track else None,
        "humidity_avg_pct": mean_of("Humidity"),
        "wind_speed_avg_ms": mean_of("WindSpeed"),
        "rainfall_observed": any(row["Rainfall"] is True for row in weather),
    }]


def transform_race(
    laps: list[dict[str, Any]],
    results: list[dict[str, Any]],
    weather: list[dict[str, Any]],
    ctx: RaceContext,
) -> TransformResult:
    processed = build_processed_laps(laps, ctx)
    pit_stops, pit_stats = build_pit_stops(laps, ctx)
    curated = {
        "race_results": build_race_results(results, ctx),
        "driver_race_pace": build_driver_race_pace(processed, ctx),
        "tyre_stints": build_tyre_stints(processed, ctx),
        "pit_stops": pit_stops,
        "race_conditions": build_race_conditions(weather, ctx),
    }
    # Guard against drift between the builders and the published schemas.
    for dataset, rows in curated.items():
        if rows and tuple(rows[0]) != CURATED_SCHEMAS[dataset]:
            raise RuntimeError(f"{dataset} builder is out of sync with its schema")
    exclusions = Counter(lap["exclusion_reason"] for lap in processed if lap["exclusion_reason"])
    stats = {
        "laps_in": len(laps),
        "clean_laps": sum(1 for lap in processed if lap["is_clean_lap"]),
        "unknown_compound_laps": sum(1 for lap in processed if lap["compound"] == UNKNOWN_COMPOUND),
        **pit_stats,
        **{f"excluded_{reason}": count for reason, count in sorted(exclusions.items())},
    }
    return TransformResult(processed_laps=processed, curated=curated, stats=stats)
