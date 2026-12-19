// The investigation view for one imported run: overview, strategy
// comparison, evidence list and inline order trace.

import { useCallback, useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  ChevronRight,
  Code2,
  Download,
  GitCompare,
  Loader2,
  RefreshCw,
  Search,
  Sparkles,
  TriangleAlert,
  X,
} from "lucide-react";
import {
  ApiFailure,
  compareRun,
  deleteRun,
  exportUrl,
  fetchOrders,
  fetchTrace,
} from "./api";
import type {
  Advisory,
  CheckResult,
  OrderSummary,
  OrderTrace,
  OrdersPage,
  RunCreated,
  RunWarning,
  StrategyKey,
  StrategyReport,
} from "./types";
import { centsValue, fmt, fmtInt, fmtSigned } from "./format";

const ALL: StrategyKey[] = ["naive_join", "distinct_amounts", "group_children"];
const FILTERS: { key: string; label: string }[] = [
  { key: "changed", label: "Changed" },
  { key: "equal_payments", label: "Equal payment amounts" },
  { key: "missing", label: "Missing records" },
  { key: "all", label: "All" },
];

function warningText(w: RunWarning): string {
  switch (w.kind) {
    case "orders_without_items":
      return `${w.count} order${w.count === 1 ? "" : "s"} with no item rows`;
    case "orders_without_payments":
      return `${w.count} order${w.count === 1 ? "" : "s"} with no payment records`;
    case "equal_payment_amounts":
      return `${w.count} order${w.count === 1 ? "" : "s"} with equal payment amounts`;
    case "orphan_children":
      return `${w.count} child row${w.count === 1 ? "" : "s"} without a matching order`;
    default:
      return `${w.kind}: ${w.count}`;
  }
}

function CheckList({ checks }: { checks: CheckResult[] }) {
  return (
    <ul className="checks">
      {checks.map((c) => (
        <li key={c.name} className={c.passed ? "pass" : "fail"}>
          {c.passed ? <CheckCircle2 size={15} /> : <TriangleAlert size={15} />}
          <span className="check-label">{c.label}</span>
          {c.passed ? (
            <b className="ok">pass</b>
          ) : (
            <b className="bad">
              {fmtInt(c.mismatch_count)} mismatch
              {c.mismatch_count === 1 ? "" : "es"}
              {c.sample_ids.length > 0 && ` · e.g. ${c.sample_ids.slice(0, 3).join(", ")}`}
            </b>
          )}
        </li>
      ))}
    </ul>
  );
}

function Flow({
  run,
  report,
  onPickProblem,
}: {
  run: RunCreated;
  report: StrategyReport;
  onPickProblem: () => void;
}) {
  const joined = run.counts.estimated_joined_rows;
  const inflated = report.checks.find((c) => c.name === "amount_per_order");
  const problem = !report.passed;
  return (
    <svg
      className="flow"
      viewBox="0 0 660 132"
      role="img"
      aria-label={`Payment records to joined report flow: ${run.source.payment_records} payment records, ${joined} joined rows, reported total ${fmt(report.totals.reported_cents)}`}
    >
      <rect x="8" y="30" width="190" height="72" rx="10" className="flow-box" />
      <text x="103" y="52" textAnchor="middle" className="flow-title">
        Payment records
      </text>
      <text x="103" y="72" textAnchor="middle" className="flow-count">
        {fmtInt(run.source.payment_records)} rows
      </text>
      <text x="103" y="92" textAnchor="middle" className="flow-money">
        {fmt(run.source.payment_cents)}
      </text>

      <line x1="198" y1="66" x2="246" y2="66" className="flow-arrow" />
      <polygon points="246,60 258,66 246,72" className="flow-arrow" />

      <rect
        x="258"
        y="30"
        width="170"
        height="72"
        rx="10"
        className={problem ? "flow-box hot clickable" : "flow-box"}
        onClick={onPickProblem}
      />
      <text x="343" y="52" textAnchor="middle" className="flow-title">
        {report.label}
      </text>
      <text x="343" y="72" textAnchor="middle" className="flow-count">
        {fmtInt(joined)} → {fmtInt(report.totals.orders_reported)} rows
      </text>
      <text x="343" y="92" textAnchor="middle" className="flow-note">
        {problem ? "rows repeated per item" : "one row per order"}
      </text>

      <line x1="428" y1="66" x2="476" y2="66" className="flow-arrow" />
      <polygon points="476,60 488,66 476,72" className="flow-arrow" />

      <rect
        x="488"
        y="30"
        width="164"
        height="72"
        rx="10"
        className={problem ? "flow-box hot clickable" : "flow-box ok"}
        onClick={onPickProblem}
      />
      <text x="570" y="52" textAnchor="middle" className="flow-title">
        Reported total
      </text>
      <text x="570" y="72" textAnchor="middle" className={problem ? "flow-money bad" : "flow-money"}>
        {fmt(report.totals.reported_cents)}
      </text>
      <text x="570" y="92" textAnchor="middle" className="flow-note">
        {problem
          ? `${fmtSigned(report.totals.difference_cents)} vs source`
          : "matches source"}
      </text>
      {inflated && !inflated.passed && (
        <text x="343" y="122" textAnchor="middle" className="flow-note bad">
          {fmtInt(inflated.mismatch_count)} orders changed by the join
        </text>
      )}
    </svg>
  );
}

