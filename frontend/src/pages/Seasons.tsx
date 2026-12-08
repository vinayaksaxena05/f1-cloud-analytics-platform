import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError, postJson, useApi } from "../api/client";
import { isHosted } from "../api/hosted";
import type {
  Envelope, Job, JobRace, Race, SeasonEntry, SeasonsPayload, SeasonSummary, Standings, ValidationCheck,
} from "../api/types";
import { Async, Card, Empty, ErrorState, Field, Provenance, StatusBadge } from "../components/ui";
import { num, relative, utc } from "../lib/format";
import { useSeason, withSeason } from "../lib/season";

const TOKEN_KEY = "apex.operatorToken";
const ACTIVE = new Set(["QUEUED", "RUNNING"]);

export function Seasons() {
  const { seasons } = useSeason();
  const [dialog, setDialog] = useState<SeasonEntry | null>(null);
  const [watching, setWatching] = useState<string | null>(null);
  const payload = seasons.data?.data;
  const activeJob = payload?.active_job?.job_id ?? null;
  useEffect(() => { if (activeJob) setWatching(activeJob); }, [activeJob]);

  return (
    <>
      {!isHosted() && (
        <div className="banner warn" role="note">
          <strong>Local mode.</strong> Season processing runs only on the AWS-hosted APEX; this local app serves the
          protected 2025 baseline. See <span className="mono">docs/multi-season-processing.md</span>.
        </div>
      )}
      <Card title="Seasons" sub="Availability per season · processing runs on AWS (Lambda), never on this device"
        right={<Provenance meta={seasons.data?.meta} />}>
        <Async state={seasons} height={220}>
          {(env) => <SeasonGrid payload={env.data} onProcess={setDialog} onWatch={setWatching} />}
        </Async>
      </Card>
      {watching && <JobMonitor jobId={watching} onRetried={setWatching} onChanged={seasons.reload} />}
      <RecentJobs onWatch={setWatching} />
      <CrossSeason seasons={payload?.seasons ?? []} />
      {dialog && payload && (
        <ProcessDialog entry={dialog} payload={payload} onClose={() => setDialog(null)}
          onStarted={(job) => { setDialog(null); setWatching(job.job_id); seasons.reload(); }} />
      )}
    </>
  );
}

function seasonTone(entry: SeasonEntry): string {
  if (ACTIVE.has(entry.status)) return entry.status;
  return entry.data_status === "NOT_PROCESSED" ? "NOT PROCESSED" : entry.data_status;
}

function SeasonGrid({ payload, onProcess, onWatch }: {
  payload: SeasonsPayload; onProcess: (e: SeasonEntry) => void; onWatch: (job: string) => void;
}) {
  const { setSeason } = useSeason();
  const navigate = useNavigate();
  const busy = payload.active_job !== null;
  return (
    <>
      <div className="grid g-4">
        {payload.seasons.map((s) => {
          const available = s.data_status === "AVAILABLE" || s.data_status === "PARTIAL";
          const blocked = s.protected ? "Protected baseline" : !payload.policy.jobs_enabled ? "Processing disabled"
            : busy ? `Job running for ${payload.active_job?.season}` : null;
          return (
            <div key={s.season} className="card" style={{ boxShadow: "none", background: "var(--bg-raised)" }}
              data-testid={`season-${s.season}`}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                <span className="mono" style={{ fontSize: 20, fontWeight: 700 }}>{s.season}</span>
                <StatusBadge status={seasonTone(s)} />
              </div>
              <div className="faint" style={{ fontSize: 12, margin: "6px 0 10px", minHeight: 32 }}>
                {s.races_available !== null && s.races_expected !== null
                  ? <>{s.races_available}/{s.races_expected} races{s.protected ? " · protected" : ""}</>
                  : s.protected ? "protected baseline" : "not processed yet"}
                {s.last_job_status && s.last_job_status !== s.data_status && <> · last job {s.last_job_status.toLowerCase()}</>}
                {s.validation_summary && <> · checks {s.validation_summary.passed}✓ {s.validation_summary.warnings}⚠ {s.validation_summary.failures}✗</>}
              </div>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {available && <button className="btn" onClick={() => { setSeason(s.season); navigate("/overview"); }}>Explore</button>}
                {ACTIVE.has(s.status) && s.active_job_id && <button className="btn" onClick={() => onWatch(s.active_job_id!)}>Monitor</button>}
                {!ACTIVE.has(s.status) && s.last_job_id && <button className="btn" onClick={() => onWatch(s.last_job_id!)}>Last job</button>}
                {!s.protected && !ACTIVE.has(s.status) && (
                  <button className="btn primary" disabled={!!blocked || !isHosted()} title={blocked ?? ""}
                    onClick={() => onProcess(s)}>{available ? "Reprocess…" : s.data_status === "FAILED" ? "Retry…" : "Process Season"}</button>
                )}
              </div>
            </div>
          );
        })}
      </div>
      <p className="faint" style={{ fontSize: 12, marginBottom: 0 }}>
        Limits: one job at a time · {payload.policy.max_jobs_per_day} jobs per UTC day · {payload.policy.worker_concurrency} races
        in parallel · a job is failed after {Math.round(payload.policy.max_job_runtime_s / 60)} min. Supported seasons
        {" "}{payload.policy.min_season}–{payload.policy.max_season} (FastF1 lap timing starts in 2018).
        {payload.recovered?.length ? ` Recovered: ${payload.recovered.join("; ")}.` : ""}
      </p>
    </>
  );
}

