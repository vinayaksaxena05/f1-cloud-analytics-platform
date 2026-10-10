import type { LapTrace } from "../api/types";

export interface TracePoint {
  d: number;
  [key: string]: number | null;
}

/** Linear interpolation of y at x on a monotonically increasing xs. Null outside the range. */
export function interpolate(xs: number[], ys: number[], x: number): number | null {
  if (xs.length === 0 || x < xs[0] || x > xs[xs.length - 1]) return null;
  let lo = 0;
  let hi = xs.length - 1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (xs[mid] <= x) lo = mid;
    else hi = mid;
  }
  if (xs[hi] === xs[lo]) return ys[lo];
  const t = (x - xs[lo]) / (xs[hi] - xs[lo]);
  return ys[lo] + t * (ys[hi] - ys[lo]);
}

/** Force a non-decreasing distance axis (telemetry distance can wobble by centimetres). */
export function monotonic(values: number[]): number[] {
  const out: number[] = [];
  let max = -Infinity;
  for (const v of values) {
    max = Math.max(max, v);
    out.push(max);
  }
  return out;
}

/**
 * Cumulative time delta of lap B relative to lap A along distance (seconds).
 * Positive = B is behind A at that point. Laps are resampled on a common grid
 * up to the shorter lap's distance so the comparison is like-for-like.
 */
export function timeDelta(a: LapTrace, b: LapTrace, step = 10): { d: number; delta: number }[] {
  const ad = monotonic(a.trace.distance_m);
  const bd = monotonic(b.trace.distance_m);
  const end = Math.min(ad[ad.length - 1] ?? 0, bd[bd.length - 1] ?? 0);
  const out: { d: number; delta: number }[] = [];
  for (let d = 0; d <= end; d += step) {
    const ta = interpolate(ad, a.trace.time_s, d);
    const tb = interpolate(bd, b.trace.time_s, d);
    if (ta !== null && tb !== null) out.push({ d, delta: Number((tb - ta).toFixed(3)) });
  }
  return out;
}

type Channel = "speed_kph" | "throttle_pct" | "brake" | "gear" | "rpm";

/** Merge one or two laps into chart rows keyed by distance, resampled on a shared grid. */
export function mergeChannel(channel: Channel, a: LapTrace | null, b: LapTrace | null, step = 10): TracePoint[] {
  const laps = [a, b].filter(Boolean) as LapTrace[];
  if (laps.length === 0) return [];
  const axes = laps.map((lap) => monotonic(lap.trace.distance_m));
  const end = Math.max(...axes.map((axis) => axis[axis.length - 1] ?? 0));
  const rows: TracePoint[] = [];
  const stepFn = channel === "gear" || channel === "brake";
  for (let d = 0; d <= end; d += step) {
    const row: TracePoint = { d };
    laps.forEach((lap, i) => {
      const key = i === 0 ? "a" : "b";
      const value = interpolate(axes[i], lap.trace[channel], d);
      // Gear and brake are discrete: use the nearest sample rather than a blend.
      row[key] = value === null ? null : stepFn ? Math.round(value) : Number(value.toFixed(1));
    });
    rows.push(row);
  }
  return rows;
}

export function lapStats(lap: LapTrace) {
  const n = lap.trace.speed_kph.length || 1;
  const sum = (xs: number[]) => xs.reduce((acc, v) => acc + v, 0);
  return {
    avgSpeed: sum(lap.trace.speed_kph) / n,
    fullThrottle: lap.trace.throttle_pct.filter((t) => t >= 98).length / n,
    braking: sum(lap.trace.brake) / n,
    maxRpm: Math.max(...lap.trace.rpm),
    gearChanges: lap.trace.gear.reduce((acc, g, i, all) => acc + (i > 0 && g !== all[i - 1] ? 1 : 0), 0),
  };
}
