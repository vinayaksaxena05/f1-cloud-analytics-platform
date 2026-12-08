import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { useApi } from "../api/client";
import type { Envelope, Operations, PipelineStatus, ProgressionRow, Race, SeasonSummary, Standings } from "../api/types";
import { ChartTooltip, axisProps } from "../charts/ChartTooltip";
import { Async, Card, ErrorState, Loading, Provenance, Stat, StatusBadge } from "../components/ui";
import { num, relative, titleCase, utc } from "../lib/format";
import { useSeason, withSeason } from "../lib/season";
import { SERIES } from "../lib/theme";

export function Overview() {
  const { season } = useSeason();
  const summary = useApi<Envelope<SeasonSummary>>(`/season/${season}/summary`);
  const standings = useApi<Envelope<Standings>>(`/season/${season}/standings`);
  const progression = useApi<Envelope<ProgressionRow[]>>(`/season/${season}/progression?top=5`);
  const races = useApi<Envelope<Race[]>>(withSeason("/races", season));
  const pipeline = useApi<Envelope<PipelineStatus>>("/pipeline/status?limit=6");
  const ops = useApi<Envelope<Operations>>("/pipeline/operations");

  return (
    <>
      <SummaryTiles state={summary} />
      <div className="grid g-3">
        <Card className="span-2" title="Championship progression" sub="Cumulative Grand Prix points, top 5 drivers"
          right={<Provenance meta={progression.data?.meta} />}>
          <Async state={progression} height={300}>{(env) => <ProgressionChart rows={env.data} />}</Async>
        </Card>
        <Card title="Pipeline health" sub="AWS Lambda ETL · DynamoDB status · alarms"
          right={<Provenance meta={pipeline.data?.meta} />}>
          <PipelineHealth pipeline={pipeline} ops={ops} />
        </Card>
      </div>
      <div className="grid g-3">
        <Card title="Driver standings" sub={standings.data?.data.points_basis ?? "Grand Prix points"}
          right={<Provenance meta={standings.data?.meta} />}>
          <Async state={standings} height={420}>{(env) => <DriverTable standings={env.data} />}</Async>
        </Card>
        <Card title="Constructors" sub="Points by team" right={<Provenance meta={standings.data?.meta} />}>
          <Async state={standings} height={420}>{(env) => <TeamBars standings={env.data} />}</Async>
        </Card>
        <Card title="Season calendar" sub="Winner per round" right={<Provenance meta={races.data?.meta} />}>
          <Async state={races} height={420}>{(env) => <Calendar races={env.data} />}</Async>
        </Card>
      </div>
    </>
  );
}

function SummaryTiles({ state }: { state: ReturnType<typeof useApi<Envelope<SeasonSummary>>> }) {
  if (state.error) return <Card><ErrorState error={state.error} onRetry={state.reload} /></Card>;
  if (!state.data) return <div className="grid g-6">{Array.from({ length: 6 }, (_, i) => <Loading key={i} height={96} />)}</div>;
  const s = state.data.data;
  return (
    <div className="grid g-6">
      <Stat accent label="Championship leader" value={s.leader?.driver ?? "—"}
        foot={s.leader ? `${s.leader.full_name} · ${num(s.leader.points)} pts` : undefined} />
      <Stat label="Constructors' leader" value={s.constructor_leader?.team ?? "—"}
        foot={s.constructor_leader ? `${num(s.constructor_leader.points)} pts · ${s.constructor_leader.wins} wins` : undefined} />
      <Stat label="Races processed" value={<span className="mono">{s.races_processed}/{s.races_in_calendar}</span>}
        foot={`${s.drivers} drivers · ${s.teams} teams`} />
      <Stat label="Laps analysed" value={<span className="mono">{num(s.laps)}</span>}
        foot={`${num(s.clean_laps)} clean (${((s.clean_laps / Math.max(s.laps, 1)) * 100).toFixed(0)}%)`} />
      <Stat label="Pit stops detected" value={<span className="mono">{num(s.pit_stops)}</span>}
        foot="Tyre changes; pit-lane passes excluded" />
      <Stat label="Data freshness" value={relative(s.last_processed_at)}
        foot={<span title={utc(s.last_processed_at)}>last ETL run · {state.data.meta.verified ? "verified" : "demo"}</span>} />
    </div>
  );
}

