import { useEffect, useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, Cell, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { useApi } from "../api/client";
import type { Envelope, Lap, PitStop, Race, RacePace, RaceResult, Stint, Weather } from "../api/types";
import { ChartTooltip, axisProps } from "../charts/ChartTooltip";
import { Async, Card, Empty, Field, Provenance } from "../components/ui";
import { lapTime, num, pct, signed } from "../lib/format";
import { useSeason, withSeason } from "../lib/season";
import { SERIES, compoundColor, compoundLetter } from "../lib/theme";

export function RaceIntelligence() {
  const { season } = useSeason();
  const races = useApi<Envelope<Race[]>>(withSeason("/races", season));
  const [raceId, setRaceId] = useState("");
  useEffect(() => { setRaceId(""); }, [season]);
  useEffect(() => {
    const list = races.data?.data ?? [];
    if (!raceId && list.length) setRaceId([...list].reverse().find((r) => r.processed)?.race_id ?? list[0].race_id);
  }, [races.data, raceId]);
  const race = races.data?.data.find((r) => r.race_id === raceId);

  return (
    <div className="grid" style={{ gridTemplateColumns: "260px minmax(0, 1fr)", alignItems: "start" }}>
      <Card title="Races" sub={`${season} · round order`} right={<Provenance meta={races.data?.meta} />}
        style={{ position: "sticky", top: 76, maxHeight: "calc(100vh - 100px)", overflow: "auto", padding: 12 }}>
        <Async state={races} height={500}>
          {(env) => (
            <ul className="list" role="listbox" aria-label="Race">
              {env.data.map((r) => (
                <li key={r.race_id} role="option" aria-selected={r.race_id === raceId}
                  onClick={() => r.processed && setRaceId(r.race_id)}
                  style={{ cursor: r.processed ? "pointer" : "default", opacity: r.processed ? 1 : 0.45, padding: "7px 8px",
                    borderRadius: 8, background: r.race_id === raceId ? "var(--accent-soft)" : undefined }}>
                  <span className="mono faint" style={{ width: 22 }}>{r.round}</span>
                  <span style={{ flex: 1 }}>{r.name.replace(" Grand Prix", "")}
                    {r.event_format && r.event_format !== "conventional" && <span className="faint" title={r.event_format}> · sprint</span>}</span>
                  <span className="mono faint">{r.winner ?? ""}</span>
                </li>
              ))}
            </ul>
          )}
        </Async>
      </Card>
      {race ? <RaceDetail race={race} season={season} key={`${season}-${race.race_id}`} /> : <Card><Empty>Select a race.</Empty></Card>}
    </div>
  );
}

function RaceDetail({ race, season }: { race: Race; season: number }) {
  const base = `/races/${race.race_id}`;
  const results = useApi<Envelope<RaceResult[]>>(withSeason(`${base}/results`, season));
  const pace = useApi<Envelope<RacePace[]>>(withSeason(`${base}/pace`, season));
  const stints = useApi<Envelope<Stint[]>>(withSeason(`${base}/stints`, season));
  const pits = useApi<Envelope<PitStop[]>>(withSeason(`${base}/pit-stops`, season));
  const weather = useApi<Envelope<Weather[]>>(withSeason(`${base}/weather`, season));
  const finishOrder = (results.data?.data ?? []).map((r) => r.driver);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16, minWidth: 0 }}>
      <div className="card" style={{ display: "flex", gap: 24, alignItems: "center", flexWrap: "wrap" }}>
        <div>
          <div className="eyebrow">Round {race.round} · {race.event_date}</div>
          <div style={{ fontSize: 22, fontWeight: 700, letterSpacing: "-0.01em" }}>{race.name}</div>
          <div className="faint">{race.location}, {race.country}</div>
        </div>
        <div className="spacer" style={{ flex: 1 }} />
        <HeaderStat label="Winner" value={race.winner ?? "—"} sub={race.winner_team ?? ""} accent />
        <HeaderStat label="Pole" value={race.pole ?? "—"} />
        <HeaderStat label="Laps" value={race.laps ? String(race.laps) : "—"} />
        <Async state={weather} height={48}>
          {(env) => {
            const w = env.data[0];
            return (
              <div style={{ display: "flex", gap: 20 }}>
                <HeaderStat label="Track" value={`${num(w.track_temp_avg_c, 1)}°C`} sub={`max ${num(w.track_temp_max_c, 1)}°C`} />
                <HeaderStat label="Air" value={`${num(w.air_temp_avg_c, 1)}°C`} sub={`${num(w.humidity_avg_pct)}% RH`} />
                <HeaderStat label="Conditions" value={w.rainfall_observed ? "Wet" : "Dry"} sub={`wind ${num(w.wind_speed_avg_ms, 1)} m/s`} />
              </div>
            );
          }}
        </Async>
      </div>

      <div className="grid g-2">
        <Card title="Classification" sub="Grid → finish, points" right={<Provenance meta={results.data?.meta} />}>
          <Async state={results} height={460}>{(env) => <ResultsTable rows={env.data} />}</Async>
        </Card>
        <Card title="Race pace" sub="Median clean-lap time gap to the fastest driver; lower is faster"
          right={<Provenance meta={pace.data?.meta} />}>
          <Async state={pace} height={460}>{(env) => <PaceChart rows={env.data} />}</Async>
        </Card>
      </div>

      <Card title="Tyre strategy" sub="Stints by lap, ordered by finishing position. Stints are split only on real tyre changes."
        right={<CompoundLegend />}>
        <Async state={stints} height={360}>{(env) => <StintChart stints={env.data} order={finishOrder} laps={race.laps ?? 0} />}</Async>
      </Card>

      <div className="grid g-2">
        <Card title="Pit stops" sub="Pit entry → exit time; pit-lane passes without a tyre change are excluded"
          right={<Provenance meta={pits.data?.meta} />}>
          <Async state={pits} height={320}>{(env) => <PitTable rows={env.data} />}</Async>
        </Card>
        <LapComparison raceId={race.race_id} season={season} drivers={finishOrder} />
      </div>
    </div>
  );
}