function ProcessDialog({ entry, payload, onClose, onStarted }: {
  entry: SeasonEntry; payload: SeasonsPayload; onClose: () => void; onStarted: (job: Job) => void;
}) {
  const available = entry.data_status === "AVAILABLE";
  const [token, setToken] = useState(() => sessionStorage.getItem(TOKEN_KEY) ?? "");
  const [telemetry, setTelemetry] = useState(true);
  const [reprocess, setReprocess] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [sending, setSending] = useState(false);
  const est = payload.policy.estimate;
  const minutes = (races: number) => Math.ceil((races * est.seconds_per_race) / payload.policy.worker_concurrency / 60);
  const gbSeconds = 24 * est.seconds_per_race * 2;

  async function submit() {
    setSending(true);
    setError(null);
    try {
      const body = { season: entry.season, include_telemetry: telemetry, ...(available ? { reprocess } : {}) };
      const env = await postJson<Envelope<Job>>("/jobs", body, token.trim());
      sessionStorage.setItem(TOKEN_KEY, token.trim());
      onStarted(env.data);
    } catch (err) {
      setError(err instanceof ApiError ? err : new ApiError(0, "unknown", String(err)));
    } finally {
      setSending(false);
    }
  }

  return (
    <div role="dialog" aria-modal="true" aria-labelledby="process-title"
      style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,.55)", display: "grid", placeItems: "center", zIndex: 50 }}>
      <div className="card" style={{ width: "min(560px, 92vw)" }}>
        <h2 id="process-title" className="card-title" style={{ fontSize: 18 }}>Process the {entry.season} season?</h2>
        <dl className="kv" style={{ margin: "12px 0" }}>
          <dt>Season</dt><dd className="mono">{entry.season}</dd>
          <dt>Expected workload</dt>
          <dd>{est.races_per_season} completed Grand Prix · race, qualifying and sprint sessions where they exist ·
            about {minutes(20)}–{minutes(24)} min with {payload.policy.worker_concurrency} races in parallel
            <div className="faint" style={{ fontSize: 12 }}>Estimate from measurement ({est.basis}); not a promise.</div></dd>
          <dt>Compute</dt>
          <dd>AWS Lambda (season worker, 2 GB), ~{num(gbSeconds)} GB-s of the 400,000 GB-s monthly always-free allowance.
            Small S3 storage and request usage is metered against Free-plan credits (well under USD 0.01).
            <strong> No out-of-pocket charge on this Free-plan account.</strong></dd>
          <dt>Safety</dt><dd>Completed seasons, including the protected 2025 baseline, are never modified. Failed races can be retried.</dd>
        </dl>
        <div className="controls" style={{ flexDirection: "column", alignItems: "stretch", gap: 10 }}>
          <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <input type="checkbox" checked={telemetry} onChange={(e) => setTelemetry(e.target.checked)} />
            Include telemetry metrics and fastest-lap traces (~100 MB download per race, adds ~30–45 s per race)
          </label>
          {available && (
            <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <input type="checkbox" checked={reprocess} onChange={(e) => setReprocess(e.target.checked)} />
              I want to reprocess this already-available season
            </label>
          )}
          <Field label="Operator token" htmlFor="op-token">
            <input id="op-token" className="input mono" type="password" autoComplete="off" value={token}
              onChange={(e) => setToken(e.target.value)} placeholder="from .apex/operator-token.txt" />
          </Field>
          <span className="faint" style={{ fontSize: 12 }}>Kept only for this browser tab session. Required because jobs start cloud compute.</span>
        </div>
        {error && <div style={{ marginTop: 10 }}><ErrorState error={error} /></div>}
        <div style={{ display: "flex", gap: 8, justifyContent: "flex-end", marginTop: 14 }}>
          <button className="btn" onClick={onClose} disabled={sending}>Cancel</button>
          <button className="btn primary" onClick={submit} disabled={sending || !token.trim() || (available && !reprocess)}>
            {sending ? "Submitting…" : `Process ${entry.season}`}</button>
        </div>
      </div>
    </div>
  );
}

