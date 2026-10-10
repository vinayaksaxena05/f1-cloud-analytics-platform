// TEST FIXTURES ONLY - never used by the running application. Shapes mirror the
// APEX API; values are illustrative and flagged verified=false where it matters.
import type { Envelope, LapTrace, Meta, ProgressionRow, SeasonSummary, Standings } from "../api/types";

export const fixtureMeta = (overrides: Partial<Meta> = {}): Meta => ({
  source: "aws-s3", verified: true, mode: "cloud", generated_at: "2026-10-10T21:00:00Z",
  synced_at: "2026-10-10T20:59:00Z", cache_age_s: 60, stale: false, ...overrides,
});

export const summaryFixture: Envelope<SeasonSummary> = {
  meta: fixtureMeta(),
  data: {
    season: 2025, races_in_calendar: 24, races_processed: 24, drivers: 21, teams: 10, laps: 26689,
    clean_laps: 22095, pit_stops: 726,
    leader: { driver: "NOR", full_name: "Lando Norris", team: "McLaren", points: 394, wins: 7 },
    constructor_leader: { team: "McLaren", points: 775, wins: 14 },
    latest_race: { race_id: "abu_dhabi", round: 24, winner: "VER", team: "Red Bull Racing", name: "Abu Dhabi Grand Prix" },
    last_processed_at: "2026-10-10T20:29:43Z",
  },
};

export const standingsFixture: Envelope<Standings> = {
  meta: fixtureMeta(),
  data: {
    points_basis: "Grand Prix points (no sprints)",
    drivers: [
      { standing: 1, driver: "NOR", full_name: "Lando Norris", team: "McLaren", points: 394, wins: 7, podiums: 18, races: 24 },
      { standing: 2, driver: "VER", full_name: "Max Verstappen", team: "Red Bull Racing", points: 389, wins: 8, podiums: 15, races: 24 },
    ],
    teams: [{ standing: 1, team: "McLaren", points: 775, wins: 14, avg_finish_position: 3.1 }],
  },
};

export const progressionFixture: Envelope<ProgressionRow[]> = {
  meta: fixtureMeta(),
  data: [
    { driver: "NOR", round: 1, race_id: "australian", points: 25, cumulative_points: 25, standing: 1 },
    { driver: "VER", round: 1, race_id: "australian", points: 18, cumulative_points: 18, standing: 2 },
  ],
};

/** A lap at constant speed: 100 m every `secondsPer100m` seconds over `length` metres. */
export function constantLap(driver: string, secondsPer100m: number, length = 1000): LapTrace {
  const distance: number[] = [];
  const time: number[] = [];
  for (let d = 0; d <= length; d += 100) {
    distance.push(d);
    time.push((d / 100) * secondsPer100m);
  }
  const n = distance.length;
  return {
    race_id: "test", driver, lap: 1, lap_time_s: time[n - 1], compound: "SOFT", tyre_life: 1,
    samples_total: n, samples_returned: n, lap_distance_m: length, max_speed_kph: 300, cached: false,
    trace: {
      distance_m: distance, time_s: time, speed_kph: Array(n).fill(200), throttle_pct: distance.map((_, i) => (i % 2 ? 100 : 40)),
      brake: distance.map((_, i) => (i % 3 === 0 ? 1 : 0)), gear: distance.map((_, i) => 3 + (i % 5)), rpm: Array(n).fill(11000),
      drs_open: Array(n).fill(0),
    },
  };
}