export default function RunView({
  run,
  onReset,
}: {
  run: RunCreated;
  onReset: () => void;
}) {
  const [strategy, setStrategy] = useState<StrategyKey>("naive_join");
  const [reports, setReports] = useState<Record<string, StrategyReport>>({
    naive_join: run.baseline,
  });
  const [filter, setFilter] = useState<string>(
    run.baseline.passed ? "all" : "changed"
  );
  const [page, setPage] = useState<OrdersPage | null>(null);
  const [orders, setOrders] = useState<OrderSummary[]>([]);
  const [search, setSearch] = useState("");
  const [listError, setListError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [comparing, setComparing] = useState(false);
  const [compareError, setCompareError] = useState<string | null>(null);
  const [adviceConsent, setAdviceConsent] = useState(false);
  const [advisory, setAdvisory] = useState<Advisory | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [trace, setTrace] = useState<OrderTrace | null>(null);
  const seq = useRef(0);

  const report = reports[strategy];

  const load = useCallback(
    async (cursor: string | null, replace: boolean) => {
      const id = ++seq.current;
      setLoading(true);
      setListError(null);
      try {
        const result = await fetchOrders(run.run_id, strategy, filter, cursor);
        if (id !== seq.current) return; // a newer request superseded this one
        setPage(result);
        setOrders((prev) => (replace ? result.orders : [...prev, ...result.orders]));
      } catch (e) {
        if (id !== seq.current) return;
        setListError(
          e instanceof ApiFailure && e.status === 410
            ? "This run expired. Import the files again."
            : "Could not load orders. Check the local API."
        );
      } finally {
        if (id === seq.current) setLoading(false);
      }
    },
    [run.run_id, strategy, filter]
  );

  useEffect(() => {
    setOrders([]);
    setPage(null);
    load(null, true);
  }, [load]);

  useEffect(() => {
    setTrace(null);
    if (!selected) return;
    let live = true;
    fetchTrace(run.run_id, selected)
      .then((t) => live && setTrace(t))
      .catch(() => live && setTrace(null));
    return () => {
      live = false;
    };
  }, [run.run_id, selected]);

  async function runCompare() {
    setComparing(true);
    setCompareError(null);
    try {
      const result = await compareRun(run.run_id, ALL, adviceConsent);
      setReports((prev) => ({
        ...prev,
        ...Object.fromEntries(result.results.map((r) => [r.strategy, r])),
      }));
      setAdvisory(result.advisory);
    } catch (e) {
      setCompareError(
        e instanceof ApiFailure
          ? e.body.message
          : "Comparison failed. Check the local API."
      );
    } finally {
      setComparing(false);
    }
  }

  function reset() {
    deleteRun(run.run_id).catch(() => undefined);
    onReset();
  }

  const visible = orders.filter((o) =>
    search.trim() === ""
      ? true
      : o.order_id.toLowerCase().includes(search.trim().toLowerCase())
  );
  const source = run.source;
  const diff = report
    ? centsValue(report.totals.reported_cents)! -
      centsValue(source.payment_cents)!
    : 0;

  return (
    <main>
      <div className="intro">
        <div>
          <p className="eyebrow">Local import · {run.counts.orders} orders</p>
          <h1>Payment reconciliation</h1>
        </div>
        <div className="source">
          <button className="ghost" onClick={reset}>
            <RefreshCw size={16} /> New import
          </button>
        </div>
      </div>

      {run.blocked === "orphan_children" && (
        <div className="banner bad" role="alert">
          <TriangleAlert size={16} />
          <span>
            Verification is blocked: child rows reference orders that are not
            in the orders file.{" "}
            {(() => {
              const w = run.warnings.find((x) => x.kind === "orphan_children");
              return w ? w.sample[0] : "";
            })()}
          </span>
        </div>
      )}

      <section className="warnings" aria-label="Review warnings">
        {run.warnings.map((w) => (
          <span className={w.kind === "orphan_children" ? "pill bad" : "pill"} key={w.kind}>
            {w.kind === "orphan_children" ? <TriangleAlert size={13} /> : null}
            {warningText(w)}
          </span>
        ))}
        <span className="pill quiet">
          {fmtInt(source.payment_records)} payment records ·{" "}
          {fmt(source.payment_cents)} source total
        </span>
      </section>

      {report && (
        <>
          <div className="plans compare-bar" role="group" aria-label="SQL strategy">
            {ALL.map((key) => {
              const r = reports[key];
              const meta = run.strategies.find((s) => s.key === key)!;
              return (
                <button
                  key={key}
                  aria-pressed={key === strategy}
                  className={r ? (r.passed ? "has-pass" : "has-fail") : ""}
                  onClick={() => setStrategy(key)}
                >
                  {meta.label}
                  {r && (
                    <small>
                      {r.passed ? "✓ reconciled" : fmtSigned(r.totals.difference_cents)}
                    </small>
                  )}
                </button>
              );
            })}
            <button
              className="primary"
              disabled={comparing || run.blocked !== null}
              onClick={runCompare}
              title={
                run.blocked ? "Blocked: orphan child rows in this input" : undefined
              }
            >
              {comparing ? <Loader2 className="spin" size={16} /> : <GitCompare size={16} />}
              {comparing ? "Comparing…" : "Compare all strategies"}
            </button>
            {compareError && <span className="inline-error">{compareError}</span>}
          </div>
          <label className="consent">
            <input
              type="checkbox"
              checked={adviceConsent}
              onChange={(e) => setAdviceConsent(e.target.checked)}
            />
            <span>
              Ask Nexus Auto for a suggestion — sends aggregate table counts
              only, no order ids or rows. Optional; built-in checks always run.
            </span>
          </label>
          {advisory && <AdvisoryPanel advisory={advisory} />}

          <section className="totals" aria-live="polite">
            <div>
              <span>Source payments</span>
              <strong>{fmt(source.payment_cents)}</strong>
            </div>
            <div>
              <span>Reported · {report.label}</span>
              <strong>{fmt(report.totals.reported_cents)}</strong>
            </div>
            <div className={report.passed ? "ok" : "warning"}>
              <span>
                {report.passed ? <CheckCircle2 size={16} /> : <TriangleAlert size={16} />}
                {report.passed ? "Reconciled on this input" : "Difference"}
              </span>
              <strong>{fmtSigned(diff)}</strong>
            </div>
          </section>

          <section className="panel" aria-label="Join flow">
            <div className="panel-title">
              <h2>From source to report</h2>
              <small>
                {fmtInt(run.counts.items)} item rows ·{" "}
                {fmtInt(run.counts.payments)} payment records
              </small>
            </div>
            <div className="flow-wrap">
              <Flow
                run={run}
                report={report}
                onPickProblem={() => setFilter("changed")}
              />
            </div>
          </section>

          <div className="panels">
            <section className="panel" aria-label="Evidence">
              <div className="panel-title">
                <h2>Evidence · {fmtInt(page?.total ?? 0)} orders</h2>
                <small>{fmtInt(page?.mismatch_count ?? 0)} mismatched</small>
              </div>
              <div className="list-tools">
                <div className="filters" role="group" aria-label="Evidence filter">
                  {FILTERS.map((f) => (
                    <button
                      key={f.key}
                      aria-pressed={filter === f.key}
                      onClick={() => setFilter(f.key)}
                    >
                      {f.label}
                    </button>
                  ))}
                </div>
                <label className="search">
                  <Search size={14} />
                  <input
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    placeholder="Filter loaded rows by order id"
                    aria-label="Filter loaded rows by order id"
                  />
                  {search && (
                    <button onClick={() => setSearch("")} aria-label="Clear search">
                      <X size={14} />
                    </button>
                  )}
                </label>
              </div>
              {listError && (
                <p className="foot bad" role="alert">
                  <TriangleAlert size={14} /> {listError}
                  <button className="ghost" onClick={() => load(null, true)}>
                    Retry
                  </button>
                </p>
              )}
              <div className="ledger">
                <div className="line legend wide">
                  <span>Order</span>
                  <span>Items</span>
                  <span>Pays</span>
                  <span>Source</span>
                  <span>Reported</span>
                  <span>Difference</span>
                </div>
                {loading && orders.length === 0 && (
                  <p className="foot">
                    <Loader2 className="spin" size={14} /> Loading orders…
                  </p>
                )}
                {!loading && visible.length === 0 && !listError && (
                  <p className="foot">
                    No orders match this filter{search ? " or search" : ""}.
                  </p>
                )}
                {visible.map((o) => (
                  <div key={o.key}>
                    <button
                      className="line wide"
                      aria-pressed={selected === o.key}
                      aria-expanded={selected === o.key}
                      onClick={() => setSelected(selected === o.key ? null : o.key)}
                    >
                      <b>{o.order_id}</b>
                      <span>{fmtInt(o.items)}</span>
                      <span>{fmtInt(o.payments)}</span>
                      <span className="mono">{fmt(o.source_cents)}</span>
                      <span className={`mono ${o.changed ? "bad" : ""}`}>
                        {fmt(o.reported_cents)}
                      </span>
                      <span className={`mono ${o.changed ? "bad" : ""}`}>
                        {o.difference_cents === null
                          ? o.missing_payments
                            ? "missing"
                            : "—"
                          : fmtSigned(o.difference_cents)}
                      </span>
                    </button>
                    {selected === o.key && (
                      <Trace trace={trace} strategy={strategy} />
                    )}
                  </div>
                ))}
              </div>
              {page?.next_cursor && (
                <div className="actions">
                  <button
                    className="ghost"
                    disabled={loading}
                    onClick={() => load(page.next_cursor, false)}
                  >
                    {loading ? (
                      <Loader2 className="spin" size={14} />
                    ) : (
                      <ChevronRight size={14} />
                    )}
                    Load more ({fmtInt(orders.length)} of {fmtInt(page.total)} loaded)
                  </button>
                </div>
              )}
            </section>

            <section className="panel" aria-label="Checks">
              <div className="panel-title">
                <h2>Checks · {report.label}</h2>
                <small>
                  {report.provenance === "built_in" ? "built-in SQL" : report.provenance} ·{" "}
                  {report.elapsed_ms.toFixed(1)} ms
                </small>
              </div>
              <CheckList checks={report.checks} />
              <p className="foot">
                Every check compares the executed SQL against an independent
                Python total computed from the raw payment records before any
                join. Missing payments stay NULL, never zero.
              </p>
              <div className="export-row">
                {report.passed ? (
                  <a
                    className="primary"
                    href={exportUrl(run.run_id, strategy)}
                    download="rowflow_export.zip"
                  >
                    <Download size={16} /> Export verified bundle
                  </a>
                ) : (
                  <span className="export-disabled">
                    <Download size={16} /> Export locked —{" "}
                    {report.checks.filter((c) => !c.passed).length} check
                    {report.checks.filter((c) => !c.passed).length === 1 ? "" : "s"} failing
                  </span>
                )}
                <small>
                  repaired.sql · assert_conservation.sql ·
                  reconciliation_report.json · affected_orders.csv
                </small>
              </div>
              <details className="sql">
                <summary>
                  <Code2 size={16} /> Executed SQL <ChevronRight size={14} />
                </summary>
                <pre>{report.sql}</pre>
              </details>
            </section>
          </div>
        </>
      )}
    </main>
  );
}

function AdvisoryPanel({ advisory }: { advisory: Advisory }) {
  const planLabels: Record<string, string> = {
    group_children: "group each child table by order",
    distinct_amounts: "sum distinct amounts",
    payments_only: "report payments without items",
    ask_user: "ask the analyst",
  };
  if (advisory.status !== "ok") {
    return (
      <p className="advisory off" role="status">
        <Sparkles size={14} /> {advisory.note} (advisor {advisory.status}; no
        suggestion applied)
      </p>
    );
  }
  return (
    <p className="advisory" role="status">
      <Sparkles size={14} />
      <span>
        Nexus Auto suggests <b>{planLabels[advisory.plan ?? ""] ?? advisory.plan}</b> —{" "}
        {advisory.reason}
        {advisory.review ? " (needs review)" : ""}.{" "}
        <small>
          {advisory.model} · {advisory.elapsed_ms} ms · suggestion only, the plan ran
          locally and local checks decide validity
        </small>
      </span>
    </p>
  );
}

function Trace({
  trace,
  strategy,
}: {
  trace: OrderTrace | null;
  strategy: StrategyKey;
}) {
  if (!trace) {
    return (
      <div className="trace-inline" aria-live="polite">
        <p className="foot">Loading trace…</p>
      </div>
    );
  }
  const plan = trace.plans.find((p) => p.strategy === strategy) ?? trace.plans[0];
  return (
    <div className="trace-inline">
      <div className="trace-cols">
        <div>
          <h3>Source rows</h3>
          <ul className="refs">
            <li>orders.csv row {trace.source.orders_csv_row}</li>
            {trace.source.item_csv_rows.length > 0 && (
              <li>
                items.csv rows {trace.source.item_csv_rows.join(", ")} ·{" "}
                {trace.source.item_ids.join(", ")}
              </li>
            )}
            {trace.source.payment_csv_rows.length > 0 && (
              <li>payments.csv rows {trace.source.payment_csv_rows.join(", ")}</li>
            )}
            <li className="strong">source total {fmt(trace.source.paid_cents)}</li>
          </ul>
        </div>
        <div>
          <h3>Payments under {plan.label.toLowerCase()}</h3>
          <ul className="refs">
            {plan.payment_copies.map((p) => (
              <li key={p.payment_id}>
                payment {p.payment_id} · {fmt(p.cents)} →{" "}
                {p.copies === 1 ? (
                  <b className="ok">counted once</b>
                ) : p.copies === 0 ? (
                  <b className="bad">skipped (equal amount)</b>
                ) : (
                  <b className="bad">counted ×{p.copies}</b>
                )}
              </li>
            ))}
            {plan.payment_copies.length === 0 && <li>No payment records.</li>}
            <li className="strong">reported {fmt(plan.reported_cents)}</li>
          </ul>
        </div>
      </div>
      <p className="why">{plan.why}</p>
      <details>
        <summary>
          All {fmtInt(trace.join.pair_count)} joined item × payment pairs
          {trace.join.truncated ? " (first 400 shown)" : ""}
        </summary>
        <div className="pairs">
          {trace.join.pairs.map((pair, i) => (
            <span key={i}>
              {pair.item_id ?? "∅"}×{pair.payment_id ?? "∅"}
            </span>
          ))}
        </div>
      </details>
      <div className="plan-totals">
        {trace.plans.map((p) => (
          <span key={p.strategy} className={p.strategy === strategy ? "current" : ""}>
            {p.label}: {fmt(p.reported_cents)}
          </span>
        ))}
        <span className="current source">source: {fmt(trace.source.paid_cents)}</span>
      </div>
    </div>
  );
}