function JobMonitor({ jobId, onRetried, onChanged }: { jobId: string; onRetried: (id: string) => void; onChanged: () => void }) {
  const [active, setActive] = useState(true);
  // 10 s polling while active keeps reads well inside the table's 2 RCU (always-free tier).
  const job = useApi<Envelope<Job>>(`/jobs/${jobId}`, active ? 10_000 : undefined);
  const status = job.data?.data.status;
  useEffect(() => {
    if (status && !ACTIVE.has(status)) {
      setActive(false);
      onChanged();
    } else if (status) setActive(true);
  }, [status]); // eslint-disable-line react-hooks/exhaustive-deps
  const [retryError, setRetryError] = useState<ApiError | null>(null);

  async function retry() {
    setRetryError(null);
    try {
      const env = await postJson<Envelope<Job>>(`/jobs/${jobId}/retry`, {}, sessionStorage.getItem(TOKEN_KEY) ?? "");
      onRetried(env.data.job_id);
      onChanged();
    } catch (err) {
      setRetryError(err instanceof ApiError ? err : new ApiError(0, "unknown", String(err)));
    }
  }

  return (
    <Card title={<>Job <span className="mono">{jobId}</span></>} sub="Status reported by the season worker (DynamoDB job record)"
      right={<Provenance meta={job.data?.meta} />}>
      <Async state={job} height={200}>
        {(env) => <JobDetail job={env.data} onRetry={retry} retryError={retryError} />}
      </Async>
    </Card>
  );
}

