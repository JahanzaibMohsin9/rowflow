// Any tables & SQL race: three original multi-domain conservation benchmarks
// (or any 2–4 uploaded CSVs), an editable SQL editor with deterministic
// oracle checks, and a consent-gated 4-lane parallel Fireworks repair race.
// The existing Payment trace workspace is untouched and stays the default.

import { useEffect, useMemo, useState } from "react";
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
  generalExportUrl,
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
  const n = typeof v === "number" ? v : Number(v);
  if (!Number.isFinite(n)) return String(v);
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(n / 100);
}

function fmtDrift(v: number | string | null | undefined): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  if (!Number.isFinite(n)) return String(v);
  return (n > 0 ? "+" : "") + fmtUnits(v);
}

function starterSql(contract: GeneralContract): string {
  const metric = contract.metrics[0];
  const pass = contract.passthrough_cols.map((c) => `g.${c}`).join(", ");
  const where = metric.filter_col
    ? `\n  WHERE ${metric.filter_col} = '${(metric.filter_value ?? "").replace(/'/g, "''")}'`
    : "";
  return `WITH agg AS (
  SELECT ${metric.key_col},
         SUM(CAST(${metric.amount_col} AS DECIMAL(18, 2)) * ${metric.scale}) AS total
  FROM ${metric.table}${where}
  GROUP BY ${metric.key_col}
)
SELECT g.${contract.grain_key}${pass ? ", " + pass : ""}, agg.total AS ${metric.output_col}
FROM ${contract.grain_table} g
LEFT JOIN agg ON agg.${metric.key_col} = g.${contract.grain_key}`;
}

