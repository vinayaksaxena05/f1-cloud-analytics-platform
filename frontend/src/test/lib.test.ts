import { bytes, lapTime, pct, relative, signed } from "../lib/format";
import { interpolate, lapStats, mergeChannel, monotonic, timeDelta } from "../lib/telemetry";
import { constantLap } from "./fixtures";

describe("format", () => {
  it("formats lap times", () => {
    expect(lapTime(74.056)).toBe("1:14.056");
    expect(lapTime(59.5)).toBe("59.500");
    expect(lapTime(null)).toBe("—");
    expect(lapTime(Number.NaN)).toBe("—");
  });
  it("formats signed deltas with a real minus sign", () => {
    expect(signed(0.25, 2, " s")).toBe("+0.25 s");
    expect(signed(-1.5, 1)).toBe("−1.5");
    expect(signed(0, 1)).toBe("±0.0");
  });
  it("formats sizes, ratios and relative times", () => {
    expect(bytes(512)).toBe("512 B");
    expect(bytes(2048)).toBe("2.0 KiB");
    expect(pct(0.3421)).toBe("34.2%");
    const now = new Date("2026-10-10T21:00:00Z");
    expect(relative("2026-10-10T20:59:30Z", now)).toBe("30s ago");
    expect(relative("2026-10-10T19:00:00Z", now)).toBe("2 h ago");
    expect(relative("2026-09-01T00:00:00Z", now)).toBe("2026-09-01");
    expect(relative(null, now)).toBe("—");
  });
});

describe("telemetry maths", () => {
  it("interpolates linearly and returns null outside the range", () => {
    expect(interpolate([0, 10], [0, 100], 2.5)).toBe(25);
    expect(interpolate([0, 10], [0, 100], 11)).toBeNull();
  });

  it("forces a non-decreasing distance axis", () => {
    expect(monotonic([0, 5, 4.9, 10])).toEqual([0, 5, 5, 10]);
  });

  it("computes a growing time delta between a fast and a slow lap", () => {
    const fast = constantLap("AAA", 1.0);
    const slow = constantLap("BBB", 1.1);
    const delta = timeDelta(fast, slow, 100);
    expect(delta[0]).toEqual({ d: 0, delta: 0 });
    expect(delta[delta.length - 1].delta).toBeCloseTo(1.0, 3); // 10 x 0.1 s over 1 km
    expect(delta.every((p, i) => i === 0 || p.delta >= delta[i - 1].delta)).toBe(true);
  });

  it("merges two laps onto one distance grid and keeps discrete channels discrete", () => {
    const rows = mergeChannel("gear", constantLap("AAA", 1), constantLap("BBB", 1.2), 50);
    expect(rows[0].d).toBe(0);
    expect(rows.every((r) => Number.isInteger(r.a) && Number.isInteger(r.b))).toBe(true);
    expect(mergeChannel("speed_kph", null, null)).toEqual([]);
  });

  it("summarises a lap", () => {
    const stats = lapStats(constantLap("AAA", 1));
    expect(stats.avgSpeed).toBe(200);
    expect(stats.fullThrottle).toBeCloseTo(5 / 11, 5);
    expect(stats.gearChanges).toBe(10);
  });
});
