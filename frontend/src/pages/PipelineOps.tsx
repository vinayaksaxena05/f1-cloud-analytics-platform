import { Fragment, useState } from "react";
import { useApi } from "../api/client";
import type { Envelope, Operations, PipelineStatus, RunStatus, WorkerOps } from "../api/types";
import { Async, Card, Empty, ErrorState, Loading, Provenance, Segmented, Stat, StatusBadge } from "../components/ui";
import { IconRefresh } from "../components/icons";
import { bytes, num, relative, utc } from "../lib/format";

type Filter = "ALL" | "SUCCEEDED" | "FAILED" | "REJECTED" | "IN_PROGRESS";

export function PipelineOps() {
  const [filter, setFilter] = useState<Filter>("ALL");
  const status = useApi<Envelope<PipelineStatus>>(`/pipeline/status?limit=500${filter === "ALL" ? "" : `&status=${filter}`}`);
  const ops = useApi<Envelope<Operations>>("/pipeline/operations");
  const summary = status.data?.data.summary;

  return (
    <>
      {status.error ? <Card><ErrorState error={status.error} onRetry={status.reload} /></Card> : !summary ? (
        <div className="grid g-6">{Array.from({ length: 6 }, (_, i) => <Loading key={i} height={96} />)}</div>
      ) : (
        <div className="grid g-6">
          <Stat accent label="Datasets tracked" value={<span className="mono">{summary.datasets}</span>} foot="one per race" />
          <Stat label="Succeeded" value={<span className="mono" style={{ color: "var(--ok-text)" }}>{summary.counts.SUCCEEDED ?? 0}</span>} />
          <Stat label="Failed / rejected" value={<span className="mono" style={{ color: (summary.counts.FAILED ?? 0) + (summary.counts.REJECTED ?? 0) ? "var(--bad-text)" : undefined }}>
            {(summary.counts.FAILED ?? 0) + (summary.counts.REJECTED ?? 0)}</span>} foot={`${summary.counts.IN_PROGRESS ?? 0} in progress`} />
          <Stat label="Median run" value={<span className="mono">{summary.duration_ms ? `${(summary.duration_ms.median / 1000).toFixed(2)}s` : "—"}</span>}
            foot={summary.duration_ms ? `min ${summary.duration_ms.min} · max ${summary.duration_ms.max} ms` : undefined} />
          <Stat label="Quality warnings" value={<span className="mono">{summary.with_warnings}</span>} foot="datasets with nulls within budget" />
          <Stat label="Latest update" value={relative(summary.latest_update)} foot={utc(summary.latest_update)} />
        </div>
      )}

      <div className="grid g-3">
        <Card title="ETL function" sub="AWS Lambda · read-only describe" right={<Provenance meta={ops.data?.meta} />}>
          <Async state={ops} height={260}>{(env) => <LambdaPanel ops={env.data} />}</Async>
        </Card>
        <Card title="Failure handling" sub="Async retries → SQS dead-letter queue → alarm → SNS email">
          <Async state={ops} height={260}>{(env) => <FailurePanel ops={env.data} />}</Async>
        </Card>
        <Card title="Alarms" sub="CloudWatch, with recent state transitions"
          right={<button className="btn icon" onClick={ops.reload} aria-label="Refresh operations" title="Refresh"><IconRefresh /></button>}>
          <Async state={ops} height={260}>{(env) => <AlarmPanel ops={env.data} />}</Async>
        </Card>
      </div>

      {ops.data?.data.worker && (
        <Card title="Season worker" sub="On-demand processing of additional seasons (separate from the race ETL above and from site health)"
          right={<Provenance meta={ops.data.meta} />}>
          <WorkerPanel worker={ops.data.data.worker} />
        </Card>
      )}

      <Card title="Processing runs" sub="Latest run per dataset, from the DynamoDB status table"
        right={<>
          <Segmented label="Filter by status" value={filter} onChange={setFilter} options={[
            { value: "ALL", label: "All" }, { value: "SUCCEEDED", label: "Succeeded" }, { value: "FAILED", label: "Failed" },
            { value: "REJECTED", label: "Rejected" }, { value: "IN_PROGRESS", label: "In progress" }]} />
          <Provenance meta={status.data?.meta} />
        </>}>
        <Async state={status} height={400}>{(env) => <RunsTable runs={env.data.runs} />}</Async>
      </Card>
    </>
  );
}

