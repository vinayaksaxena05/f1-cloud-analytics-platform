// Types mirroring app/apex_api (see /api/docs for the OpenAPI schema).

export type Source = "aws-s3" | "aws-dynamodb" | "aws-ops" | "local-telemetry" | "local-demo";

export interface Meta {
  source: Source;
  verified: boolean;
  mode: "cloud" | "demo";
  generated_at: string;
  synced_at?: string | null;
  cache_age_s?: number | null;
  stale?: boolean;
  warning?: string | null;
  total?: number | null;
  limit?: number | null;
  offset?: number | null;
}

export interface Envelope<T> {
  data: T;
  meta: Meta;
}

export interface Health {
  status: string;
  version: string;
  mode: "cloud" | "demo";
  data_source: Source;
  aws: {
    mode: string;
    region: string;
    authenticated?: boolean;
    account?: string | null;
    error?: { code: string; message: string } | null;
    mirror?: { objects: number; synced_at: string | null; refresh_error: string | null };
  };
  telemetry: { available: boolean; source: string | null };
}

export interface SeasonSummary {
  season: number;
  races_in_calendar: number;
  races_processed: number;
  drivers: number;
  teams: number;
  laps: number;
  clean_laps: number;
  pit_stops: number;
  leader: { driver: string; full_name: string; team: string; points: number; wins: number } | null;
  constructor_leader: { team: string; points: number; wins: number } | null;
  latest_race: { race_id: string; round: number; winner: string; team: string; name: string } | null;
  last_processed_at: string | null;
}

export interface DriverStanding {
  standing: number; driver: string; full_name: string; team: string; points: number;
  wins: number; podiums: number; races: number;
}
export interface TeamStanding { standing: number; team: string; points: number; wins: number; avg_finish_position: number }
export interface Standings { drivers: DriverStanding[]; teams: TeamStanding[]; points_basis: string }

export interface ProgressionRow {
  driver: string; round: number; race_id: string; points: number; cumulative_points: number; standing: number;
}

export interface SeasonPace {
  driver: string; team: string; races_with_pace: number; clean_laps: number; avg_relative_pace: number;
  median_gap_to_best_s: number; avg_consistency_cv: number;
}

export interface Race {
  race_id: string; round: number; name: string; country: string; location: string; event_date: string;
  processed: boolean; winner: string | null; winner_team: string | null; pole: string | null;
  rainfall: boolean | null; laps: number | null;
}

export interface RaceResult {
  round: number; race_id: string; driver: string; driver_number: number; full_name: string; team: string;
  grid_position: number | null; finish_position: number | null; classified_position: string | null;
  status: string; points: number; laps_completed: number | null; positions_gained: number | null;
}
export interface RacePace {
  driver: string; team: string; laps_total: number; clean_laps: number; median_lap_s: number; mean_lap_s: number;
  fastest_lap_s: number; lap_std_s: number; consistency_cv: number; relative_pace: number; gap_to_best_median_s: number;
}
export interface Stint {
  driver: string; stint: number; compound: string; start_lap: number; end_lap: number; laps: number; clean_laps: number;
  fresh_tyre: boolean | null; avg_clean_lap_s: number | null; degradation_s_per_lap: number | null;
}
export interface PitStop {
  driver: string; stop_number: number; in_lap: number; compound_before: string; compound_after: string;
  pit_lane_time_s: number | null; tyre_data_known: boolean;
}
export interface Weather {
  weather_samples: number; air_temp_avg_c: number | null; track_temp_avg_c: number | null; track_temp_max_c: number | null;
  humidity_avg_pct: number | null; wind_speed_avg_ms: number | null; rainfall_observed: boolean;
}
export interface Lap {
  driver: string; team: string | null; lap_number: number; lap_time_s: number | null; sector1_s: number | null;
  sector2_s: number | null; sector3_s: number | null; tyre_stint: number; compound: string; tyre_life: number | null;
  position: number | null; is_clean_lap: boolean; exclusion_reason: string | null;
}

export interface TelemetryDriver { driver: string; team: string | null }
export interface LapTrace {
  race_id: string; driver: string; lap: number; lap_time_s: number | null; compound: string | null;
  tyre_life: number | null; samples_total: number; samples_returned: number; lap_distance_m: number;
  max_speed_kph: number; cached: boolean;
  trace: {
    distance_m: number[]; time_s: number[]; speed_kph: number[]; throttle_pct: number[]; brake: number[];
    gear: number[]; rpm: number[]; drs_open: number[];
  };
}

export interface RunStatus {
  dataset_id: string; status: string; attempts: number | null; rows_in: number | null; rows_rejected: number | null;
  duration_ms: number | null; objects_written: number | null; started_at: string | null; finished_at: string | null;
  updated_at: string | null; input_fingerprint: string | null; quality_warnings: string[]; errors: string[];
  stats: Record<string, number>;
}
export interface PipelineStatus {
  summary: {
    counts: Record<string, number>; datasets: number; latest_update: string | null;
    duration_ms: { min: number; median: number; max: number } | null; with_warnings: number;
  };
  runs: RunStatus[];
}
export interface Alarm {
  name: string; state: "OK" | "ALARM" | "INSUFFICIENT_DATA"; description: string | null; metric: string;
  threshold: number; comparison: string; state_updated: string | null; actions_enabled: boolean; action_count: number;
  recent_transitions: { at: string; summary: string }[];
}
export interface Operations {
  lambda: {
    function_name: string; runtime: string; architecture: string; memory_mb: number; timeout_s: number;
    state: string; last_update_status: string; last_modified: string; code_size_bytes: number; code_sha256: string;
    in_vpc: boolean; subnet_count: number; max_retry_attempts: number; max_event_age_s: number;
    on_failure_destination: string | null;
  };
  metrics: { window_hours: number; invocations: number; errors: number; throttles: number; avg_duration_ms: number | null };
  dlq: { queue_name: string; visible: number; in_flight: number; retention_days: number };
  alarms: Alarm[];
  alerts: { topic: string; subscriptions: number; pending_confirmation: number };
}

export interface Column { name: string; type: string }
export interface DatasetInfo {
  name: string; zone: "curated" | "processed"; description: string; grain: string[]; columns: Column[];
  partitions: string[]; objects: number; bytes: number; rows: number; last_modified: string | null;
  produced_by: string; validation: string;
}
export interface DatasetPreview { columns: Column[]; rows: Record<string, unknown>[] }