function ProgressionChart({ rows }: { rows: ProgressionRow[] }) {
  const drivers = [...new Set(rows.filter((r) => r.round === Math.max(...rows.map((x) => x.round)))
    .sort((a, b) => b.cumulative_points - a.cumulative_points).map((r) => r.driver))];
  const byRound = new Map<number, Record<string, number | string>>();
  for (const r of rows) {
    const row = byRound.get(r.round) ?? { round: r.round, race: titleCase(r.race_id) };
    row[r.driver] = r.cumulative_points;
    byRound.set(r.round, row);
  }
  const data = [...byRound.values()].sort((a, b) => Number(a.round) - Number(b.round));
  const last = data[data.length - 1] ?? {};
  return (
    <>
      <div className="legend" style={{ marginBottom: 8 }}>
        {drivers.map((d, i) => (
          <span className="item" key={d}><span className="swatch" style={{ background: SERIES[i] }} />{d}
            <span className="mono faint">{num(Number(last[d]))}</span></span>
        ))}
      </div>
      <div className="chart" style={{ height: 400 }}>
        <ResponsiveContainer>
          <LineChart data={data} margin={{ top: 6, right: 12, left: -8, bottom: 0 }}>
            <CartesianGrid vertical={false} />
            <XAxis dataKey="round" {...axisProps} tickFormatter={(v) => `R${v}`} />
            <YAxis {...axisProps} width={44} />
            <Tooltip content={<ChartTooltip labelFormat={(round) => {
              const row = data.find((d) => d.round === round);
              return `Round ${round} · ${row?.race ?? ""}`;
            }} valueFormat={(v) => `${num(v)} pts`} />} />
            {drivers.map((d, i) => (
              // Linear segments: a smoothed curve would invent values between rounds.
              <Line key={d} type="linear" dataKey={d} name={d} stroke={SERIES[i]} strokeWidth={2}
                dot={data.length <= 8 ? { r: 3, strokeWidth: 0, fill: SERIES[i] } : false}
                activeDot={{ r: 4, strokeWidth: 2, stroke: "var(--card)" }} isAnimationActive={false} />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </>
  );
}

function DriverTable({ standings }: { standings: Standings }) {
  const max = Math.max(...standings.drivers.map((d) => d.points), 1);
  const withSprints = standings.drivers_with_sprints;
  return (
    <>
    {withSprints && (
      <details style={{ marginBottom: 8 }}>
        <summary className="faint" style={{ cursor: "pointer" }}>{standings.points_basis_with_sprints} · leader{" "}
          <span className="mono">{withSprints[0]?.driver} {num(withSprints[0]?.points)}</span></summary>
        <table className="data"><thead><tr><th>Pos</th><th>Driver</th><th className="r">GP</th><th className="r">Sprint</th><th className="r">Total</th></tr></thead>
          <tbody>{withSprints.slice(0, 10).map((d) => (
            <tr key={d.driver}><td className="mono">{d.standing}</td><td className="mono">{d.driver}</td>
              <td className="r mono">{num(d.gp_points)}</td><td className="r mono">{num(d.sprint_points)}</td>
              <td className="r mono">{num(d.points)}</td></tr>))}</tbody></table>
      </details>
    )}
    <div className="table-wrap" style={{ "--table-max": "430px" } as React.CSSProperties}>
      <table className="data">
        <thead><tr><th>Pos</th><th>Driver</th><th>Points</th><th className="r">Wins</th></tr></thead>
        <tbody>
          {standings.drivers.map((d) => (
            <tr key={d.driver}>
              <td><span className={`pos ${d.standing === 1 ? "p1" : ""}`}>{d.standing}</span></td>
              <td><span className="mono" style={{ fontWeight: 600 }}>{d.driver}</span> <span className="faint">{d.team}</span></td>
              <td>
                <div className="bar-cell">
                  <div className="track"><div className={`fill ${d.standing === 1 ? "lead" : ""}`} style={{ width: `${(d.points / max) * 100}%` }} /></div>
                  <span className="mono" style={{ width: 34, textAlign: "right" }}>{num(d.points)}</span>
                </div>
              </td>
              <td className="r mono">{d.wins}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
    </>
  );
}

function TeamBars({ standings }: { standings: Standings }) {
  const max = Math.max(...standings.teams.map((t) => t.points), 1);
  return (
    <ul className="list">
      {standings.teams.map((t) => (
        <li key={t.team} style={{ flexDirection: "column", alignItems: "stretch", gap: 6 }}>
          <div style={{ display: "flex", justifyContent: "space-between" }}>
            <span><span className="faint mono" style={{ marginRight: 8 }}>{t.standing}</span>{t.team}</span>
            <span className="mono">{num(t.points)}</span>
          </div>
          <div className="bar-cell" style={{ minWidth: 0 }}>
            <div className="track"><div className={`fill ${t.standing === 1 ? "lead" : ""}`} style={{ width: `${(t.points / max) * 100}%` }} /></div>
          </div>
        </li>
      ))}
    </ul>
  );
}

function Calendar({ races }: { races: Race[] }) {
  return (
    <div className="table-wrap" style={{ "--table-max": "430px" } as React.CSSProperties}>
      <table className="data">
        <thead><tr><th>Rd</th><th>Grand Prix</th><th>Winner</th></tr></thead>
        <tbody>
          {races.map((r) => (
            <tr key={r.race_id}>
              <td className="mono faint">{r.round}</td>
              <td>{r.name.replace(" Grand Prix", "")}{r.rainfall && <span title="Rain observed" className="faint"> · wet</span>}</td>
              <td className="mono">{r.processed ? r.winner ?? "—" : <span className="faint">not processed</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function PipelineHealth({ pipeline, ops }: {
  pipeline: ReturnType<typeof useApi<Envelope<PipelineStatus>>>;
  ops: ReturnType<typeof useApi<Envelope<Operations>>>;
}) {
  if (pipeline.error) return <ErrorState error={pipeline.error} onRetry={pipeline.reload} />;
  if (!pipeline.data) return <Loading height={300} />;
  const { summary, runs } = pipeline.data.data;
  const alarms = ops.data?.data.alarms ?? [];
  const firing = alarms.filter((a) => a.state === "ALARM");
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      <div className="grid g-2" style={{ gap: 10 }}>
        <div><div className="stat-label">Datasets succeeded</div>
          <div className="stat-value mono">{summary.counts.SUCCEEDED ?? 0}<span className="faint" style={{ fontSize: 15 }}>/{summary.datasets}</span></div></div>
        <div><div className="stat-label">Median ETL run</div>
          <div className="stat-value mono">{summary.duration_ms ? `${(summary.duration_ms.median / 1000).toFixed(2)}s` : "—"}</div></div>
      </div>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
        {Object.entries(summary.counts).map(([status, n]) => <span key={status}><StatusBadge status={`${status}`} /> <span className="mono">{n}</span></span>)}
      </div>
      <div>
        <div className="eyebrow" style={{ marginBottom: 6 }}>Alarms & failure queue</div>
        {ops.error ? <span className="badge warn" title={ops.error.message}>{ops.error.code}</span>
          : !ops.data ? <Loading height={40} />
          : <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              <span className={`badge ${firing.length ? "bad" : "ok"}`}><span className="dot" />{firing.length ? `${firing.length} alarm(s) firing` : `${alarms.length} alarms OK`}</span>
              <span className={`badge ${ops.data.data.dlq.visible ? "bad" : "ok"}`}><span className="dot" />DLQ {ops.data.data.dlq.visible}</span>
              <span className="badge"><span className="mono">{ops.data.data.metrics.invocations}</span>&nbsp;invocations / 24h</span>
            </div>}
      </div>
      <div>
        <div className="eyebrow" style={{ marginBottom: 2 }}>Recent processing activity</div>
        <ul className="list">
          {runs.slice(0, 5).map((r) => (
            <li key={r.dataset_id}>
              <StatusBadge status={r.status} />
              <span className="mono" style={{ flex: 1 }}>{r.dataset_id}</span>
              <span className="faint" title={utc(r.updated_at)}>{relative(r.updated_at)}</span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
