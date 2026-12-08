import { useEffect, useMemo, useState } from "react";
import { Area, AreaChart, CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { useApi, type ApiState } from "../api/client";
import type { Envelope, Lap, LapTrace, Race, TelemetryDriver } from "../api/types";
import { ChartTooltip, axisProps } from "../charts/ChartTooltip";
import { Card, Empty, ErrorState, Field, Loading, Provenance } from "../components/ui";
import { lapTime, num, pct, signed } from "../lib/format";
import { lapStats, mergeChannel, timeDelta } from "../lib/telemetry";
import { useSeason, withSeason } from "../lib/season";
import { SERIES, compoundColor, compoundLetter } from "../lib/theme";

const COLOR_A = SERIES[0];
const COLOR_B = SERIES[1];

interface Selection { driver: string; lap: number | null }

export function TelemetryLab() {
  const { season } = useSeason();
  const races = useApi<Envelope<Race[]>>(withSeason("/races", season));
  const processed = (races.data?.data ?? []).filter((r) => r.processed);
  const [raceId, setRaceId] = useState<string>("");
  useEffect(() => { setRaceId(""); setA({ driver: "", lap: null }); setB({ driver: "", lap: null }); }, [season]);
  useEffect(() => {
    if (!raceId && processed.length) setRaceId(processed.find((r) => r.race_id === "monaco")?.race_id ?? processed[0].race_id);
  }, [processed, raceId]);

  const [a, setA] = useState<Selection>({ driver: "", lap: null });
  const [b, setB] = useState<Selection>({ driver: "", lap: null });
  const drivers = useApi<Envelope<TelemetryDriver[]>>(raceId ? withSeason(`/telemetry/${raceId}/drivers`, season) : null);

  // Default comparison: race winner vs runner-up (fall back to first two drivers with telemetry).
  const results = useApi<Envelope<{ driver: string; finish_position: number | null }[]>>(raceId ? withSeason(`/races/${raceId}/results`, season) : null);
  useEffect(() => {
    const available = drivers.data?.data.map((d) => d.driver) ?? [];
    if (!available.length) return;
    const order = (results.data?.data ?? []).map((r) => r.driver).filter((d) => available.includes(d));
    const pick = order.length >= 2 ? order : available;
    setA({ driver: pick[0], lap: null });
    setB({ driver: pick[1] ?? "", lap: null });
  }, [drivers.data, results.data]);

  const lapsA = useApi<Envelope<Lap[]>>(raceId && a.driver ? `/races/${raceId}/laps?driver=${a.driver}&limit=200&season=${season}` : null);
  const lapsB = useApi<Envelope<Lap[]>>(raceId && b.driver ? `/races/${raceId}/laps?driver=${b.driver}&limit=200&season=${season}` : null);
  // Hosted mode publishes a bounded set of traces per driver; default to (and only offer) those laps.
  const publishedLaps = (driver: string) => drivers.data?.data.find((d) => d.driver === driver)?.laps;
  useEffect(() => { if (lapsA.data && a.lap === null) setA((s) => ({ ...s, lap: publishedLaps(s.driver)?.[0] ?? fastestClean(lapsA.data!.data) })); }, [lapsA.data, a.lap]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (lapsB.data && b.lap === null) setB((s) => ({ ...s, lap: publishedLaps(s.driver)?.[0] ?? fastestClean(lapsB.data!.data) })); }, [lapsB.data, b.lap]); // eslint-disable-line react-hooks/exhaustive-deps

  const traceA = useApi<Envelope<LapTrace>>(raceId && a.driver && a.lap ? withSeason(`/telemetry/${raceId}/${a.driver}/laps/${a.lap}?max_points=900`, season) : null);
  const traceB = useApi<Envelope<LapTrace>>(raceId && b.driver && b.lap ? withSeason(`/telemetry/${raceId}/${b.driver}/laps/${b.lap}?max_points=900`, season) : null);

  const race = processed.find((r) => r.race_id === raceId);
  const driverOptions = drivers.data?.data ?? [];

  return (
    <>
      <Card title="Session" sub={drivers.data?.meta.mode === "hosted"
        ? "Race (Grand Prix) session · published traces: each driver's fastest representative lap"
        : "Race (Grand Prix) session · telemetry read from the local dataset, sliced by lap with DuckDB"}
        right={<Provenance meta={traceA.data?.meta ?? drivers.data?.meta} />}>
        <div className="controls">
          <Field label="Track" htmlFor="tl-race">
            <select id="tl-race" className="select" value={raceId} onChange={(e) => { setRaceId(e.target.value); setA({ driver: "", lap: null }); setB({ driver: "", lap: null }); }}>
              {processed.map((r) => <option key={r.race_id} value={r.race_id}>R{r.round} · {r.name}</option>)}
            </select>
          </Field>
          <Field label="Session"><select className="select" disabled value="R"><option value="R">Race</option></select></Field>
          <DriverLapPicker id="a" label="Driver A" color={COLOR_A} sel={a} setSel={setA} drivers={driverOptions} laps={lapsA}
            published={publishedLaps(a.driver)} />
          <DriverLapPicker id="b" label="Driver B" color={COLOR_B} sel={b} setSel={setB} drivers={driverOptions} laps={lapsB}
            published={publishedLaps(b.driver)} optional />
          {race && <span className="faint" style={{ marginLeft: "auto" }}>{race.location}, {race.country} · {race.event_date}</span>}
        </div>
        {drivers.error && <ErrorState error={drivers.error} onRetry={drivers.reload} />}
      </Card>

      {!drivers.error && (
        <>
          <div className="grid g-2">
            <LapCard label="A" color={COLOR_A} state={traceA} />
            {b.driver ? <LapCard label="B" color={COLOR_B} state={traceB} /> : <Card><Empty>Select a second driver to compare.</Empty></Card>}
          </div>
          <TraceCharts a={traceA.data?.data ?? null} b={b.driver ? traceB.data?.data ?? null : null}
            loading={traceA.loading || traceB.loading} />
        </>
      )}
    </>
  );
}