export function JobDetail({ job, onRetry, retryError }: { job: Job; onRetry?: () => void; retryError?: ApiError | null }) {
  const done = job.races_succeeded + job.races_failed;
  const known = job.races_expected !== null && job.races_expected > 0;
  return (
    <>
      <div className="grid g-6" style={{ gap: 12 }}>
        <div><div className="stat-label">Status</div><StatusBadge status={job.status} />
          {job.finalizing && <span className="faint"> · validating + publishing</span>}</div>
        <div><div className="stat-label">Requested</div><span title={utc(job.requested_at)}>{relative(job.requested_at)}</span></div>
        <div><div className="stat-label">Started</div><span title={utc(job.started_at)}>{job.started_at ? relative(job.started_at) : "—"}</span></div>
        <div><div className="stat-label">Completed</div><span title={utc(job.completed_at)}>{job.completed_at ? relative(job.completed_at) : "—"}</span></div>
        <div><div className="stat-label">Races processed</div>
          <span className="mono" data-testid="races-progress">{known ? `${done} / ${job.races_expected}` : "race list not known yet"}</span></div>
        <div><div className="stat-label">Last heartbeat</div><span title={utc(job.heartbeat_at)}>{relative(job.heartbeat_at)}</span></div>
      </div>
      {known && (
        // Progress is drawn only from counts the worker recorded; no estimated percentage is shown.
        <div className="progress" role="progressbar" aria-valuemin={0} aria-valuemax={job.races_expected!} aria-valuenow={done}
          aria-label="Races processed">
          <div className="ok" style={{ width: `${(job.races_succeeded / job.races_expected!) * 100}%` }} />
          <div className="bad" style={{ width: `${(job.races_failed / job.races_expected!) * 100}%` }} />
        </div>
      )}
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", margin: "8px 0" }}>
        {Object.entries(job.race_states).map(([state, n]) => <span key={state}><StatusBadge status={state} /> <span className="mono">{n}</span></span>)}
        {job.retry_of && <span className="badge">retry of <span className="mono">&nbsp;{job.retry_of}</span></span>}
        {job.reprocess && <span className="badge warn">reprocess</span>}
        <span className="badge">telemetry {job.include_telemetry ? "on" : "off"}</span>
        <span className="badge">pipeline v{job.pipeline_version}</span>
      </div>
      {job.errors.length > 0 && (
        <div className="state error" role="alert" style={{ alignItems: "flex-start", textAlign: "left" }}>
          <div className="title">Failure reason{job.errors.length > 1 ? "s" : ""}</div>
          <ul style={{ margin: 0, paddingLeft: 18 }}>{job.errors.map((e) => <li key={e} className="mono" style={{ fontSize: 12 }}>{e}</li>)}</ul>
        </div>
      )}
      {(job.status === "FAILED" || job.status === "PARTIAL") && onRetry && (
        <div style={{ margin: "10px 0" }}>
          <button className="btn primary" onClick={onRetry}>Retry failed races</button>
          <span className="faint" style={{ marginLeft: 8 }}>Completed races are skipped (no re-download).</span>
          {retryError && <ErrorState error={retryError} />}
        </div>
      )}
      {job.races.length > 0 && <RaceTable races={job.races} />}
      {job.validation && <ValidationList checks={job.validation.checks} />}
    </>
  );
}

