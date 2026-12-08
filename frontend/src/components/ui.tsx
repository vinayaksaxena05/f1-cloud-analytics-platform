import type { ReactNode } from "react";
import type { ApiError } from "../api/client";
import type { Meta } from "../api/types";
import { relative } from "../lib/format";

export function Card(props: {
  title?: ReactNode; sub?: ReactNode; right?: ReactNode; children: ReactNode; className?: string;
  style?: React.CSSProperties;
}) {
  return (
    <section className={`card ${props.className ?? ""}`} style={props.style}>
      {(props.title || props.right) && (
        <header className="card-head">
          <div>
            {props.title && <h2 className="card-title">{props.title}</h2>}
            {props.sub && <p className="card-sub">{props.sub}</p>}
          </div>
          {props.right && <div className="right">{props.right}</div>}
        </header>
      )}
      {props.children}
    </section>
  );
}

export function Stat(props: { label: string; value: ReactNode; foot?: ReactNode; mono?: boolean; accent?: boolean }) {
  return (
    <div className="card stat">
      {props.accent && <span className="stat-accent" aria-hidden />}
      <span className="stat-label">{props.label}</span>
      <span className={`stat-value ${props.mono ? "mono" : ""}`}>{props.value}</span>
      {props.foot && <span className="stat-foot">{props.foot}</span>}
    </div>
  );
}

const SOURCE_LABEL: Record<Meta["source"], string> = {
  "aws-s3": "AWS S3",
  "aws-dynamodb": "AWS DynamoDB",
  "aws-ops": "AWS live",
  "local-telemetry": "Local telemetry",
  "local-demo": "Demo data",
  "aws-telemetry": "AWS S3 telemetry",
};

/** Where a block's data came from, and whether it is verified production data. */
export function Provenance({ meta }: { meta: Meta | null | undefined }) {
  if (!meta) return null;
  if (!meta.verified) {
    return <span className="badge warn" title={meta.warning ?? ""}><span className="dot" />DEMO · not production</span>;
  }
  if (meta.stale) {
    return <span className="badge warn" title={meta.warning ?? ""}><span className="dot" />{SOURCE_LABEL[meta.source]} · stale</span>;
  }
  const when = meta.published_at ? ` · published ${relative(meta.published_at)}`
    : meta.synced_at ? ` · synced ${relative(meta.synced_at)}` : "";
  return (
    <span className="badge ok" title={`source: ${meta.source}; generated ${meta.generated_at}`}>
      <span className="dot" />{SOURCE_LABEL[meta.source]}{when}
    </span>
  );
}

export function Loading({ height = 160, label = "Loading" }: { height?: number; label?: string }) {
  return (
    <div role="status" aria-live="polite" aria-label={label} style={{ height }} className="skeleton" />
  );
}

const HINTS: Record<string, string> = {
  api_unreachable: "Start the app with scripts/run-apex.ps1.",
  aws_credentials_unavailable: "Configure AWS credentials (aws configure / aws sso login), or run in demo mode.",
  aws_credentials_invalid: "Your AWS session has expired. Re-authenticate and reload.",
  aws_access_denied: "The configured AWS identity lacks read permission for this resource.",
  aws_unreachable: "Check your network connection to AWS.",
  aws_throttled: "AWS throttled the request. Retry in a moment.",
  telemetry_unavailable: "Telemetry is a local-only dataset (5.7 GB). Point F1CAP_TELEMETRY_SOURCE at it.",
  aws_not_used_in_demo: "Live AWS operations are only available in cloud mode.",
  race_not_processed: "This race has no curated data yet.",
  not_published: "Process the season from the Seasons page, or pick another season.",
  operator_token_required: "Enter the operator token from .apex/operator-token.txt.",
  operator_token_invalid: "The operator token is wrong; it is in .apex/operator-token.txt on the deploying machine.",
  job_active: "Only one season job runs at a time. Monitor it on the Seasons page.",
  daily_quota_exceeded: "The daily job limit protects the account from runaway compute. Try again tomorrow (UTC).",
  season_protected: "2025 is the verified baseline and is never reprocessed from the UI.",
  season_available: "Tick 'reprocess' to run an already-available season again.",
  jobs_disabled: "No operator token is configured on the deployment (scripts/deploy_hosting.py).",
};

export function ErrorState({ error, onRetry }: { error: ApiError; onRetry?: () => void }) {
  return (
    <div className="state error" role="alert">
      <div className="title">{error.message}</div>
      {HINTS[error.code] && <div className="muted">{HINTS[error.code]}</div>}
      <div className="code">{error.code}{error.status ? ` · HTTP ${error.status}` : ""}</div>
      {onRetry && <button className="btn" onClick={onRetry}>Retry</button>}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="state">{children}</div>;
}

/** Render loading / error / content for an API state in one line at the call site. */
export function Async<T>(props: {
  state: { data: T | null; error: ApiError | null; loading: boolean; reload: () => void };
  height?: number;
  children: (data: T) => ReactNode;
}) {
  const { data, error, loading, reload } = props.state;
  if (error) return <ErrorState error={error} onRetry={reload} />;
  if (data === null) return loading ? <Loading height={props.height} /> : null;
  return <>{props.children(data)}</>;
}

const OK = new Set(["SUCCEEDED", "OK", "AVAILABLE"]);
const BAD = new Set(["FAILED", "REJECTED", "ALARM"]);
const INFO = new Set(["IN_PROGRESS", "RUNNING", "QUEUED"]);
const NEUTRAL = new Set(["NOT PROCESSED", "NOT_PROCESSED", "SKIPPED", "PENDING"]);

export function StatusBadge({ status }: { status: string }) {
  const tone = OK.has(status) ? "ok" : BAD.has(status) ? "bad" : INFO.has(status) ? "info" : NEUTRAL.has(status) ? "" : "warn";
  return <span className={`badge ${tone}`}><span className="dot" />{status.replace(/_/g, " ")}</span>;
}

export function Field(props: { label: string; children: ReactNode; htmlFor?: string }) {
  return (
    <div className="field">
      <label htmlFor={props.htmlFor}>{props.label}</label>
      {props.children}
    </div>
  );
}

export function Segmented<T extends string>(props: { value: T; options: { value: T; label: string }[]; onChange: (v: T) => void; label: string }) {
  return (
    <div className="segmented" role="group" aria-label={props.label}>
      {props.options.map((o) => (
        <button key={o.value} type="button" aria-pressed={o.value === props.value} onClick={() => props.onChange(o.value)}>
          {o.label}
        </button>
      ))}
    </div>
  );
}