function fastestClean(laps: Lap[]): number | null {
  const clean = laps.filter((l) => l.is_clean_lap && l.lap_time_s !== null);
  const pool = clean.length ? clean : laps.filter((l) => l.lap_time_s !== null);
  if (!pool.length) return null;
  return pool.reduce((best, l) => (l.lap_time_s! < best.lap_time_s! ? l : best)).lap_number;
}

function DriverLapPicker(props: {
  id: string; label: string; color: string; sel: Selection; setSel: (s: Selection) => void;
  drivers: TelemetryDriver[]; laps: ApiState<Envelope<Lap[]>>; optional?: boolean; published?: number[];
}) {
  const laps = props.laps.data?.data ?? [];
  return (
    <>
      <Field label={props.label} htmlFor={`tl-drv-${props.id}`}>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <span aria-hidden style={{ width: 10, height: 10, borderRadius: 3, background: props.color }} />
          <select id={`tl-drv-${props.id}`} className="select" value={props.sel.driver}
            onChange={(e) => props.setSel({ driver: e.target.value, lap: null })}>
            {props.optional && <option value="">— none —</option>}
            {props.drivers.map((d) => <option key={d.driver} value={d.driver}>{d.driver}{d.team ? ` · ${d.team}` : ""}</option>)}
          </select>
        </div>
      </Field>
      <Field label={`${props.label} lap`} htmlFor={`tl-lap-${props.id}`}>
        <select id={`tl-lap-${props.id}`} className="select mono" disabled={!props.sel.driver || !laps.length}
          value={props.sel.lap ?? ""} onChange={(e) => props.setSel({ ...props.sel, lap: Number(e.target.value) })}>
          {!laps.length && <option value="">{props.laps.loading ? "loading…" : "—"}</option>}
          {laps.map((l) => (
            <option key={l.lap_number} value={l.lap_number} disabled={!!props.published && !props.published.includes(l.lap_number)}>
              L{l.lap_number} · {lapTime(l.lap_time_s)} · {compoundLetter(l.compound)}{l.is_clean_lap ? "" : ` · ${l.exclusion_reason ?? "excluded"}`}
            </option>
          ))}
        </select>
      </Field>
    </>
  );
}