function RaceTable({ races }: { races: JobRace[] }) {
  return (
    <div className="table-wrap" style={{ "--table-max": "360px", marginTop: 10 } as React.CSSProperties}>
      <table className="data">
        <thead><tr><th>Rd</th><th>Event</th><th>Status</th><th>Sessions</th><th>Telemetry</th><th className="r">Time</th><th>Notes</th></tr></thead>
        <tbody>
          {races.map((r) => (
            <tr key={r.race_id}>
              <td className="mono faint">{r.round}</td>
              <td>{r.name}{r.event_format && r.event_format !== "conventional" ? <span className="faint"> · sprint</span> : ""}</td>
              <td><StatusBadge status={r.status} /></td>
              <td className="mono">{r.sessions?.length ? `R ${r.sessions.join(" ")}` : r.status === "SKIPPED" ? "kept" : "—"}</td>
              <td className="mono">{r.telemetry ? `${r.telemetry.lap_traces} traces` : "—"}</td>
              <td className="r mono">{r.duration_s !== undefined ? `${r.duration_s}s` : ""}</td>
              <td className="faint" style={{ whiteSpace: "normal", maxWidth: 380 }}>{r.error ?? r.note ?? (r.warnings?.length ? r.warnings.join("; ") : "")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ValidationList({ checks }: { checks: ValidationCheck[] }) {
  return (
    <div style={{ marginTop: 12 }}>
      <div className="eyebrow">Season validation</div>
      <ul className="list">
        {checks.map((c) => (
          <li key={c.name} style={{ alignItems: "flex-start" }}>
            <StatusBadge status={c.status === "pass" ? "OK" : c.status === "warn" ? "WARN" : "FAILED"} />
            <span style={{ flex: 1 }}><strong>{c.name}</strong> <span className="faint">{c.detail}</span></span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function RecentJobs({ onWatch }: { onWatch: (id: string) => void }) {
  const jobs = useApi<Envelope<Job[]>>(isHosted() ? "/jobs?limit=10" : null);
  if (!isHosted()) return null;
  return (
    <Card title="Recent jobs" sub="Newest first" right={<Provenance meta={jobs.data?.meta} />}>
      <Async state={jobs} height={120}>
        {(env) => env.data.length === 0 ? <Empty>No season jobs yet.</Empty> : (
          <ul className="list">
            {env.data.map((j) => (
              <li key={j.job_id} className="clickable" onClick={() => onWatch(j.job_id)} style={{ cursor: "pointer" }}>
                <StatusBadge status={j.status} />
                <span className="mono" style={{ flex: 1 }}>{j.job_id}</span>
                <span className="mono">{j.races_expected !== null ? `${j.races_succeeded + j.races_failed}/${j.races_expected}` : ""}</span>
                <span className="faint" title={utc(j.requested_at)}>{relative(j.requested_at)}</span>
              </li>
            ))}
          </ul>
        )}
      </Async>
    </Card>
  );
}

// ------------------------------------------------------------------ cross-season comparison
function CrossSeason({ seasons }: { seasons: SeasonEntry[] }) {
  const ready = seasons.filter((s) => s.data_status === "AVAILABLE" || s.data_status === "PARTIAL").map((s) => s.season);
  return (
    <Card title="Cross-season comparison" sub="Each season's own published data; incomparable or missing values are shown as such, never filled in">
      {ready.length === 0 ? <Empty>No processed seasons yet.</Empty> : (
        <div className="table-wrap">
          <table className="data">
            <thead><tr><th>Season</th><th>Races</th><th>Format</th><th>Champion (points basis)</th><th>Constructors</th>
              <th className="r">Pit stops / driver-race</th><th>Tyre degradation (s/lap, median)</th><th>Fastest relative pace</th></tr></thead>
            <tbody>{ready.map((s) => <SeasonRow key={s} season={s} />)}</tbody>
          </table>
          <p className="faint" style={{ fontSize: 12 }}>Degradation slopes include fuel burn-off and are comparable between compounds within a
            season, not as absolute tyre wear across seasons. Sprint points are included only for seasons whose sprint
            results were all ingested.</p>
        </div>
      )}
    </Card>
  );
}

interface Tyres {
  compounds: { compound: string; median_degradation_s_per_lap: number }[];
  stops?: { pit_stops: number; races: number; stops_per_driver_race: number | null };
}
interface PaceRow { driver: string; team: string; avg_relative_pace: number; races_with_pace: number }

function SeasonRow({ season }: { season: number }) {
  const summary = useApi<Envelope<SeasonSummary>>(`/season/${season}/summary`);
  const standings = useApi<Envelope<Standings>>(`/season/${season}/standings`);
  const tyres = useApi<Envelope<Tyres>>(`/season/${season}/tyres`);
  const pace = useApi<Envelope<PaceRow[]>>(`/season/${season}/pace?min_races=3`);
  const races = useApi<Envelope<Race[]>>(withSeason("/races", season));
  const s = summary.data?.data;
  const st = standings.data?.data;
  const sprintEvents = (races.data?.data ?? []).filter((r) => r.event_format && r.event_format !== "conventional").length;
  const formatKnown = (races.data?.data ?? []).some((r) => r.event_format);
  const champion = st?.drivers_with_sprints?.[0] ?? null;
  const missing = <span className="faint" title="not published">—</span>;
  return (
    <tr>
      <td className="mono" style={{ fontWeight: 700 }}>{season}</td>
      <td className="mono">{s ? `${s.races_processed}/${s.races_in_calendar}` : summary.error ? missing : "…"}</td>
      <td>{!races.data ? "…" : formatKnown ? `${sprintEvents} sprint weekend${sprintEvents === 1 ? "" : "s"}` : <span className="faint">not recorded</span>}</td>
      <td>{champion ? <><span className="mono">{champion.driver} {num(champion.points)}</span> <span className="faint">GP+sprint</span></>
        : s?.leader ? <><span className="mono">{s.leader.driver} {num(s.leader.points)}</span> <span className="faint">GP only</span></> : missing}</td>
      <td>{s?.constructor_leader ? `${s.constructor_leader.team} ${num(s.constructor_leader.points)}` : missing}</td>
      <td className="r mono">{tyres.data?.data.stops?.stops_per_driver_race ?? missing}</td>
      <td className="mono">{tyres.data ? tyres.data.data.compounds.map((c) => `${c.compound[0]} ${c.median_degradation_s_per_lap >= 0 ? "+" : ""}${c.median_degradation_s_per_lap}`).join(" · ") || missing : missing}</td>
      <td className="mono">{pace.data?.data[0] ? `${pace.data.data[0].driver} ${((pace.data.data[0].avg_relative_pace - 1) * 100).toFixed(2)}%` : missing}</td>
    </tr>
  );
}
