// Any tables & SQL race: three original multi-domain conservation benchmarks
// (or any 2–4 uploaded CSVs), an editable SQL editor with deterministic
// oracle checks, and a consent-gated 4-lane parallel Fireworks repair race.
// The existing Payment trace workspace is untouched and stays the default.

import { useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  Database,
  FileSpreadsheet,
  HeartPulse,
  History,
  Layers,
  Loader2,
  Megaphone,
  Play,
  ShieldCheck,
  Sparkles,
  Table2,
  TriangleAlert,
  Upload,
  X,
} from "lucide-react";
import {
  ApiFailure,
  checkGeneralSql,
  createGeneralPresetRun,
  createGeneralRun,
  fetchGeneralPresets,
  downloadGeneralExport,
  raceGeneralRepair,
} from "./api";
import recordedFile from "./recordedRace.json";
import RacePanel from "./RacePanel";
import { fmtInt } from "./format";
import type {
  GeneralCheckResult,
  GeneralContract,
  GeneralDomain,
  GeneralPreset,
  GeneralRunSummary,
  RaceResult,
  RecordedRaceFile,
} from "./types";

const RECORDED = recordedFile as unknown as RecordedRaceFile;

const DOMAIN_ICON: Record<string, typeof Database> = {
  saas_arr: Layers,
  ad_roas: Megaphone,
  health_claims: HeartPulse,
};

const DOMAIN_TITLE: Record<string, string> = {
  saas_arr: "SaaS B2B ARR",
  ad_roas: "Marketing ROAS",
  health_claims: "Healthcare Claims",
};

const DESCRIPTION: Record<string, string> = {
  saas_arr: "Check paid invoices and credits per account. Catch missing accounts and repeated amounts.",
  ad_roas: "Reconcile spend and revenue per campaign when creatives multiply conversion rows.",
  health_claims: "Keep approved claims per patient accurate across encounters and procedures.",
};
const METRIC_LABEL: Record<string, string> = {
  paid_invoice_cents: "Paid invoices", credit_cents: "Credits", spend_cents: "Ad spend",
  revenue_cents: "Revenue", approved_claim_cents: "Approved claims",
};
const laneNames = ["Pre-aggregation", "Filters & NULLs", "Minimal rewrite", "Subqueries"];

function RaceBenchmark() {
  const stats = RECORDED.benchmark;
  if (!stats?.median_ms || !stats.cases) return null;
  return (
    <section className="race-evidence" aria-label="Recorded benchmark results">
      <div>
        <p className="eyebrow"><History size={14} /> Recorded benchmark · {RECORDED.generated_at?.slice(0, 10)}</p>
        <h2>{stats.verified}/{stats.cases} <span>queries repaired</span></h2>
        <p>Four candidates per query. RowFlow checks each one against the source and selects the fastest passing response.</p>
        <div className="bench-time">
          <strong>{(stats.median_ms / 1000).toFixed(2)} s</strong> median race
          <strong>{stats.calls}</strong> model calls
        </div>
      </div>
      <div className="lane-chart">
        <h3>First-round checks passed by lane</h3>
        {stats.lane_passes.map((count, i) => (
          <div key={i}>
            <span>{i + 1} · {laneNames[i]}</span>
            <i aria-hidden="true"><em style={{ width: `${100 * count / stats.cases}%` }} /></i>
            <b>{count}/{stats.cases}</b>
          </div>
        ))}
        <small>Three synthetic datasets · Replay a sample without using credits.</small>
      </div>
    </section>
  );
}

const RACE_STATUS: Record<string, string> = {
  failed: "did not produce a verified repair",
  unavailable: "advisor unavailable",
  rate_limited: "rate limited",
  timeout: "timed out",
  error: "provider error",
  invalid: "unusable replies",
};

function fmtUnits(v: number | string | null | undefined): string {
  if (v === null || v === undefined) return "NULL";
  const raw = String(v);
  if (!/^-?\d+$/.test(raw)) return raw;
  const digits = raw.replace(/^-/, "").padStart(3, "0");
  const whole = BigInt(digits.slice(0, -2)).toLocaleString("en-US");
  return `${raw.startsWith("-") ? "-" : ""}${whole}.${digits.slice(-2)}`;
}

function fmtDrift(v: number | string | null | undefined): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  if (!Number.isFinite(n)) return String(v);
  return (n > 0 ? "+" : "") + fmtUnits(v);
}

