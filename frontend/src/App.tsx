import { NavLink, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { useApi } from "./api/client";
import type { Health } from "./api/types";
import { isHosted } from "./api/hosted";
import { IconDatasets, IconMoon, IconOverview, IconPipeline, IconRace, IconSeasons, IconSun, IconTelemetry } from "./components/icons";
import { SeasonProvider, useSeason } from "./lib/season";
import { useTheme } from "./lib/theme";
import { DatasetExplorer } from "./pages/DatasetExplorer";
import { Overview } from "./pages/Overview";
import { PipelineOps } from "./pages/PipelineOps";
import { RaceIntelligence } from "./pages/RaceIntelligence";
import { Seasons } from "./pages/Seasons";
import { TelemetryLab } from "./pages/TelemetryLab";

const PAGES = [
  { path: "/overview", label: "Overview", sub: "Season at a glance", icon: IconOverview, element: <Overview /> },
  { path: "/telemetry", label: "Telemetry Lab", sub: "Lap-by-lap car data, distance-aligned", icon: IconTelemetry, element: <TelemetryLab /> },
  { path: "/races", label: "Race Intelligence", sub: "Results, pace, tyres, pit stops, weather", icon: IconRace, element: <RaceIntelligence /> },
  { path: "/pipeline", label: "Pipeline Operations", sub: "Live status of the AWS data pipeline", icon: IconPipeline, element: <PipelineOps /> },
  { path: "/datasets", label: "Dataset Explorer", sub: "Schemas, freshness and previews of the lake", icon: IconDatasets, element: <DatasetExplorer /> },
  { path: "/seasons", label: "Seasons", sub: "Process additional seasons on AWS and compare them", icon: IconSeasons, element: <Seasons /> },
];
const SEASON_SCOPED = new Set(["/overview", "/telemetry", "/races", "/datasets"]);

function BackendPill({ health, error }: { health: Health | null; error: boolean }) {
  if (error) return <span className="badge bad"><span className="dot" />API offline</span>;
  if (!health) return <span className="badge"><span className="dot" />Connecting…</span>;
  if (health.mode === "demo") return <span className="badge warn"><span className="dot" />Local demo mode</span>;
  if (health.mode === "hosted") return <span className="badge ok"><span className="dot" />AWS {health.aws.region} · hosted</span>;
  if (!health.aws.authenticated) return <span className="badge bad"><span className="dot" />AWS unavailable</span>;
  return <span className="badge ok"><span className="dot" />AWS {health.aws.region} · connected</span>;
}

export function App() {
  return (
    <SeasonProvider>
      <Shell />
    </SeasonProvider>
  );
}

function SeasonSelect() {
  const { season, setSeason, available } = useSeason();
  const options = available.includes(season) ? available : [season, ...available];
  return (
    <label className="season-select">
      <span className="eyebrow">Season</span>
      <select className="select mono" aria-label="Season" value={season} onChange={(e) => setSeason(Number(e.target.value))}>
        {options.map((s) => <option key={s} value={s}>{s}{available.includes(s) ? "" : " (no data)"}</option>)}
      </select>
    </label>
  );
}

function Shell() {
  const [theme, toggleTheme] = useTheme();
  const { season, available, seasons } = useSeason();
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
          <span className="faint">API v{health.data?.version ?? "—"}{!isHosted() && <> · <a href="/api/docs" target="_blank" rel="noreferrer">docs</a></>}</span>
        </div>
      </aside>
      <div className="main">
        <header className="topbar">
          <div>
            <h1>{page.label}</h1>
            <div className="sub">{page.sub}{SEASON_SCOPED.has(page.path) ? ` · ${season}` : ""}</div>
          </div>
          <div className="spacer" />
          {SEASON_SCOPED.has(page.path) && <SeasonSelect />}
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
          {SEASON_SCOPED.has(page.path) && seasons.data && !available.includes(season) && (
            <div className="banner warn" role="note">
              <strong>No published data for {season}.</strong> Process it from the <NavLink to="/seasons">Seasons</NavLink> page,
              or pick an available season ({available.join(", ")}).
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