function LambdaPanel({ ops }: { ops: Operations }) {
  const l = ops.lambda;
  const m = ops.metrics;
  return (
    <>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 12 }}>
        <StatusBadge status={l.state === "Active" ? "OK" : l.state} />
        <span className="badge">{l.runtime} · {l.architecture}</span>
        <span className="badge">{l.in_vpc ? `private VPC · ${l.subnet_count} subnets` : "no VPC"}</span>
      </div>
      <dl className="kv">
        <dt>Function</dt><dd className="mono">{l.function_name}</dd>
        <dt>Memory / timeout</dt><dd className="mono">{l.memory_mb} MB / {l.timeout_s} s</dd>
        <dt>Package</dt><dd className="mono" title={`CodeSha256 ${l.code_sha256}…`}>{bytes(l.code_size_bytes)} · {l.code_sha256.slice(0, 8)}</dd>
        <dt>Last deployed</dt><dd title={l.last_modified}>{relative(l.last_modified)}</dd>
        <dt>Invocations ({m.window_hours}h)</dt><dd className="mono">{num(m.invocations)}</dd>
        <dt>Errors / throttles</dt><dd className="mono" style={{ color: m.errors ? "var(--bad-text)" : undefined }}>{m.errors} / {m.throttles}</dd>
        <dt>Avg duration</dt><dd className="mono">{m.avg_duration_ms !== null ? `${num(m.avg_duration_ms)} ms` : "no invocations"}</dd>
      </dl>
    </>
  );
}

function WorkerPanel({ worker: w }: { worker: WorkerOps }) {
  const busy = w.queue.visible + w.queue.in_flight;
  return (
    <div className="grid g-3" style={{ gap: 16 }}>
      <div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 12 }}>
          <StatusBadge status={w.state === "Active" ? "OK" : w.state} />
          <span className="badge">{w.runtime}</span>
          <span className="badge">{w.in_vpc ? "in VPC" : "no VPC · internet egress for FastF1"}</span>
        </div>
        <dl className="kv">
          <dt>Function</dt><dd className="mono">{w.function_name}</dd>
          <dt>Memory / timeout</dt><dd className="mono">{w.memory_mb} MB / {w.timeout_s} s</dd>
          <dt>Max concurrency</dt><dd className="mono">{w.max_concurrency ?? "—"}</dd>
          <dt>Package</dt><dd className="mono">{bytes(w.code_size_bytes)}</dd>
        </dl>
      </div>
      <div>
        <div className="eyebrow" style={{ marginBottom: 6 }}>Job queue</div>
        <dl className="kv">
          <dt>Waiting</dt><dd className="mono">{w.queue.visible}</dd>
          <dt>In progress</dt><dd className="mono">{w.queue.in_flight}</dd>
          <dt>Dead-lettered</dt><dd className="mono" style={{ color: w.dlq.visible ? "var(--bad-text)" : undefined }}>{w.dlq.visible}</dd>
          <dt>State</dt><dd>{busy ? <span className="badge info">{busy} message(s) in flight</span> : <span className="badge">idle (no compute running)</span>}</dd>
        </dl>
      </div>
      <div>
        <div className="eyebrow" style={{ marginBottom: 6 }}>Last {w.metrics.window_hours} h</div>
        <dl className="kv">
          <dt>Invocations</dt><dd className="mono">{num(w.metrics.invocations)}</dd>
          <dt>Errors / throttles</dt><dd className="mono" style={{ color: w.metrics.errors ? "var(--bad-text)" : undefined }}>{w.metrics.errors} / {w.metrics.throttles}</dd>
          <dt>Avg duration</dt><dd className="mono">{w.metrics.avg_duration_ms !== null ? `${num(w.metrics.avg_duration_ms / 1000, 1)} s` : "no invocations"}</dd>
        </dl>
      </div>
    </div>
  );
}

function FailurePanel({ ops }: { ops: Operations }) {
  const { dlq, lambda: l, alerts } = ops;
  return (
    <>
      <div style={{ display: "flex", alignItems: "baseline", gap: 10, marginBottom: 12 }}>
        <span className="stat-value mono" style={{ color: dlq.visible ? "var(--bad-text)" : "var(--ok-text)" }}>{dlq.visible}</span>
        <span className="muted">messages in the dead-letter queue</span>
      </div>
      <dl className="kv">
        <dt>Queue</dt><dd className="mono">{dlq.queue_name}</dd>
        <dt>In flight</dt><dd className="mono">{dlq.in_flight}</dd>
        <dt>Retention</dt><dd>{dlq.retention_days} days</dd>
        <dt>Async retries</dt><dd className="mono">{l.max_retry_attempts} · max age {Math.round(l.max_event_age_s / 60)} min</dd>
        <dt>On failure →</dt><dd className="mono">{l.on_failure_destination ?? "none"}</dd>
        <dt>Alert topic</dt><dd className="mono">{alerts.topic}</dd>
        <dt>Subscriptions</dt>
        <dd>{alerts.subscriptions} {alerts.pending_confirmation ? <span className="badge warn">{alerts.pending_confirmation} pending</span> : <span className="badge ok">confirmed</span>}</dd>
      </dl>
      <p className="faint" style={{ fontSize: 12, marginBottom: 0 }}>Replay with <span className="mono">python scripts/replay_dlq.py --replay</span></p>
    </>
  );
}