export function starterSql(contract: GeneralContract): string {
  const quote = (id: string) => `"${id.replaceAll('"', '""')}"`;
  const columns = [contract.grain_key, ...contract.passthrough_cols].map(c => `g.${quote(c)}`);
  const joins = contract.metrics.map((m, i) => {
    const filter = m.filter_col
      ? `\n  WHERE ${quote(m.filter_col)} = '${(m.filter_value ?? "").replaceAll("'", "''")}'`
      : "";
    columns.push(`m${i}.total AS ${quote(m.output_col)}`);
    return `LEFT JOIN (
  SELECT ${quote(m.key_col)} AS k,
         SUM(CAST(${quote(m.amount_col)} AS DECIMAL(24, 2)) * ${m.scale}) AS total
  FROM ${quote(m.table)}${filter}
  GROUP BY ${quote(m.key_col)}
) m${i} ON m${i}.k = g.${quote(contract.grain_key)}`;
  });
  return `SELECT ${columns.join(", ")}\nFROM ${quote(contract.grain_table)} g\n${joins.join("\n")}`;
}

export function headerColumns(text: string): string[] {
  const line = text.replace(/^\uFEFF/, "");
  const columns: string[] = [];
  let value = "";
  let quoted = false;
  for (let i = 0; i < line.length; i++) {
    const char = line[i];
    if (char === '"') {
      if (quoted && line[i + 1] === '"') {
        value += '"';
        i++;
      } else quoted = !quoted;
    } else if (!quoted && (char === "\r" || char === "\n")) {
      break;
    } else if (!quoted && char === ",") {
      columns.push(value.trim());
      value = "";
    } else value += char;
  }
  columns.push(value.trim());
  return quoted || columns.some(c => !c) ? [] : columns;
}

function describeError(e: unknown): string {
  if (e instanceof ApiFailure) {
    const extra = e.body.expected?.length ? ` Expected: ${e.body.expected.join(", ")}.` : "";
    return e.body.message + extra;
  }
  return "The local API did not respond.";
}

type UploadTable = { file: File; name: string; columns: string[] };

type MetricForm = {
  table: string;
  keyCol: string;
  amountCol: string;
  outputCol: string;
  filterCol: string;
  filterValue: string;
};

function pickAmount(table: UploadTable | undefined): string {
  if (!table) return "";
  return (
    table.columns.find((c) => /amount|usd|cents|value|total/i.test(c)) ??
    table.columns[1] ??
    table.columns[0] ??
    ""
  );
}

function defaultMetric(table: UploadTable, grainKey: string, index = 0): MetricForm {
  return {
    table: table.name,
    keyCol: table.columns.includes(grainKey) ? grainKey : (table.columns[0] ?? ""),
    amountCol: pickAmount(table),
    outputCol: index === 0 ? "metric_cents" : "metric_2_cents",
    filterCol: "",
    filterValue: "",
  };
}

