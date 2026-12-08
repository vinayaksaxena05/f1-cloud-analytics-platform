import { useEffect, useState } from "react";
import { useApi } from "../api/client";
import type { DatasetInfo, DatasetPreview, Envelope, Race } from "../api/types";
import { Async, Card, Empty, Field, Provenance } from "../components/ui";
import { isHosted } from "../api/hosted";
import { bytes, num, relative, utc } from "../lib/format";
import { useSeason, withSeason } from "../lib/season";

const PAGE = 25;

export function DatasetExplorer() {
  const [search, setSearch] = useState("");
  const [debounced, setDebounced] = useState("");
  useEffect(() => { const t = setTimeout(() => setDebounced(search.trim()), 250); return () => clearTimeout(t); }, [search]);
  const { season, setSeason, available } = useSeason();
  const catalog = useApi<Envelope<DatasetInfo[]>>(withSeason(`/datasets${debounced ? `?search=${encodeURIComponent(debounced)}` : ""}`, season));
  const races = useApi<Envelope<Race[]>>(withSeason("/races", season));
  const [selected, setSelected] = useState<string>("race_results");

  const datasets = catalog.data?.data ?? [];
  const current = datasets.find((d) => d.name === selected) ?? datasets[0];

  return (
    <>
      <Card title="Catalog" sub={isHosted() ? "Datasets in the S3 lake (curated + processed zones), published per season"
        : "Datasets in the S3 lake (curated + processed zones), mirrored locally for querying"}
        right={<>
          <Field label="Search" htmlFor="ds-search">
            <input id="ds-search" className="input" placeholder="name or description…" value={search}
              onChange={(e) => setSearch(e.target.value)} style={{ width: 220 }} />
          </Field>
          <Provenance meta={catalog.data?.meta} />
        </>}>
        <Async state={catalog} height={200}>
          {(env) => env.data.length === 0 ? <Empty>No dataset matches “{debounced}”.</Empty> : (
            <div className="grid g-4">
              {env.data.map((d) => (
                <button key={d.name} className="card" onClick={() => setSelected(d.name)} aria-pressed={current?.name === d.name}
                  style={{ textAlign: "left", cursor: "pointer", boxShadow: "none",
                    borderColor: current?.name === d.name ? "var(--accent)" : undefined,
                    background: current?.name === d.name ? "var(--accent-soft)" : "var(--bg-raised)" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                    <span className="mono" style={{ fontWeight: 600 }}>{d.name}</span>
                    <span className="badge">{d.zone}</span>
                  </div>
                  <div className="faint" style={{ fontSize: 12, margin: "6px 0 10px", minHeight: 34 }}>{d.description}</div>
                  <div style={{ display: "flex", gap: 14, fontSize: 12 }} className="muted">
                    <span><span className="mono" style={{ color: "var(--text)" }}>{num(d.rows)}</span> rows</span>
                    <span><span className="mono" style={{ color: "var(--text)" }}>{d.objects}</span> objects</span>
                    <span className="mono">{bytes(d.bytes)}</span>
                  </div>
                </button>
              ))}
            </div>
          )}
        </Async>
      </Card>
      {current && <DatasetDetail key={`${season}-${current.name}`} dataset={current} races={races.data?.data ?? []}
        season={season} seasons={available} setSeason={setSeason} />}
    </>
  );
}

function DatasetDetail({ dataset, races, season, seasons, setSeason }: {
  dataset: DatasetInfo; races: Race[]; season: number; seasons: number[]; setSeason: (s: number) => void;
}) {
  // Hosted previews are published per race (bounded files), so a race is always selected there.
  const [raceId, setRaceId] = useState(isHosted() ? dataset.partitions[0] ?? "" : "");
  const [driver, setDriver] = useState("");
  const [offset, setOffset] = useState(0);
  useEffect(() => { setOffset(0); }, [dataset.name, raceId, driver]);
  const hasDriver = dataset.columns.some((c) => c.name === "driver");
  const params = new URLSearchParams({ limit: String(PAGE), offset: String(offset) });
  if (raceId) params.set("race_id", raceId);
  if (driver && hasDriver) params.set("driver", driver);
  params.set("season", String(season));
  const preview = useApi<Envelope<DatasetPreview>>(raceId || !isHosted() ? `/datasets/${dataset.name}/preview?${params}` : null);
  const total = preview.data?.meta.total ?? 0;
  const partitions = new Set(dataset.partitions);

  return (
    <div className="grid" style={{ gridTemplateColumns: "320px minmax(0, 1fr)", alignItems: "start" }}>
      <Card title="Schema" sub={`${dataset.columns.length} columns · grain marked ●`}>
        <dl className="kv" style={{ marginBottom: 12 }}>
          <dt>Zone</dt><dd>{dataset.zone}</dd>
          <dt>Produced by</dt><dd>{dataset.produced_by}</dd>
          <dt>Partitions</dt><dd className="mono">{dataset.partitions.length} races</dd>
          <dt>Last modified</dt><dd title={utc(dataset.last_modified)}>{relative(dataset.last_modified)}</dd>
          <dt>Size</dt><dd className="mono">{bytes(dataset.bytes)}</dd>
        </dl>
        <div className="eyebrow">Validation</div>
        <p className="muted" style={{ fontSize: 12.5, marginTop: 4 }}>{dataset.validation}</p>
        <div className="table-wrap" style={{ "--table-max": "460px" } as React.CSSProperties}>
          <table className="data">
            <thead><tr><th>Column</th><th>Type</th></tr></thead>
            <tbody>
              {dataset.columns.map((c) => (
                <tr key={c.name}>
                  <td className="mono">{dataset.grain.includes(c.name) && <span style={{ color: "var(--accent)" }} title="part of the grain (unique key)">● </span>}{c.name}</td>
                  <td className="mono faint">{c.type}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
      <Card title={<span className="mono">{dataset.name}</span>} sub={isHosted() ? "Preview (paginated, one race per file)" : "Preview (paginated, read from the local mirror)"}
        right={<Provenance meta={preview.data?.meta} />}>
        <div className="controls" style={{ marginBottom: 12 }}>
          <Field label="Season" htmlFor="ds-season">
            <select id="ds-season" className="select" value={season} onChange={(e) => setSeason(Number(e.target.value))}>
              {seasons.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
          </Field>
          <Field label="Race" htmlFor="ds-race">
            <select id="ds-race" className="select" value={raceId} onChange={(e) => setRaceId(e.target.value)}>
              {!isHosted() && <option value="">All races</option>}
              {races.filter((r) => partitions.has(r.race_id)).map((r) => <option key={r.race_id} value={r.race_id}>R{r.round} · {r.name}</option>)}
            </select>
          </Field>
          {hasDriver && (
            <Field label="Driver" htmlFor="ds-driver">
              <input id="ds-driver" className="input mono" placeholder="e.g. VER" maxLength={3} value={driver}
                onChange={(e) => setDriver(e.target.value.toUpperCase().replace(/[^A-Z]/g, ""))} style={{ width: 90 }} />
            </Field>
          )}
          <div style={{ marginLeft: "auto", display: "flex", gap: 8, alignItems: "center" }}>
            <span className="faint mono">{total ? `${offset + 1}–${Math.min(offset + PAGE, total)} of ${num(total)}` : "0 rows"}</span>
            <button className="btn" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Prev</button>
            <button className="btn" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>Next</button>
          </div>
        </div>
        {driver.length > 0 && driver.length < 3 ? <Empty>Enter a 3-letter driver code.</Empty> : (
          <Async state={preview} height={420}>
            {(env) => env.data.rows.length === 0 ? <Empty>No rows for this filter.</Empty> : (
              <div className="table-wrap" style={{ "--table-max": "560px" } as React.CSSProperties}>
                <table className="data">
                  <thead><tr>{env.data.columns.map((c) => <th key={c.name}>{c.name}</th>)}</tr></thead>
                  <tbody>
                    {env.data.rows.map((row, i) => (
                      <tr key={i}>
                        {env.data.columns.map((c) => {
                          const v = row[c.name];
                          return <td key={c.name} className={typeof v === "number" ? "r mono" : "mono"}>
                            {v === null || v === undefined ? <span className="faint">null</span> : String(v)}</td>;
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Async>
        )}
      </Card>
    </div>
  );
}
