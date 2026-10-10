from __future__ import annotations

import pytest

from etl.schemas import CURATED_SCHEMAS
from etl.transform import (
    RaceContext,
    assign_tyre_stints,
    build_driver_race_pace,
    build_pit_stops,
    build_processed_laps,
    build_race_results,
    transform_race,
    tyres_changed,
)

from conftest import make_lap

CTX = RaceContext(season=2025, round=1, race_id="test")


def stint_of(laps, driver="VER"):
    stints = assign_tyre_stints(laps)
    return [stints[(driver, lap["LapNumber"])] for lap in laps if lap["Driver"] == driver]


def test_real_tyre_change_starts_new_stint_and_counts_stop():
    laps = [make_lap(lap=n, life=n) for n in range(1, 11)]
    laps[4]["PitInTime"] = 1000.0                       # in-lap 5
    laps[5].update(PitOutTime=1022.5, Compound="HARD", TyreLife=1)   # out-lap 6
    for lap in laps[6:]:
        lap.update(Compound="HARD", TyreLife=lap["LapNumber"] - 5)
    assert stint_of(laps) == [1] * 5 + [2] * 5
    stops, stats = build_pit_stops(laps, CTX)
    assert len(stops) == 1
    assert stops[0]["in_lap"] == 5 and stops[0]["pit_lane_time_s"] == 22.5
    assert (stops[0]["compound_before"], stops[0]["compound_after"]) == ("MEDIUM", "HARD")
    assert stats["pit_lane_passes_without_tyre_change"] == 0


def test_safety_car_pit_lane_pass_is_not_a_stop():
    """2025 Australian GP: field routed through the pit lane, tyre life keeps counting."""
    laps = [make_lap(lap=n, life=n, stint=1 if n < 3 else 2) for n in range(1, 8)]
    laps[1]["PitInTime"] = 500.0
    laps[2]["PitOutTime"] = 513.0
    assert stint_of(laps) == [1] * 7
    stops, stats = build_pit_stops(laps, CTX)
    assert stops == [] and stats["pit_lane_passes_without_tyre_change"] == 1


def test_switch_to_used_set_of_same_compound_is_a_stop():
    """2025 Monaco SAI lap 53: MEDIUM life 5 -> used MEDIUM life 9."""
    assert tyres_changed(make_lap(lap=53, life=5), make_lap(lap=54, life=9)) is True
    assert tyres_changed(make_lap(lap=62, life=9), make_lap(lap=63, life=10)) is False


def test_unknown_tyre_data_assumes_stop_and_flags_it():
    laps = [make_lap(lap=n, compound=None, life=None, stint=None) for n in range(1, 6)]
    laps[1]["PitInTime"] = 100.0
    laps[2]["PitOutTime"] = 121.0
    stops, stats = build_pit_stops(laps, CTX)
    assert len(stops) == 1 and stops[0]["tyre_data_known"] is False
    assert stats["pit_stops_with_unknown_tyres"] == 1
    assert stint_of(laps) == [1, 1, 2, 2, 2]


def test_implausible_pit_lane_time_kept_with_null_duration():
    laps = [make_lap(lap=1, life=1), make_lap(lap=2, life=2, pit_in=100.0),
            make_lap(lap=3, life=1, compound="HARD", pit_out=1900.0)]  # red flag
    stops, _ = build_pit_stops(laps, CTX)
    assert len(stops) == 1 and stops[0]["pit_lane_time_s"] is None


@pytest.mark.parametrize("change, reason", [
    ({"LapTime": None}, "no_lap_time"),
    ({"LapNumber": 1}, "opening_lap"),
    ({"PitInTime": 1.0}, "pit_lap"),
    ({"Deleted": True}, "deleted"),
    ({"TrackStatus": "4"}, "not_green_flag"),
    ({"LapTime": 120.0}, "slow_outlier"),
])
def test_lap_exclusion_reasons(change, reason):
    base = [make_lap(lap=n, time=90.0) for n in range(2, 10)]
    odd = make_lap(lap=20, time=90.0)
    odd.update(change)
    processed = build_processed_laps(base + [odd], CTX)
    flagged = [lap for lap in processed if lap["lap_number"] == odd["LapNumber"]][0]
    assert flagged["exclusion_reason"] == reason and flagged["is_clean_lap"] is False