function LapCard({ label, color, state }: { label: string; color: string; state: ApiState<Envelope<LapTrace>> }) {
  if (state.error) return <Card><ErrorState error={state.error} onRetry={state.reload} /></Card>;
  if (!state.data) return <Loading height={112} />;
  const lap = state.data.data;
  const stats = lapStats(lap);
  return (
    <div className="card" style={{ borderTop: `3px solid ${color}` }}>
      <div style={{ display: "flex", alignItems: "baseline", gap: 12, flexWrap: "wrap" }}>
        <span className="eyebrow">Lap {label}</span>
        <span className="mono" style={{ fontWeight: 700, fontSize: 16 }}>{lap.driver}</span>
        <span className="faint mono">L{lap.lap}</span>
        <span className="tyre" style={{ borderColor: compoundColor(lap.compound), color: compoundColor(lap.compound) }}
          title={`${lap.compound ?? "Unknown"} · ${lap.tyre_life ?? "?"} laps old`}>{compoundLetter(lap.compound)}</span>
        <span className="faint">{lap.tyre_life !== null ? `${lap.tyre_life} laps old` : ""}</span>
        <span style={{ marginLeft: "auto" }} className="mono stat-value">{lapTime(lap.lap_time_s)}</span>
      </div>
      <div className="grid g-4" style={{ marginTop: 12, gap: 10 }}>
        <Metric label="Top speed" value={`${num(lap.max_speed_kph)} km/h`} />
        <Metric label="Avg speed" value={`${num(stats.avgSpeed, 1)} km/h`} />
        <Metric label="Full throttle" value={pct(stats.fullThrottle)} />
        <Metric label="Braking" value={pct(stats.braking)} />
      </div>
      <div className="faint" style={{ fontSize: 11.5, marginTop: 8 }}>
        {num(lap.samples_total)} samples · {num(lap.lap_distance_m)} m · {stats.gearChanges} gear changes · max {num(stats.maxRpm)} rpm
        {lap.cached ? " · cached" : ""}
      </div>
    </div>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return <div><div className="stat-label">{label}</div><div className="mono" style={{ fontSize: 15, fontWeight: 600 }}>{value}</div></div>;
}

const meters = (d: unknown) => `${num(Number(d))} m`;

function TraceCharts({ a, b, loading }: { a: LapTrace | null; b: LapTrace | null; loading: boolean }) {
  const speed = useMemo(() => mergeChannel("speed_kph", a, b), [a, b]);
  const throttle = useMemo(() => mergeChannel("throttle_pct", a, b), [a, b]);
  const brake = useMemo(() => mergeChannel("brake", a, b), [a, b]);
  const gear = useMemo(() => mergeChannel("gear", a, b), [a, b]);
  const rpm = useMemo(() => mergeChannel("rpm", a, b), [a, b]);
  const delta = useMemo(() => (a && b ? timeDelta(a, b) : []), [a, b]);
  if (!a) return loading ? <Loading height={520} /> : null;
  const names = { a: `${a.driver} L${a.lap}`, b: b ? `${b.driver} L${b.lap}` : "" };
  const finalDelta = delta.length ? delta[delta.length - 1].delta : null;

  return (
    <Card title="Distance-aligned telemetry" sub="All channels share the distance axis; hover to inspect a point on track"
      right={
        <div className="legend">
          <span className="item"><span className="swatch" style={{ background: COLOR_A }} />{names.a}</span>
          {b && <span className="item"><span className="swatch" style={{ background: COLOR_B }} />{names.b}</span>}
        </div>
      }>
      <ChannelChart title="Speed" unit="km/h" data={speed} names={names} height={230} />
      {b && (
        <div style={{ marginTop: 6 }}>
          <div className="eyebrow" style={{ display: "flex", gap: 8 }}>
            Gap {names.b} vs {names.a}
            <span className="mono" style={{ textTransform: "none", color: "var(--text-2)" }}>
              {finalDelta === null ? "" : `${signed(finalDelta, 3, " s")} over the shared distance · positive = B behind · lap-time diff ${signed((b.lap_time_s ?? NaN) - (a.lap_time_s ?? NaN), 3, " s")}`}</span>
          </div>
          <div className="chart" style={{ height: 120 }}>
            <ResponsiveContainer>
              <AreaChart data={delta} syncId="telemetry" margin={{ top: 6, right: 12, left: -6, bottom: 0 }}>
                <CartesianGrid vertical={false} />
                <XAxis dataKey="d" type="number" domain={["dataMin", "dataMax"]} {...axisProps} hide />
                <YAxis {...axisProps} width={46} tickFormatter={(v) => `${v}s`} />
                <ReferenceLine y={0} stroke="var(--axis)" />
                <Tooltip content={<ChartTooltip labelFormat={meters} valueFormat={(v) => signed(v, 3, " s")} />} />
                <Area dataKey="delta" name="Δ time" stroke={COLOR_B} fill={COLOR_B} fillOpacity={0.12} strokeWidth={1.6}
                  isAnimationActive={false} />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </div>
      )}
      <ChannelChart title="Throttle" unit="%" data={throttle} names={names} height={120} domain={[0, 100]} />
      <ChannelChart title="Brake" unit="" data={brake} names={names} height={70} domain={[0, 1]} step ticks={[0, 1]}
        format={(v) => (v ? "on" : "off")} />
      <ChannelChart title="Gear" unit="" data={gear} names={names} height={110} domain={[1, 8]} step ticks={[2, 4, 6, 8]} />
      <ChannelChart title="RPM" unit="rpm" data={rpm} names={names} height={120} domain={["auto", "auto"]}
        tickFormat={(v) => `${(v / 1000).toFixed(1)}k`} />
      <div style={{ textAlign: "center" }} className="faint">Distance (m)</div>
    </Card>
  );
}

function ChannelChart(props: {
  title: string; unit: string; data: { d: number; a?: number | null; b?: number | null }[];
  names: { a: string; b: string }; height: number; domain?: [number | string, number | string];
  step?: boolean; ticks?: number[]; format?: (v: number) => string; tickFormat?: (v: number) => string;
}) {
  const format = props.format ?? ((v: number) => `${num(v, props.unit === "km/h" ? 0 : 0)}${props.unit ? ` ${props.unit}` : ""}`);
  return (
    <div style={{ marginTop: 6 }}>
      <div className="eyebrow">{props.title}{props.unit ? ` (${props.unit})` : ""}</div>
      <div className="chart" style={{ height: props.height }}>
        <ResponsiveContainer>
          <LineChart data={props.data} syncId="telemetry" margin={{ top: 6, right: 12, left: -6, bottom: 0 }}>
            <CartesianGrid vertical={false} />
            <XAxis dataKey="d" type="number" domain={["dataMin", "dataMax"]} {...axisProps}
              tickFormatter={(v) => `${(v / 1000).toFixed(1)}k`} />
            <YAxis {...axisProps} width={46} domain={props.domain ?? ["auto", "auto"]} ticks={props.ticks}
              tickFormatter={(v) => (props.tickFormat ? props.tickFormat(v) : props.format ? props.format(v) : num(v))} />
            <Tooltip content={<ChartTooltip labelFormat={meters} valueFormat={(v) => format(v)} />} />
            <Line dataKey="a" name={props.names.a} stroke={COLOR_A} dot={false} strokeWidth={1.6}
              type={props.step ? "stepAfter" : "linear"} isAnimationActive={false} connectNulls={false} />
            {props.names.b && <Line dataKey="b" name={props.names.b} stroke={COLOR_B} dot={false} strokeWidth={1.6}
              type={props.step ? "stepAfter" : "linear"} isAnimationActive={false} connectNulls={false} />}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}
