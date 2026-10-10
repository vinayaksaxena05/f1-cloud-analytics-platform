import { NavLink, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { useApi } from "./api/client";
import type { Health } from "./api/types";
import { IconDatasets, IconMoon, IconOverview, IconPipeline, IconRace, IconSun, IconTelemetry } from "./components/icons";
import { useTheme } from "./lib/theme";
import { DatasetExplorer } from "./pages/DatasetExplorer";
import { Overview } from "./pages/Overview";
import { PipelineOps } from "./pages/PipelineOps";
import { RaceIntelligence } from "./pages/RaceIntelligence";
import { TelemetryLab } from "./pages/TelemetryLab";

const PAGES = [
  { path: "/overview", label: "Overview", sub: "2025 season at a glance", icon: IconOverview, element: <Overview /> },
  { path: "/telemetry", label: "Telemetry Lab", sub: "Lap-by-lap car data, distance-aligned", icon: IconTelemetry, element: <TelemetryLab /> },
  { path: "/races", label: "Race Intelligence", sub: "Results, pace, tyres, pit stops, weather", icon: IconRace, element: <RaceIntelligence /> },
  { path: "/pipeline", label: "Pipeline Operations", sub: "Live status of the AWS data pipeline", icon: IconPipeline, element: <PipelineOps /> },
  { path: "/datasets", label: "Dataset Explorer", sub: "Schemas, freshness and previews of the lake", icon: IconDatasets, element: <DatasetExplorer /> },
];

function BackendPill({ health, error }: { health: Health | null; error: boolean }) {
  if (error) return <span className="badge bad"><span className="dot" />API offline</span>;
  if (!health) return <span className="badge"><span className="dot" />Connecting…</span>;
  if (health.mode === "demo") return <span className="badge warn"><span className="dot" />Local demo mode</span>;
  if (!health.aws.authenticated) return <span className="badge bad"><span className="dot" />AWS unavailable</span>;
  return <span className="badge ok"><span className="dot" />AWS {health.aws.region} · connected</span>;
}

export function App() {
  const [theme, toggleTheme] = useTheme();
  const health = useApi<Health>("/health");
  const location = useLocation();
  const page = PAGES.find((p) => location.pathname.startsWith(p.path)) ?? PAGES[0];

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark" aria-hidden>
            <svg viewBox="0 0 24 24" width="18" height="18"><path d="M5 18 L12 5 L19 18" stroke="#fff" strokeWidth="2.6" fill="none" strokeLinejoin="round" /></svg>
          </div>
          <div>
            <div className="brand-name">APEX</div>
            <div className="brand-sub">F1 Cloud Analytics</div>
          </div>
        </div>
        <nav className="nav" aria-label="Primary">
          {PAGES.map(({ path, label, icon: Icon }) => (
            <NavLink key={path} to={path}><Icon />{label}</NavLink>
          ))}
        </nav>
        <div className="sidebar-foot">
          <span className="eyebrow">Backend</span>
          <BackendPill health={health.data} error={!!health.error} />
          {health.data?.aws.account && <span className="faint mono">acct {health.data.aws.account}</span>}
          <span className="faint">API v{health.data?.version ?? "—"} · <a href="/api/docs" target="_blank" rel="noreferrer">docs</a></span>
        </div>
      </aside>
      <div className="main">
        <header className="topbar">
          <div>
            <h1>{page.label}</h1>
            <div className="sub">{page.sub}</div>
          </div>
          <div className="spacer" />
          <BackendPill health={health.data} error={!!health.error} />
          <button className="btn icon" onClick={toggleTheme} aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} theme`}
            title="Toggle theme">
            {theme === "dark" ? <IconSun /> : <IconMoon />}
          </button>
        </header>
        <main className="content">
          {health.data?.mode === "demo" && (
            <div className="banner warn" role="note">
              <strong>Local demo mode.</strong> Data comes from 3 sample races processed on this machine — it is not the
              deployed AWS platform. Start without <span className="mono">-Mode demo</span> for verified production data.
            </div>
          )}
          {health.data?.mode === "cloud" && health.data.aws.error && (
            <div className="banner bad" role="alert">
              <strong>AWS backend unavailable:</strong> {health.data.aws.error.message}
              <span className="mono faint">({health.data.aws.error.code})</span>
            </div>
          )}
          {health.error && (
            <div className="banner bad" role="alert"><strong>APEX API unreachable.</strong> {health.error.message}</div>
          )}
          <Routes>
            <Route path="/" element={<Navigate to="/overview" replace />} />
            {PAGES.map((p) => <Route key={p.path} path={p.path} element={p.element} />)}
            <Route path="*" element={<Navigate to="/overview" replace />} />
          </Routes>
        </main>
      </div>
    </div>
  );
}
