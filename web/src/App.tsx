import { useEffect, useRef, useState } from "react";
import { CircleHelp, Upload, X, Loader2, FlaskConical, GitFork, Table2 } from "lucide-react";
import { fetchConfig, fetchSample, deleteRun, createBenchmarkRun } from "./api";
import SampleView, { type Sample } from "./SampleView";
import ImportView from "./ImportView";
import RunView from "./RunView";
import AnyTablesView from "./AnyTablesView";
import { LOCAL_CONFIG, type AppConfig, type RunCreated } from "./types";

export default function App() {
  const [sample, setSample] = useState<Sample | null>(null);
  const [failed, setFailed] = useState(false);
  const [importing, setImporting] = useState(false);
  const [run, setRun] = useState<RunCreated | null>(null);
  const [config, setConfig] = useState<AppConfig>(LOCAL_CONFIG);
  const guide = useRef<HTMLDialogElement>(null);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState(false);
  const [quickDemo, setQuickDemo] = useState(false);
  const [visitedTables, setVisitedTables] = useState(false);
  const [mode, setMode] = useState<"payments" | "tables">("payments");

  useEffect(() => {
    fetchSample<Sample>()
      .then(setSample)
      .catch(() => setFailed(true));
    // Older or offline APIs simply keep the local defaults.
    fetchConfig()
      .then(setConfig)
      .catch(() => undefined);
  }, []);
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [importing, run, mode]);
  async function tryBenchmark() {
    setStarting(true);
    setStartError(false);
    try {
      const generated = await createBenchmarkRun();
      setQuickDemo(true);
      setRun(generated);
    } catch {
      setStartError(true);
    } finally {
      setStarting(false);
    }
  }
  function openImport() {
    setStartError(false);
    setImporting(true);
  }
  function replaceRun(next: RunCreated | null) {
    if (run) void deleteRun(run.run_id).catch(() => undefined);
    setQuickDemo(false);
    setRun(next);
    setImporting(false);
  }
  return (
    <>
      <header className="top">
        <div className="limit">
          <div className="brand">
            <svg viewBox="0 0 36 36" width="34" height="34" aria-hidden="true">
              <rect width="36" height="36" rx="10" fill="#5c49e9" />
              <path
                d="M7 10h7c6 0 4 8 10 8h5M7 18h5c7 0 7 8 13 8h4"
                fill="none"
                stroke="white"
                strokeWidth="3.3"
                strokeLinecap="round"
              />
              <path
                d="M22 10h7M7 26h6"
                stroke="#c3bcff"
                strokeWidth="3.3"
                strokeLinecap="round"
              />
            </svg>
            RowFlow
          </div>
          <span className="local">
            <i />
            {config.public_demo ? "Public demo" : "Local workspace"}
          </span>
          <nav className="mode-switch" aria-label="Workspace">
            <button
              aria-pressed={mode === "payments"}
              onClick={() => setMode("payments")}
            >
              <GitFork size={14} /> Payment trace
            </button>
            <button aria-pressed={mode === "tables"} onClick={() => { setVisitedTables(true); setMode("tables"); }}>
              <Table2 size={14} /> Any tables &amp; SQL race
            </button>
          </nav>
          <button
            className="help"
            onClick={() => guide.current?.showModal()}
            aria-label="Quick guide"
          >
            <CircleHelp size={17} />
            <span>Quick guide</span>
          </button>
          {mode === "payments" && !importing && !run && (
            <button
              className="primary try-benchmark"
              disabled={starting}
              onClick={tryBenchmark}
            >
              {starting ? <Loader2 className="spin" size={16} /> : <FlaskConical size={16} />}
              {starting ? "Generating…" : "Try 2,000 orders"}
            </button>
          )}
          {mode === "payments" && !importing && (
            <button
              className={run ? "primary" : "secondary import-link"}
              disabled={starting}
              onClick={openImport}
            >
              <Upload size={16} />
              {run ? "New import" : "Import CSVs"}
            </button>
          )}
        </div>
      </header>
      {startError && (
        <div className="limit">
          <p role="alert" className="error-box">
            Could not start the benchmark. Check the API and try again.
          </p>
        </div>
      )}
      <dialog
        ref={guide}
        aria-labelledby="guide-title"
        onClick={(e) => {
          if (e.target === guide.current) guide.current.close();
        }}
      >
        <article>
          <div className="row">
            <h2 id="guide-title">{mode === "tables" ? "How to check and repair SQL" : "How to reconcile payments"}</h2>
            <button
              className="icon"
              aria-label="Close guide"
              onClick={() => guide.current?.close()}
            >
              <X size={18} />
            </button>
          </div>
          {mode === "tables" ? (
            <ol>
              <li><b>Pick a report.</b> Start with SaaS B2B ARR or upload two to four CSVs. Choose the table that should have one row per key and the amounts to sum.</li>
              <li><b>Run oracle check.</b> RowFlow totals each metric directly from the source before any joins, then checks every key in your report.</li>
              <li><b>Compare repairs.</b> Replay the four recorded candidates on a bundled example. A live race is optional and may use up to eight calls.</li>
              <li><b>Apply verified SQL.</b> Check the winning query against the active tables. Export the query and its regression check when it passes.</li>
            </ol>
          ) : <ol>
            <li>
              <b>Choose your data.</b> Explore five synthetic orders, try the bundled
              2,000-order USD dataset, or import orders, items and payments as CSV files. The
              target is one payment total per order in BRL, USD, EUR or GBP.
            </li>
            <li>
              <b>Follow a payment.</b> Select an order in the ledger. Hover or focus a payment
              to highlight its path. The original join counts it once for every matching item.
            </li>
            <li>
              <b>Compare strategies.</b> Distinct amounts can lose separate payments with equal
              values. Group by order adds payments before joining items.
            </li>
            <li>
              <b>Test a report.</b> Try 2,000 orders to check a query that balances but splits
              payments across rows. Replay a saved repair or request a live one, then recheck it
              on these orders.
            </li>
            <li>
              <b>Inspect the evidence.</b> Check missing rows and SQL. After importing, export a
              verified query and regression checks when all checks pass.
            </li>
          </ol>}
          <p>
            {config.public_demo
              ? "Public demo: uploads are processed in server memory, never stored, and expire after a few idle minutes. The model advisor is off."
              : "Files stay local. Optional Nexus advice requires consent and sends only aggregate counts."}
          </p>
          <p>
            Live Nexus repair sends the full SQL, including comments and literals, plus the
            schema, any filter values and failure details. Remove sensitive text first. Recorded replay uses no
            model calls.
          </p>
        </article>
      </dialog>
      {visitedTables && <div hidden={mode !== "tables"}><AnyTablesView /></div>}
      {importing && <div hidden={mode !== "payments"}>
        <ImportView
          config={config}
          onBack={() => setImporting(false)}
          onDone={replaceRun}
          onDiscard={run ? () => replaceRun(null) : undefined}
        />
      </div>}
      <div hidden={importing || mode === "tables"}>
        {run ? (
          <RunView
            key={run.run_id}
            run={run}
            onReset={openImport}
            advisorEnabled={config.advisor_enabled}
            quickDemo={quickDemo}
          />
        ) : failed ? (
          <main role="alert" className="limit">
            Could not load the sample. Check the API connection and try again.{" "}
            <button className="secondary" onClick={() => location.reload()}>
              Retry
            </button>
          </main>
        ) : sample ? (
          <SampleView data={sample} />
        ) : (
          <main role="status" className="limit">
            <Loader2 className="spin" /> Checking sample payments…
          </main>
        )}
      </div>
    </>
  );
}