function headerColumns(text: string): string[] {
  const first = text.replace(/^\uFEFF/, "").split(/\r?\n/, 1)[0] ?? "";
  return first
    .split(",")
    .map((c) => c.trim().replace(/^"|"$/g, ""))
    .filter(Boolean);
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

  // Upload form state (client-side header sniffing only; the server
  // sanitizes names and validates everything).
  const [uploadOpen, setUploadOpen] = useState(false);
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

  async function sniffFiles(list: FileList | File[]) {
    const files = Array.from(list).filter((f) => /\.csv$/i.test(f.name)).slice(0, 4);
    if (files.length < 2) {
      setError("Choose 2 to 4 CSV files.");
      setUploadTables([]);
      return;
    }
    setError(null);
    const tables: UploadTable[] = [];
    for (const file of files) {
      const columns = headerColumns(await file.text());
      tables.push({ file, name: file.name.replace(/\.csv$/i, ""), columns });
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
    setChecking(true);
    setError(null);
    setRaceResult(null);
    setApplied(false);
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
    setRacing(true);
    setError(null);
    setRaceRecorded(false);
    try {
      setRaceResult(await raceGeneralRepair(run.run_id, sql, true));
      setApplied(false);
    } catch (e) {
      setRaceResult(null);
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
    setRaceResult(recordedEntry.race);
    setRaceRecorded(true);
    setApplied(false);
  }

  // Applying verified SQL also re-runs the deterministic oracle check so the
  // panel immediately shows 0 keys wrong instead of going blank.
  async function applySql(finalSql: string) {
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

  const gTable = uploadTables.find((t) => t.name === grainTable);
  const exportHref =
    run && raceResult?.final_sql ? generalExportUrl(run.run_id, raceResult.final_sql) : null;

  return (
    <main className="limit anytables">
      <div className="intro">
        <div>
          <p className="eyebrow">Any tables · conservation oracle · parallel repair</p>
          <h1>Any-table conservation &amp; SQL race</h1>
          <p className="meta">
            Any 2–4 tables, one declared contract, key-by-key oracle checks
            <i />
            four specialist lanes race, the oracle decides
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
              disabled={creating !== null}
              onClick={() => void openDomain(d.key)}
            >
              <span className="domain-icon">
                {creating === d.key ? <Loader2 className="spin" size={18} /> : <Icon size={18} />}
              </span>
              <b>{DOMAIN_TITLE[d.key] ?? d.label}</b>
              <small>{d.description}</small>
              <em>
                {d.tables.length} tables · {d.contract.metrics.length} metric
                {d.contract.metrics.length === 1 ? "" : "s"} · 3 broken presets
              </em>
            </button>
          );
        })}
        <button
          className={"domain-card upload" + (uploadOpen ? " active" : "")}
          aria-pressed={uploadOpen}
          disabled={creating !== null}
          onClick={() => {
            setUploadOpen((v) => !v);
            setError(null);
          }}
        >
          <span className="domain-icon">
            <Upload size={18} />
          </span>
          <b>Upload any 2–4 CSVs</b>
          <small>Pick the grain table, key, metric, optional filter and passthrough columns.</small>
          <em>arbitrary tables</em>
        </button>
      </section>
      {domainsError && (
        <p className="error-box" role="alert">
          Could not load the bundled domains. Check the local API.
        </p>
      )}

      {uploadOpen && (
        <section className="panel upload-form" aria-label="Upload tables">
          <div className="row">
            <h2>
              <Table2 size={18} /> Upload any 2–4 CSVs
            </h2>
            <button
              className="icon"
              aria-label="Close upload"
              onClick={() => setUploadOpen(false)}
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
              <small>First row is the header. Files are processed in memory and expire.</small>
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
                <select aria-label="Grain key" value={grainKey} onChange={(e) => setGrainKey(e.target.value)}>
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
                  disabled={creating !== null}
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

      {run && (
        <>
          <section className="panel run-summary" aria-label="Run summary">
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
                  {k} <b>{fmtUnits(v)}</b>
                </span>
              ))}
            </p>
          </section>

          <section className="panel custom-sql any-sql" aria-label="Any-table SQL editor">
            {presets.length > 0 && (
              <div className="presets" role="group" aria-label="Broken SQL presets">
                {presets.map((p) => (
                  <button
                    key={p.key}
                    aria-pressed={activePreset === p.key}
                    disabled={checking || racing}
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
                disabled={checking || racing || !sql.trim()}
                onClick={() => void runCheck()}
              >
                {checking ? <Loader2 className="spin" size={15} /> : <Play size={15} />}
                {checking ? "Checking keys…" : "Run oracle check"}
              </button>
            </div>
            <div className="race-launch">
              <label className="repair-consent">
                <input
                  type="checkbox"
                  checked={consent}
                  disabled={racing}
                  onChange={(e) => setConsent(e.target.checked)}
                />
                <ShieldCheck size={15} />
                <span>
                  Send this SQL, the table schema, the contract and up to 3 anonymized failure
                  shapes (child-row counts, rounded amounts — never key values or rows) to four
                  Fireworks lanes. Optional; provider charges may apply. Every lane&apos;s SQL is
                  judged by the local oracle.
                </span>
              </label>
              <div className="race-buttons">
                {recordedEntry && (
                  <button
                    type="button"
                    className="secondary replay-recorded"
                    disabled={racing || checking}
                    onClick={replayRecorded}
                  >
                    <History size={15} /> Replay recorded race (0 calls)
                  </button>
                )}
                <button
                  className="primary race-button"
                  disabled={!consent || racing || checking || !sql.trim()}
                  onClick={() => void runRace()}
                >
                  {racing ? <Loader2 className="spin" size={15} /> : <Sparkles size={15} />}
                  {racing ? "Racing 4 lanes…" : "Launch 4-lane Fireworks Ultra-Fast race"}
                </button>
              </div>
            </div>
          </section>

          {error && (
            <p className="error-box" role="alert">
              {error}
            </p>
          )}

          {checkResult && (
            <section className="panel general-result" aria-label="Oracle check result">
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
              <div className="metric-grid">
                {Object.entries(checkResult.totals).map(([name, t]) => (
                  <div key={name} className={Number(t.difference) === 0 ? "metric good" : "metric bad"}>
                    <span>{name}</span>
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
                    Worst broken keys{" "}
                    <small>
                      {checkResult.mismatches.length < checkResult.mismatch_total
                        ? `largest ${fmtInt(checkResult.mismatches.length)} of ${fmtInt(
                            checkResult.mismatch_total,
                          )}`
                        : fmtInt(checkResult.mismatch_total)}
                    </small>
                  </h3>
                  {checkResult.mismatches.slice(0, 12).map((m) => (
                    <div key={String(m.grain_key)} className="general-miss">
                      <b>{m.grain_key ?? "NULL"}</b>
                      <span>{m.reason}</span>
                      {Object.entries(m.metrics).map(([name, v]) => (
                        <small key={name}>
                          {name}: oracle {fmtUnits(v.expected)} · got {fmtUnits(v.got)} · drift{" "}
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
            <section className="panel race-wrap" aria-label="Race result">
              {!raceRecorded && raceResult.status !== "verified" && (
                <p className="repair-note" role="status">
                  Live race {RACE_STATUS[raceResult.status] ?? raceResult.status}
                  {raceResult.note ? ` — ${raceResult.note}` : ""}.
                </p>
              )}
              {(raceResult.status === "verified" || raceRecorded || !showRecorded) && (
                <RacePanel
                  result={raceResult}
                  originalSql={sql}
                  onApply={applySql}
                  applied={applied}
                  exportHref={exportHref}
                  recorded={raceRecorded ? { date: RECORDED.generated_at } : undefined}
                />
              )}
              {showRecorded && recordedEntry && (
                <RacePanel
                  result={recordedEntry.race}
                  originalSql={sql}
                  onApply={applySql}
                  applied={applied}
                  exportHref={
                    recordedEntry.race.final_sql
                      ? generalExportUrl(run.run_id, recordedEntry.race.final_sql)
                      : null
                  }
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