export default function AnyTablesView() {
  const [domains, setDomains] = useState<GeneralDomain[]>([]);
  const [domainsError, setDomainsError] = useState(false);
  const [domainKey, setDomainKey] = useState<string | null>(null);
  const [run, setRun] = useState<GeneralRunSummary | null>(null);
  const [creating, setCreating] = useState<string | null>(null);
  const [sql, setSql] = useState("");
  const [activePreset, setActivePreset] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const [checkResult, setCheckResult] = useState<GeneralCheckResult | null>(null);
  const [consent, setConsent] = useState(false);
  const [racing, setRacing] = useState(false);
  const [raceResult, setRaceResult] = useState<RaceResult | null>(null);
  const [raceRecorded, setRaceRecorded] = useState(false);
  const [applied, setApplied] = useState(false);

  const [uploadOpen, setUploadOpen] = useState(false);
  const [originalSql, setOriginalSql] = useState("");
  const [before, setBefore] = useState<number | null>(null);
  const [exporting, setExporting] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const busy = checking || racing || exporting || creating !== null;
  const summaryRef = useRef<HTMLElement>(null);
  const launchRef = useRef<HTMLDivElement>(null);
  const resultRef = useRef<HTMLElement>(null);
  const raceRef = useRef<HTMLElement>(null);
  const alertRef = useRef<HTMLParagraphElement>(null);
  const uploadRef = useRef<HTMLElement>(null);

  useEffect(() => {
    if (run) summaryRef.current?.scrollIntoView?.({ block: "start" });
  }, [run]);
  useEffect(() => {
    if (uploadOpen) uploadRef.current?.scrollIntoView?.({ block: "start" });
  }, [uploadOpen]);
  useEffect(() => {
    if (!checkResult) return;
    const target = checkResult.passed ? resultRef : launchRef;
    target.current?.scrollIntoView?.({ block: "start" });
  }, [checkResult]);
  useEffect(() => {
    if (raceResult) raceRef.current?.scrollIntoView?.({ block: "start" });
  }, [raceResult]);
  useEffect(() => {
    if (error) alertRef.current?.scrollIntoView?.({ block: "center" });
  }, [error]);

  // Upload form state (client-side header sniffing only; the server
  // sanitizes names and validates everything).
  const [uploadTables, setUploadTables] = useState<UploadTable[]>([]);
  const [grainTable, setGrainTable] = useState("");
  const [grainKey, setGrainKey] = useState("");
  const [metrics, setMetrics] = useState<MetricForm[]>([]);
  const [passthrough, setPassthrough] = useState<string[]>([]);

  useEffect(() => {
    fetchGeneralPresets()
      .then(setDomains)
      .catch(() => setDomainsError(true));
  }, []);

  const presets: GeneralPreset[] = useMemo(
    () => run?.presets ?? domains.find((d) => d.key === domainKey)?.presets ?? [],
    [run, domains, domainKey],
  );
  const activePresetObj = presets.find((p) => p.key === activePreset);
  const recordedEntry =
    domainKey && activePreset && activePresetObj?.sql === sql
      ? RECORDED.presets[domainKey]?.[activePreset]
      : undefined;
  const showRecorded =
    !!recordedEntry &&
    !!raceResult &&
    !raceRecorded &&
    raceResult.status !== "verified" &&
    !applied;

  function resetResults() {
    setConsent(false);
    setBefore(null);
    setExpanded(false);
    setCheckResult(null);
    setRaceResult(null);
    setRaceRecorded(false);
    setApplied(false);
    setError(null);
  }

  async function openDomain(key: string) {
    setCreating(key);
    setError(null);
    try {
      const summary = await createGeneralPresetRun(key);
      setDomainKey(key);
      setRun(summary);
      const list = summary.presets ?? domains.find((d) => d.key === key)?.presets ?? [];
      setActivePreset(list[0]?.key ?? null);
      setSql(list[0]?.sql ?? starterSql(summary.contract));
      resetResults();
      setUploadOpen(false);
    } catch (e) {
      setError(describeError(e));
    } finally {
      setCreating(null);
    }
  }

  function choosePreset(p: GeneralPreset) {
    setActivePreset(p.key);
    setSql(p.sql);
    resetResults();
  }

  const fileSelection = useRef(0);
  async function sniffFiles(list: FileList | File[]) {
    const selection = ++fileSelection.current;
    setUploadTables([]);
    const files = Array.from(list);
    if (files.length < 2 || files.length > 4 || files.some(f => !/\.csv$/i.test(f.name))) {
      setError("Choose 2 to 4 CSV files.");
      setUploadTables([]);
      return;
    }
    setError(null);
    const tables: UploadTable[] = [];
    try {
      for (const file of files) {
        const header = await (file.slice ? file.slice(0, 65536) : file).text();
        if (selection !== fileSelection.current) return;
        const columns = headerColumns(header);
        const name = file.name.replace(/\.csv$/i, "");
        if (!columns.length || new Set(columns).size !== columns.length) {
          setError(`Check the header in ${file.name}. Each column needs a unique name.`);
          return;
        }
        if (tables.some(t => t.name === name)) {
          setError("Each file needs a unique name.");
          return;
        }
        tables.push({ file, name, columns });
      }
    } catch {
      if (selection === fileSelection.current) setError("Could not read the CSV headers. Choose the files again.");
      return;
    }
    setUploadTables(tables);
    const g = tables[0];
    const m = tables[1];
    setGrainTable(g.name);
    setGrainKey(g.columns[0] ?? "");
    setMetrics([defaultMetric(m, g.columns[0] ?? "", 0)]);
    setPassthrough([]);
  }

  function updateMetric(index: number, patch: Partial<MetricForm>) {
    setMetrics((prev) => prev.map((m, i) => (i === index ? { ...m, ...patch } : m)));
  }

  // Changing the grain table resets everything that depends on its columns:
  // the grain key, the passthrough selection, and any metric that pointed at
  // the old grain table or at columns the new metric table does not have.
  function chooseGrainTable(name: string) {
    const table = uploadTables.find((t) => t.name === name);
    const key = table?.columns[0] ?? "";
    setGrainTable(name);
    setGrainKey(key);
    setPassthrough([]);
    const fallback = uploadTables.find((t) => t.name !== name);
    setMetrics((prev) =>
      prev.map((m) => {
        const current = uploadTables.find((t) => t.name === m.table);
        const nextTable = m.table !== name && current ? current : fallback;
        if (!nextTable) return m;
        const nextKey = nextTable.columns.includes(key)
          ? key
          : nextTable.columns.includes(m.keyCol)
            ? m.keyCol
            : (nextTable.columns[0] ?? "");
        const filterCol = nextTable.columns.includes(m.filterCol) ? m.filterCol : "";
        return {
          ...m,
          table: nextTable.name,
          keyCol: nextKey,
          amountCol: nextTable.columns.includes(m.amountCol) ? m.amountCol : pickAmount(nextTable),
          filterCol,
          filterValue: filterCol ? m.filterValue : "",
        };
      }),
    );
  }

  function chooseMetricTable(index: number, name: string) {
    const table = uploadTables.find((t) => t.name === name);
    if (!table) return;
    updateMetric(index, {
      table: name,
      keyCol: table.columns.includes(grainKey) ? grainKey : (table.columns[0] ?? ""),
      amountCol: pickAmount(table),
      filterCol: "",
      filterValue: "",
    });
  }

  function addSecondMetric() {
    if (metrics.length >= 2) return;
    const used = new Set(metrics.map((m) => m.table));
    const table =
      uploadTables.find((t) => t.name !== grainTable && !used.has(t.name)) ??
      uploadTables.find((t) => t.name !== grainTable);
    if (!table) return;
    setMetrics((prev) => [...prev, defaultMetric(table, grainKey, 1)]);
  }

  async function createUploaded() {
    if (uploadTables.length < 2) return;
    setCreating("upload");
    setError(null);
    const contract: Partial<GeneralContract> = {
      grain_table: grainTable,
      grain_key: grainKey,
      metrics: metrics.map((m) => ({
        table: m.table,
        key_col: m.keyCol,
        amount_col: m.amountCol,
        output_col: m.outputCol,
        filter_col: m.filterCol || null,
        filter_value: m.filterCol ? m.filterValue : null,
        scale: 100,
      })),
      passthrough_cols: passthrough,
      detail_tables: uploadTables
        .map((t) => t.name)
        .filter((n) => n !== grainTable && !metrics.some((m) => m.table === n)),
    };
    try {
      const summary = await createGeneralRun(
        uploadTables.map((t) => t.file),
        contract,
      );
      setDomainKey(null);
      setRun(summary);
      setActivePreset(null);
      setSql(starterSql(summary.contract));
      resetResults();
      setUploadOpen(false);
    } catch (e) {
      setError(describeError(e));
    } finally {
      setCreating(null);
    }
  }

  async function runCheck() {
    if (!run || !sql.trim()) return;
    resetResults();
    setChecking(true);
    try {
      setCheckResult(await checkGeneralSql(run.run_id, sql));
    } catch (e) {
      setCheckResult(null);
      setError(describeError(e));
    } finally {
      setChecking(false);
    }
  }

  async function runRace() {
    if (!run || !consent || !sql.trim()) return;
    setConsent(false);
    setRaceResult(null);
    setOriginalSql(sql);
    setRacing(true);
    setError(null);
    setRaceRecorded(false);
    try {
      setRaceResult(await raceGeneralRepair(run.run_id, sql, true));
      setApplied(false);
    } catch (e) {
      if (recordedEntry) {
        setRaceResult(recordedEntry.race);
        setRaceRecorded(true);
      }
      setError(describeError(e));
    } finally {
      setRacing(false);
    }
  }

  // Zero-call offline replay of the recorded benchmark receipt: no consent
  // checkbox and no provider call.
  function replayRecorded() {
    if (!recordedEntry) return;
    setError(null);
    setOriginalSql(sql);
    setConsent(false);
    setRaceResult({ ...recordedEntry.race });
    setRaceRecorded(true);
    setApplied(false);
  }

  // Applying verified SQL also re-runs the deterministic oracle check so the
  // panel immediately shows 0 keys wrong instead of going blank.
  async function applySql(finalSql: string) {
    if (showRecorded && recordedEntry) {
      setRaceResult(recordedEntry.race);
      setRaceRecorded(true);
    }
    setBefore(checkResult?.mismatch_total ?? null);
    setCheckResult(null);
    setConsent(false);
    setSql(finalSql);
    setApplied(true);
    setActivePreset(null);
    if (!run) return;
    setChecking(true);
    setError(null);
    try {
      setCheckResult(await checkGeneralSql(run.run_id, finalSql));
    } catch (e) {
      setCheckResult(null);
      setError(describeError(e));
    } finally {
      setChecking(false);
    }
  }

  function metricName(name: string) {
    return domainKey && METRIC_LABEL[name] ? `${METRIC_LABEL[name]} · USD` : name;
  }
  const gTable = uploadTables.find((t) => t.name === grainTable);
  async function download(candidate: string) {
    if (!run || busy) return;
    setExporting(true);
    setError(null);
    try {
      await downloadGeneralExport(run.run_id, candidate);
    } catch (e) {
      setError(describeError(e));
    } finally {
      setExporting(false);
    }
  }

  return (
    <main className="limit anytables">
      <div className="intro">
        <div>
          <p className="eyebrow">SQL verification · Fireworks Nexus</p>
          <h1>Check a report and race four repairs</h1>
          <p className="meta">
            Choose a sample or upload 2–4 tables. Check each result against the source, then compare four SQL fixes.
          </p>
        </div>
      </div>

      <section className="domain-cards" aria-label="Datasets">
        {domains.map((d) => {
          const Icon = DOMAIN_ICON[d.key] ?? Database;
          return (
            <button
              key={d.key}
              className={"domain-card" + (domainKey === d.key ? " active" : "")}
              aria-pressed={domainKey === d.key}
              disabled={busy}
              onClick={() => void openDomain(d.key)}
            >
              <span className="domain-icon">
                {creating === d.key ? <Loader2 className="spin" size={18} /> : <Icon size={18} />}
              </span>
              <b>{DOMAIN_TITLE[d.key] ?? d.label}</b>
              <small>{DESCRIPTION[d.key] ?? d.description}</small>
              <em>
                {d.tables.length} tables · {d.contract.metrics.length} metric
                {d.contract.metrics.length === 1 ? "" : "s"} · {d.presets.length} examples
              </em>
            </button>
          );
        })}
        <button
          className={"domain-card upload" + (uploadOpen ? " active" : "")}
          aria-pressed={uploadOpen}
          disabled={busy}
          onClick={() => {
            setUploadOpen((v) => !v);
            setError(null);
          }}
        >
          <span className="domain-icon">
            <Upload size={18} />
          </span>
          <b>Upload any 2–4 CSVs</b>
          <small>Choose a unique key and up to two amounts. Keep filters and labels intact.</small>
          <em>Your data · CSV</em>
        </button>
      </section>
      {!run && !uploadOpen && !domainsError && <RaceBenchmark />}
      {domainsError && (
        <p className="error-box" role="alert">
          Could not load the bundled domains. Check the local API.
        </p>
      )}

      {error && (!run || uploadOpen) && <p ref={alertRef} role="alert" className="error-box">{error}</p>}
      {uploadOpen && (
        <section ref={uploadRef} className="panel upload-form" aria-label="Upload tables">
          <div className="row">
            <h2>
              <Table2 size={18} /> Upload any 2–4 CSVs
            </h2>
            <button
              className="icon"
              aria-label="Close upload"
              onClick={() => { setUploadOpen(false); setError(null); }}
            >
              <X size={16} />
            </button>
          </div>
          <label
            className="dropzone"
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              void sniffFiles(e.dataTransfer.files);
            }}
          >
            <FileSpreadsheet size={20} />
            <span>
              <b>Drop 2–4 CSV files or choose them</b>
              <small>Use UTF-8 files with headers and decimal amounts. Files are processed in memory and expire.</small>
            </span>
            <input
              type="file"
              multiple
              accept=".csv,text/csv"
              aria-label="Upload CSV files"
              onChange={(e) => {
                if (e.target.files) void sniffFiles(e.target.files);
              }}
            />
          </label>
          {uploadTables.length > 0 && (
            <div className="upload-fields">
              <p className="upload-tables">
                {uploadTables.map((t) => (
                  <span key={t.name}>
                    <b>{t.name}</b> {t.columns.length} cols
                  </span>
                ))}
              </p>
              <label>
                Grain table
                <select
                  aria-label="Grain table"
                  value={grainTable}
                  onChange={(e) => chooseGrainTable(e.target.value)}
                >
                  {uploadTables.map((t) => (
                    <option key={t.name}>{t.name}</option>
                  ))}
                </select>
              </label>
              <label>
                Grain key
                <select aria-label="Grain key" value={grainKey} onChange={(e) => {
                  const key = e.target.value;
                  setGrainKey(key);
                  setPassthrough(prev => prev.filter(col => col !== key));
                  setMetrics(prev => prev.map(m => {
                    const table = uploadTables.find(t => t.name === m.table);
                    return table?.columns.includes(key) ? { ...m, keyCol: key } : m;
                  }));
                }}>
                  {(gTable?.columns ?? []).map((c) => (
                    <option key={c}>{c}</option>
                  ))}
                </select>
              </label>
              {metrics.map((metric, index) => {
                const mTable = uploadTables.find((t) => t.name === metric.table);
                const suffix = index === 0 ? "" : ` (metric ${index + 1})`;
                return (
                  <div key={index} className="metric-form">
                    <label>
                      {`Metric table${suffix}`}
                      <select
                        aria-label={`Metric table${suffix}`}
                        value={metric.table}
                        onChange={(e) => chooseMetricTable(index, e.target.value)}
                      >
                        {uploadTables
                          .filter((t) => t.name !== grainTable)
                          .map((t) => (
                            <option key={t.name}>{t.name}</option>
                          ))}
                      </select>
                    </label>
                    <label>
                      {`Metric key column${suffix}`}
                      <select
                        aria-label={`Metric key column${suffix}`}
                        value={metric.keyCol}
                        onChange={(e) => updateMetric(index, { keyCol: e.target.value })}
                      >
                        {(mTable?.columns ?? []).map((c) => (
                          <option key={c}>{c}</option>
                        ))}
                      </select>
                    </label>
                    <label>
                      {`Amount column${suffix}`}
                      <select
                        aria-label={`Amount column${suffix}`}
                        value={metric.amountCol}
                        onChange={(e) => updateMetric(index, { amountCol: e.target.value })}
                      >
                        {(mTable?.columns ?? []).map((c) => (
                          <option key={c}>{c}</option>
                        ))}
                      </select>
                    </label>
                    <label>
                      {`Optional filter column${suffix}`}
                      <select
                        aria-label={`Filter column${suffix}`}
                        value={metric.filterCol}
                        onChange={(e) =>
                          updateMetric(index, {
                            filterCol: e.target.value,
                            filterValue: e.target.value ? metric.filterValue : "",
                          })
                        }
                      >
                        <option value="">(none)</option>
                        {(mTable?.columns ?? []).map((c) => (
                          <option key={c}>{c}</option>
                        ))}
                      </select>
                    </label>
                    {metric.filterCol && (
                      <label>
                        {`Filter value${suffix}`}
                        <input
                          aria-label={`Filter value${suffix}`}
                          value={metric.filterValue}
                          onChange={(e) => updateMetric(index, { filterValue: e.target.value })}
                          placeholder="e.g. paid"
                        />
                      </label>
                    )}
                    <label>
                      {`Output column name${suffix}`}
                      <input
                        aria-label={`Output column name${suffix}`}
                        value={metric.outputCol}
                        onChange={(e) => updateMetric(index, { outputCol: e.target.value })}
                      />
                    </label>
                    {index === 1 && (
                      <button
                        type="button"
                        className="ghost remove-metric"
                        onClick={() => setMetrics((prev) => prev.slice(0, 1))}
                      >
                        Remove metric 2
                      </button>
                    )}
                  </div>
                );
              })}
              {metrics.length === 1 && uploadTables.length > 2 && (
                <button type="button" className="secondary add-metric" onClick={addSecondMetric}>
                  + Add second conserved metric
                </button>
              )}
              <fieldset className="passthrough">
                <legend>Passthrough columns from {grainTable || "grain table"}</legend>
                {(gTable?.columns ?? [])
                  .filter((c) => c !== grainKey)
                  .map((c) => (
                    <label key={c} className="check">
                      <input
                        type="checkbox"
                        checked={passthrough.includes(c)}
                        onChange={(e) =>
                          setPassthrough((prev) =>
                            e.target.checked ? [...prev, c] : prev.filter((x) => x !== c),
                          )
                        }
                      />
                      {c}
                    </label>
                  ))}
              </fieldset>
              <div className="actions">
                <button
                  className="primary"
                  disabled={busy}
                  onClick={() => void createUploaded()}
                >
                  {creating === "upload" ? (
                    <Loader2 className="spin" size={15} />
                  ) : (
                    <Database size={15} />
                  )}
                  Create run &amp; load oracle
                </button>
              </div>
            </div>
          )}
        </section>
      )}

      {run && !uploadOpen && (
        <>
          <section ref={summaryRef} className="panel run-summary" aria-label="Run summary">
            <div className="row">
              <h2>
                <Database size={18} /> {domainKey ? DOMAIN_TITLE[domainKey] ?? domainKey : "Uploaded tables"}
                <small>{fmtInt(run.oracle.keys)} grain keys</small>
              </h2>
              <span className="run-tables">
                {run.tables.map((t) => (
                  <em key={t.name}>
                    {t.name} {fmtInt(t.rows)}
                  </em>
                ))}
              </span>
            </div>
            <p className="oracle-line">
              Independent pre-join oracle · grain <code>{run.contract.grain_table}.{run.contract.grain_key}</code>{" "}
              · {fmtInt(run.oracle.fanout_rows)} fan-out rows (max {run.oracle.max_fanout})
              {Object.entries(run.oracle.global_totals).map(([k, v]) => (
                <span key={k} className="oracle-total">
                  {metricName(k)} <b>{fmtUnits(v)}</b>
                </span>
              ))}
            </p>
            {Object.keys(run.oracle.orphan_rows).length > 0 && (
              <p className="error-box" role="alert">
                Some rows have no matching {run.contract.grain_key} and are excluded from the totals.
                Review {Object.keys(run.oracle.orphan_rows).join(", ")} before relying on this check.
              </p>
            )}
          </section>

          <section className="panel custom-sql any-sql" aria-label="Any-table SQL editor">
            {presets.length > 0 && (
              <div className="presets" role="group" aria-label="Broken SQL presets">
                {presets.map((p) => (
                  <button
                    key={p.key}
                    aria-pressed={activePreset === p.key}
                    disabled={busy}
                    onClick={() => choosePreset(p)}
                  >
                    {p.label}
                  </button>
                ))}
              </div>
            )}
            {activePresetObj && activePresetObj.sql === sql && (
              <p className="why">{activePresetObj.why}</p>
            )}
            <textarea
              aria-label="General SQL"
              readOnly={busy}
              spellCheck={false}
              value={sql}
              rows={Math.min(16, Math.max(6, sql.split("\n").length + 1))}
              onChange={(e) => {
                setSql(e.target.value);
                resetResults();
                setActivePreset(null);
              }}
            />
            <div className="actions">
              <button
                className="primary"
                disabled={busy || !sql.trim()}
                onClick={() => void runCheck()}
              >
                {checking ? <Loader2 className="spin" size={15} /> : <Play size={15} />}
                {checking ? "Checking keys…" : "Run oracle check"}
              </button>
            </div>
            <div ref={launchRef} className="race-launch">
              <label className="repair-consent">
                <input
                  type="checkbox"
                  checked={consent}
                  disabled={busy}
                  onChange={(e) => setConsent(e.target.checked)}
                />
                <ShieldCheck size={15} />
                <span>
                  Send this SQL (including comments and literals), schema, filter values and up to
                  three failure summaries to Fireworks. Remove sensitive text first. A live race may
                  cost up to eight model calls.
                </span>
              </label>
              <div className="race-buttons">
                {recordedEntry && (
                  <button
                    type="button"
                    className="secondary replay-recorded"
                    disabled={busy}
                    onClick={replayRecorded}
                  >
                    <History size={15} /> Replay recorded race (0 calls)
                  </button>
                )}
                <button
                  className="primary race-button"
                  disabled={!consent || busy || !sql.trim()}
                  onClick={() => void runRace()}
                >
                  {racing ? <Loader2 className="spin" size={15} /> : <Sparkles size={15} />}
                  {racing ? "Racing 4 lanes…" : "Launch 4-lane Fireworks Ultra-Fast race"}
                </button>
              </div>
            </div>
          </section>

          {error && !uploadOpen && (
            <p ref={alertRef} className="error-box" role="alert">
              {error}
            </p>
          )}

          {checkResult && (
            <section ref={resultRef} className="panel general-result" aria-label="Oracle check result">
              <p className={checkResult.passed ? "verdict good" : "verdict bad"} role="status">
                {checkResult.passed ? <CheckCircle2 size={17} /> : <TriangleAlert size={17} />}
                {checkResult.passed
                  ? "Every grain key reconciles with the independent pre-join oracle."
                  : `${fmtInt(checkResult.mismatch_total)} key${
                      checkResult.mismatch_total === 1 ? "" : "s"
                    } wrong`}
                <small>
                  {fmtInt(checkResult.rows_returned)} rows · {checkResult.elapsed_ms.toFixed(1)} ms
                </small>
              </p>
              {checkResult.passed && (
                <div className="verified-actions">
                  <strong>{before != null ? `${fmtInt(before)} → 0 mismatches` : "0 mismatches"}</strong>
                  <span>{fmtInt(run.oracle.keys)} keys verified on these tables</span>
                  <button className="primary" disabled={busy} onClick={() => void download(sql)}>
                    {exporting ? "Preparing bundle…" : "Export verified bundle"}
                  </button>
                </div>
              )}
              <div className="metric-grid">
                {Object.entries(checkResult.totals).map(([name, t]) => (
                  <div key={name} className={Number(t.difference) === 0 ? "metric good" : "metric bad"}>
                    <span title={name}>{metricName(name)}</span>
                    <strong>{fmtUnits(t.reported)}</strong>
                    <small>
                      oracle {fmtUnits(t.expected)} · drift {fmtDrift(t.difference)}
                    </small>
                  </div>
                ))}
              </div>
              <ul className="checks">
                {checkResult.checks.map((c) => (
                  <li key={c.name} className={c.passed ? "pass" : "fail"}>
                    {c.passed ? <CheckCircle2 size={15} /> : <TriangleAlert size={15} />}
                    <span className="check-label">{c.label}</span>
                    {c.passed ? (
                      <b className="ok">pass</b>
                    ) : (
                      <b className="bad">
                        {fmtInt(c.mismatch_count)} mismatch{c.mismatch_count === 1 ? "" : "es"}
                      </b>
                    )}
                  </li>
                ))}
              </ul>
              {checkResult.mismatches.length > 0 && (
                <div className="sql-mismatches">
                  <h3>
                    Keys to review{" "}
                    <small>
                      {fmtInt(Math.min(expanded ? 50 : 3, checkResult.mismatches.length))} of {fmtInt(checkResult.mismatch_total)}
                    </small>
                  </h3>
                  {checkResult.mismatches.length > 3 && (
                    <button className="ghost" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
                      {expanded ? "Show fewer" : `Show ${Math.min(50, checkResult.mismatches.length)} examples`}
                    </button>
                  )}
                  {checkResult.mismatches.slice(0, expanded ? 50 : 3).map((m) => (
                    <div key={String(m.grain_key)} className="general-miss">
                      <b>{m.grain_key ?? "NULL"}</b>
                      <span>{m.reason}</span>
                      {Object.entries(m.metrics).map(([name, v]) => (
                        <small key={name}>
                          {metricName(name)} · oracle {fmtUnits(v.expected)} · got {fmtUnits(v.got)} · drift{" "}
                          <b className="bad">{fmtDrift(v.difference)}</b>
                        </small>
                      ))}
                      {Object.entries(m.passthrough)
                        .filter(([, v]) => v.expected !== v.got)
                        .map(([col, v]) => (
                          <small key={col}>
                            {col}: expected “{v.expected}”, got “{v.got ?? "NULL"}”
                          </small>
                        ))}
                    </div>
                  ))}
                </div>
              )}
            </section>
          )}

          {raceResult && (
            <section ref={raceRef} className="panel race-wrap" aria-label="Race result">
              {!raceRecorded && raceResult.status !== "verified" && (
                <p className="repair-note" role="status">
                  Live race {RACE_STATUS[raceResult.status] ?? raceResult.status}
                  {raceResult.note ? ` — ${raceResult.note}` : ""}.
                </p>
              )}
              {(raceResult.status === "verified" || raceRecorded || !showRecorded) && (
                <RacePanel
                  result={raceResult}
                  originalSql={originalSql}
                  onApply={applySql}
                  applied={applied}
                  onExport={applied ? undefined : download}
                  busy={busy}
                  recorded={raceRecorded ? { date: RECORDED.generated_at } : undefined}
                />
              )}
              {showRecorded && recordedEntry && (
                <RacePanel
                  result={recordedEntry.race}
                  originalSql={originalSql}
                  onApply={applySql}
                  applied={applied}
                  onExport={download}
                  busy={busy}
                  recorded={{ date: RECORDED.generated_at }}
                />
              )}
            </section>
          )}
        </>
      )}
    </main>
  );
}