function HeaderStat({ label, value, sub, accent }: { label: string; value: string; sub?: string; accent?: boolean }) {
  return (
    <div>
      <div className="stat-label">{label}</div>
      <div className="mono" style={{ fontSize: 18, fontWeight: 700, color: accent ? "var(--accent-text)" : undefined }}>{value}</div>
      {sub && <div className="faint" style={{ fontSize: 12 }}>{sub}</div>}
    </div>
  );
}

function ResultsTable({ rows }: { rows: RaceResult[] }) {
  return (
    <div className="table-wrap" style={{ "--table-max": "470px" } as React.CSSProperties}>
      <table className="data">
        <thead><tr><th>Pos</th><th>Driver</th><th className="r">Grid</th><th className="r">+/−</th><th>Status</th><th className="r">Pts</th></tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.driver}>
              <td><span className={`pos ${r.finish_position === 1 ? "p1" : ""}`}>{r.classified_position ?? r.finish_position ?? "–"}</span></td>
              <td><span className="mono" style={{ fontWeight: 600 }}>{r.driver}</span> <span className="faint">{r.team}</span></td>
              <td className="r mono">{r.grid_position || "PL"}</td>
              <td className="r mono" style={{ color: (r.positions_gained ?? 0) > 0 ? "var(--ok-text)" : (r.positions_gained ?? 0) < 0 ? "var(--bad-text)" : undefined }}>
                {r.positions_gained === null ? "—" : r.positions_gained > 0 ? `+${r.positions_gained}` : r.positions_gained}
              </td>
              <td className="faint">{r.status}</td>
              <td className="r mono">{r.points ? num(r.points) : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function PaceChart({ rows }: { rows: RacePace[] }) {
  const data = [...rows].sort((a, b) => a.gap_to_best_median_s - b.gap_to_best_median_s);
  return (
    <div className="chart" style={{ height: Math.max(260, data.length * 22 + 30) }}>
      <ResponsiveContainer>
        <BarChart data={data} layout="vertical" margin={{ top: 0, right: 16, left: 0, bottom: 0 }} barCategoryGap={4}>
          <CartesianGrid horizontal={false} />
          <XAxis type="number" {...axisProps} tickFormatter={(v) => `+${v}s`} />
          <YAxis type="category" dataKey="driver" {...axisProps} width={44} tick={{ fill: "var(--text-2)", fontSize: 11, fontFamily: "var(--font-mono)" }} />
          <Tooltip cursor={{ fill: "var(--card-hover)" }} content={({ active, payload }) => {
            if (!active || !payload?.length) return null;
            const r = payload[0].payload as RacePace;
            return (
              <div className="chart-tooltip">
                <div className="t-title">{r.driver} · {r.team}</div>
                <div className="t-row"><span>Median lap</span><span className="mono">{lapTime(r.median_lap_s)}</span></div>
                <div className="t-row"><span>Gap to best</span><span className="mono">{signed(r.gap_to_best_median_s, 3, " s")}</span></div>
                <div className="t-row"><span>Fastest</span><span className="mono">{lapTime(r.fastest_lap_s)}</span></div>
                <div className="t-row"><span>Consistency (CV)</span><span className="mono">{pct(r.consistency_cv, 2)}</span></div>
                <div className="t-row"><span>Clean laps</span><span className="mono">{r.clean_laps}/{r.laps_total}</span></div>
              </div>
            );
          }} />
          <Bar dataKey="gap_to_best_median_s" radius={[0, 4, 4, 0]} isAnimationActive={false} minPointSize={2}>
            {data.map((r, i) => <Cell key={r.driver} fill={i === 0 ? "var(--accent)" : "var(--series-1)"} />)}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

function CompoundLegend() {
  return (
    <div className="legend">
      {["SOFT", "MEDIUM", "HARD", "INTERMEDIATE", "WET"].map((c) => (
        <span className="item" key={c}><span className="swatch" style={{ background: compoundColor(c), height: 8, width: 8, borderRadius: 2 }} />{c[0] + c.slice(1).toLowerCase()}</span>
      ))}
    </div>
  );
}

function StintChart({ stints, order, laps }: { stints: Stint[]; order: string[]; laps: number }) {
  const drivers = [...order.filter((d) => stints.some((s) => s.driver === d)),
    ...[...new Set(stints.map((s) => s.driver))].filter((d) => !order.includes(d))];
  const total = Math.max(laps, ...stints.map((s) => s.end_lap));
  return (
    <div role="img" aria-label="Tyre strategy chart" style={{ display: "flex", flexDirection: "column", gap: 3 }}>
      {drivers.map((driver) => (
        <div key={driver} style={{ display: "grid", gridTemplateColumns: "44px 1fr", alignItems: "center", gap: 8 }}>
          <span className="mono" style={{ fontSize: 12, color: "var(--text-2)" }}>{driver}</span>
          <div style={{ position: "relative", height: 16 }}>
            {stints.filter((s) => s.driver === driver).map((s) => {
              const left = ((s.start_lap - 1) / total) * 100;
              const width = ((s.end_lap - s.start_lap + 1) / total) * 100;
              return (
                <div key={s.stint} title={`${driver} stint ${s.stint}: ${s.compound} laps ${s.start_lap}-${s.end_lap} (${s.laps})` +
                  `${s.avg_clean_lap_s ? ` · avg ${lapTime(s.avg_clean_lap_s)}` : ""}` +
                  `${s.degradation_s_per_lap !== null ? ` · ${signed(s.degradation_s_per_lap, 3, " s/lap")}` : ""}`}
                  style={{ position: "absolute", left: `${left}%`, width: `calc(${width}% - 2px)`, top: 0, bottom: 0,
                    background: compoundColor(s.compound), borderRadius: 4, opacity: 0.9, display: "flex",
                    alignItems: "center", paddingLeft: 5, overflow: "hidden" }}>
                  {width > 6 && <span className="mono" style={{ fontSize: 10, fontWeight: 700, color: "#111318" }}>
                    {compoundLetter(s.compound)}{s.laps}</span>}
                </div>
              );
            })}
          </div>
        </div>
      ))}
      <div style={{ display: "grid", gridTemplateColumns: "44px 1fr", gap: 8 }}>
        <span />
        <div style={{ display: "flex", justifyContent: "space-between" }} className="faint mono">
          <span>L1</span><span>L{Math.round(total / 2)}</span><span>L{total}</span>
        </div>
      </div>
    </div>
  );
}

function PitTable({ rows }: { rows: PitStop[] }) {
  if (!rows.length) return <Empty>No pit stops recorded.</Empty>;
  const timed = rows.filter((r) => r.pit_lane_time_s !== null);
  const fastest = timed.reduce<PitStop | null>((best, r) => (!best || r.pit_lane_time_s! < best.pit_lane_time_s! ? r : best), null);
  return (
    <>
      {fastest && <div className="faint" style={{ marginBottom: 8 }}>
        Fastest pit-lane time: <span className="mono" style={{ color: "var(--text)" }}>{fastest.pit_lane_time_s!.toFixed(2)} s</span> ({fastest.driver}, lap {fastest.in_lap}) ·
        {" "}{rows.length} stops, {rows.filter((r) => !r.tyre_data_known).length} with unknown tyre data</div>}
      <div className="table-wrap" style={{ "--table-max": "300px" } as React.CSSProperties}>
        <table className="data">
          <thead><tr><th>Lap</th><th>Driver</th><th>#</th><th>Tyres</th><th className="r">Pit lane</th></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={`${r.driver}-${r.stop_number}`}>
                <td className="mono">{r.in_lap}</td>
                <td className="mono" style={{ fontWeight: 600 }}>{r.driver}</td>
                <td className="mono faint">{r.stop_number}</td>
                <td>
                  <span className="tyre" style={{ borderColor: compoundColor(r.compound_before), color: compoundColor(r.compound_before) }}>{compoundLetter(r.compound_before)}</span>
                  <span className="faint"> → </span>
                  <span className="tyre" style={{ borderColor: compoundColor(r.compound_after), color: compoundColor(r.compound_after) }}>{compoundLetter(r.compound_after)}</span>
                  {!r.tyre_data_known && <span className="faint" title="Tyre data missing upstream for this driver"> · ?</span>}
                </td>
                <td className="r mono">{r.pit_lane_time_s !== null ? `${r.pit_lane_time_s.toFixed(2)} s` : <span className="faint" title="Outside 5-120 s: red flag or retirement">—</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function LapComparison({ raceId, season, drivers }: { raceId: string; season: number; drivers: string[] }) {
  const [pair, setPair] = useState<[string, string]>(["", ""]);
  useEffect(() => { if (drivers.length >= 2) setPair([drivers[0], drivers[1]]); }, [drivers.join(",")]); // eslint-disable-line react-hooks/exhaustive-deps
  const a = useApi<Envelope<Lap[]>>(pair[0] ? `/races/${raceId}/laps?driver=${pair[0]}&limit=200&season=${season}` : null);
  const b = useApi<Envelope<Lap[]>>(pair[1] ? `/races/${raceId}/laps?driver=${pair[1]}&limit=200&season=${season}` : null);
  const data = useMemo(() => {
    const rows = new Map<number, { lap: number; a?: number | null; b?: number | null }>();
    const put = (laps: Lap[] | undefined, key: "a" | "b") => laps?.forEach((l) => {
      const row = rows.get(l.lap_number) ?? { lap: l.lap_number };
      row[key] = l.is_clean_lap ? l.lap_time_s : null; // only representative laps are plotted
      rows.set(l.lap_number, row);
    });
    put(a.data?.data, "a");
    put(b.data?.data, "b");
    return [...rows.values()].sort((x, y) => x.lap - y.lap);
  }, [a.data, b.data]);
  return (
    <Card title="Lap-time comparison" sub="Clean laps only (pit, SC/VSC, deleted and outlier laps are gaps)"
      right={<Provenance meta={a.data?.meta} />}>
      <div className="controls" style={{ marginBottom: 8 }}>
        {[0, 1].map((i) => (
          <Field key={i} label={`Driver ${i ? "B" : "A"}`} htmlFor={`cmp-${i}`}>
            <select id={`cmp-${i}`} className="select" value={pair[i]}
              onChange={(e) => setPair((p) => (i ? [p[0], e.target.value] : [e.target.value, p[1]]))}>
              {drivers.map((d) => <option key={d} value={d}>{d}</option>)}
            </select>
          </Field>
        ))}
      </div>
      {a.error ? <Empty>{a.error.message}</Empty> : (
        <div className="chart" style={{ height: 250 }}>
          <ResponsiveContainer>
            <LineChart data={data} margin={{ top: 6, right: 12, left: -2, bottom: 0 }}>
              <CartesianGrid vertical={false} />
              <XAxis dataKey="lap" {...axisProps} tickFormatter={(v) => `L${v}`} />
              <YAxis {...axisProps} width={56} domain={["auto", "auto"]} tickFormatter={(v) => lapTime(v)} />
              <Tooltip content={<ChartTooltip labelFormat={(l) => `Lap ${l}`} valueFormat={(v) => lapTime(v)} />} />
              <Line dataKey="a" name={pair[0]} stroke={SERIES[0]} strokeWidth={2} dot={false} isAnimationActive={false} />
              <Line dataKey="b" name={pair[1]} stroke={SERIES[1]} strokeWidth={2} dot={false} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}
    </Card>
  );
}