function AlarmPanel({ ops }: { ops: Operations }) {
  if (!ops.alarms.length) return <Empty>No alarms found with the project prefix.</Empty>;
  return (
    <ul className="list">
      {ops.alarms.map((a) => (
        <li key={a.name} style={{ flexDirection: "column", alignItems: "stretch", gap: 4 }}>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <StatusBadge status={a.state} />
            <span className="mono" style={{ fontSize: 12.5, flex: 1, overflow: "hidden", textOverflow: "ellipsis" }}>{a.name.replace("f1cap-race-etl-", "etl · ").replace("f1cap-", "")}</span>
            <span className="faint" title={utc(a.state_updated)}>{relative(a.state_updated)}</span>
          </div>
          <div className="faint" style={{ fontSize: 12 }}>{a.description}</div>
          {a.recent_transitions.filter((t) => t.summary.includes("to ALARM")).slice(0, 1).map((t) => (
            <div key={t.at} className="faint mono" style={{ fontSize: 11 }}>last fired {utc(t.at)}</div>
          ))}
        </li>
      ))}
    </ul>
  );
}

function RunsTable({ runs }: { runs: RunStatus[] }) {
  const [open, setOpen] = useState<string | null>(null);
  if (!runs.length) return <Empty>No runs with this status.</Empty>;
  return (
    <div className="table-wrap" style={{ "--table-max": "520px" } as React.CSSProperties}>
      <table className="data">
        <thead><tr><th>Dataset</th><th>Status</th><th className="r">Attempts</th><th className="r">Rows in</th>
          <th className="r">Duration</th><th className="r">Objects written</th><th>Finished</th><th>Notes</th></tr></thead>
        <tbody>
          {runs.map((r) => (
            <Fragment key={r.dataset_id}>
              <tr className="clickable" onClick={() => setOpen(open === r.dataset_id ? null : r.dataset_id)} aria-expanded={open === r.dataset_id}>
                <td className="mono">{r.dataset_id}</td>
                <td><StatusBadge status={r.status} /></td>
                <td className="r mono">{r.attempts ?? "—"}</td>
                <td className="r mono">{num(r.rows_in)}</td>
                <td className="r mono">{r.duration_ms !== null ? `${num(r.duration_ms)} ms` : "—"}</td>
                <td className="r mono">{r.objects_written ?? "—"}</td>
                <td title={utc(r.finished_at)}>{relative(r.finished_at)}</td>
                <td className="faint">{r.errors.length ? `${r.errors.length} error(s)` : r.quality_warnings.length ? `${r.quality_warnings.length} warning(s)` : ""}</td>
              </tr>
              {open === r.dataset_id && (
                <tr><td colSpan={8} style={{ whiteSpace: "normal", background: "var(--bg-raised)" }}>
                  <div className="grid g-2" style={{ gap: 12 }}>
                    <div>
                      <div className="eyebrow">Errors / warnings</div>
                      {[...r.errors, ...r.quality_warnings].length ? (
                        <ul style={{ margin: "6px 0", paddingLeft: 18 }}>
                          {r.errors.map((e) => <li key={e} style={{ color: "var(--bad-text)" }}>{e}</li>)}
                          {r.quality_warnings.map((w) => <li key={w} className="muted">{w}</li>)}
                        </ul>
                      ) : <div className="faint">None</div>}
                      <div className="faint mono" style={{ fontSize: 11 }}>fingerprint {r.input_fingerprint}… · started {utc(r.started_at)}</div>
                    </div>
                    <div>
                      <div className="eyebrow">Run statistics</div>
                      <dl className="kv" style={{ marginTop: 6 }}>
                        {Object.entries(r.stats).sort().map(([k, v]) => (
                          <Fragment key={k}><dt>{k.replace(/_/g, " ")}</dt><dd className="mono">{num(v)}</dd></Fragment>
                        ))}
                      </dl>
                    </div>
                  </div>
                </td></tr>
              )}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  );
}