def test_wet_laps_use_their_own_outlier_threshold():
    dry = [make_lap(lap=n, time=80.0, compound="SOFT") for n in range(2, 8)]
    wet = [make_lap(driver="HAM", lap=n, time=100.0, compound="INTERMEDIATE") for n in range(2, 8)]
    processed = build_processed_laps(dry + wet, CTX)
    assert all(lap["is_clean_lap"] for lap in processed)


def test_driver_pace_metrics_match_hand_calculation():
    fast = [make_lap(lap=n, time=t) for n, t in zip(range(2, 8), [90.0, 90.2, 89.8, 90.1, 89.9, 90.0])]
    slow = [make_lap(driver="ALB", lap=n, time=t, team="Williams")
            for n, t in zip(range(2, 8), [91.0, 91.0, 91.0, 91.0, 91.0, 91.0])]
    few = [make_lap(driver="DOO", lap=n, time=92.0) for n in range(2, 5)]  # < 5 clean laps
    processed = build_processed_laps(fast + slow + few, CTX)
    rows = {row["driver"]: row for row in build_driver_race_pace(processed, CTX)}
    assert set(rows) == {"VER", "ALB"}
    assert rows["VER"]["median_lap_s"] == 90.0 and rows["VER"]["fastest_lap_s"] == 89.8
    assert rows["VER"]["gap_to_best_median_s"] == 0.0 and rows["ALB"]["gap_to_best_median_s"] == 1.0
    assert rows["ALB"]["lap_std_s"] == 0.0 and rows["ALB"]["team"] == "Williams"
    # Race median uses every clean lap (incl. DOO's): 15 laps, 8th sorted value = 91.0.
    assert rows["ALB"]["relative_pace"] == 1.0
    assert rows["VER"]["relative_pace"] == round(90.0 / 91.0, 5)


def test_race_results_positions_gained_handles_pit_lane_start():
    results = [
        {"Abbreviation": "VER", "DriverNumber": 1, "FullName": "Max", "TeamName": "RB", "GridPosition": 3,
         "Position": 1, "ClassifiedPosition": "1", "Status": "Finished", "Points": 25.0, "Laps": 58},
        {"Abbreviation": "HAM", "DriverNumber": 44, "FullName": "Lewis", "TeamName": "F", "GridPosition": 0,
         "Position": 5, "ClassifiedPosition": "5", "Status": "Finished", "Points": 10.0, "Laps": 58},
    ]
    rows = {row["driver"]: row for row in build_race_results(results, CTX)}
    assert rows["VER"]["positions_gained"] == 2
    assert rows["HAM"]["positions_gained"] is None


def test_transform_outputs_follow_schemas_and_are_deterministic():
    laps = [make_lap(driver=d, lap=n, time=90.0 + i) for i, d in enumerate(["VER", "NOR"]) for n in range(1, 10)]
    results = [{"Abbreviation": d, "DriverNumber": i, "FullName": d, "TeamName": "T", "GridPosition": i,
                "Position": i, "ClassifiedPosition": str(i), "Status": "Finished", "Points": 1.0, "Laps": 9}
               for i, d in enumerate(["VER", "NOR"], start=1)]
    weather = [{"Time": 60.0, "AirTemp": 20.0, "TrackTemp": 30.0, "Humidity": 50.0, "Rainfall": False,
                "WindSpeed": 1.0}]
    first = transform_race(laps, results, weather, CTX)
    second = transform_race(list(reversed(laps)), results, weather, CTX)
    for dataset, rows in first.curated.items():
        assert all(tuple(row) == CURATED_SCHEMAS[dataset] for row in rows)
    assert first.curated == second.curated
