import { useCallback, useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  ChevronRight,
  Download,
  GitCompare,
  Loader2,
  ScanSearch,
  Sparkles,
  Terminal,
  TriangleAlert,
  Info as InfoIcon,
} from "lucide-react";
import { ApiFailure, compareRun, exportUrl, fetchOrders, fetchTrace } from "./api";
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
import { centsBig, fmtInt, fmtSigned } from "./format";
import PaymentFlow from "./PaymentFlow";
import CustomSql from "./CustomSql";
import { CurrencyContext } from "./currency";
import { Ledger, Overview, Totals } from "./Workspace";

const ALL: StrategyKey[] = ["naive_join", "distinct_amounts", "group_children"];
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

function AdvisoryPanel({ advisory }: { advisory: Advisory }) {
  const planLabels: Record<string, string> = {
    group_children: "group each child table by order",
    distinct_amounts: "sum distinct amounts",
    ask_user: "clarification",
  };
  if (advisory.status !== "ok") {
    return (
      <p className="advisory off" role="status">
        <Sparkles size={14} /> {advisory.note} (advisor {advisory.status}; no suggestion
        applied, built-in checks stand)
      </p>
    );
  }
  if (advisory.needs_clarification) {
    return (
      <p className="advisory" role="status">
        <Sparkles size={14} />
        <span>
          Nexus Auto asks for clarification instead of proposing a query — {advisory.reason}
          {advisory.review ? " (needs review)" : ""}.{" "}
          <small>
            {advisory.model} · {advisory.elapsed_ms} ms · nothing was executed
          </small>
        </span>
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
          {advisory.model} · {advisory.elapsed_ms} ms · suggestion only; the plan ran locally
          and local checks decide validity
        </small>
      </span>
    </p>
  );
}

export default function RunView({
  run,
  onReset,
  advisorEnabled = true,
  quickDemo = false,
}: {
  run: RunCreated;
  onReset: () => void;
  advisorEnabled?: boolean;
  quickDemo?: boolean;
}) {
  const [strategy, setStrategy] = useState<StrategyKey>("naive_join");
  const [reports, setReports] = useState<Record<string, StrategyReport>>({
    naive_join: run.baseline,
  });
  const [filter, setFilter] = useState<string>(
    run.baseline.passed || run.blocked ? "all" : "changed",
  );
  const [page, setPage] = useState<OrdersPage | null>(null);
  const [orders, setOrders] = useState<OrderSummary[]>([]);
  const [search, setSearch] = useState("");
  const [searchApplied, setSearchApplied] = useState("");
  const [listError, setListError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [comparing, setComparing] = useState<StrategyKey | "all" | null>(null);
  const [compareError, setCompareError] = useState<string | null>(null);
  const [adviceConsent, setAdviceConsent] = useState(false);
  const [advisory, setAdvisory] = useState<Advisory | null>(null);
  const [finding, setFinding] = useState(false);
  const [findError, setFindError] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [trace, setTrace] = useState<OrderTrace | null>(null);
  const [traceError, setTraceError] = useState(false);
  const [traceAttempt, setTraceAttempt] = useState(0);
  const [sqlOpen, setSqlOpen] = useState(quickDemo);
  const [autoCheck, setAutoCheck] = useState(quickDemo);
  function closeSql() {
    setSqlOpen(false);
    setAutoCheck(false);
  }
  const firstPage = useRef(true);
  const workspace = useRef<HTMLDivElement>(null);
  const seq = useRef(0);

  const report = reports[strategy];

  const load = useCallback(
    async (cursor: string | null, replace: boolean) => {
      const id = ++seq.current;
      setLoading(true);
      setListError(null);
      try {
        const result = await fetchOrders(
          run.run_id,
          strategy,
          filter,
          cursor,
          searchApplied || null,
        );
        if (id !== seq.current) return; // a newer request superseded this one
        if (firstPage.current && result.orders.length) {
          firstPage.current = false;
          const first =
            result.orders.find((o) => o.items === 2 && o.payments === 2 && o.equal_amounts) ??
            result.orders.find((o) => o.items === 2 && o.payments > 0 && o.payments <= 2) ??
            result.orders[0];
          setSelected(first.key);
        }
        setPage(result);
        setOrders((prev) => (replace ? result.orders : [...prev, ...result.orders]));
      } catch (e) {
        if (id !== seq.current) return;
        setListError(
          e instanceof ApiFailure && e.status === 410
            ? "This run expired. Import the files again."
            : "Could not load orders. Check the local API.",
        );
      } finally {
        if (id === seq.current) setLoading(false);
      }
    },
    [run.run_id, strategy, filter, searchApplied],
  );

  // Filter, strategy or search changes always restart the listing from the
  // first page — a stale cursor must never carry over. An uncomputed
  // strategy waits for its compare to finish: listing it in parallel would
  // run a redundant full scan on the server.
  const ready = !!report;
  useEffect(() => {
    setOrders([]);
    setPage(null);
    if (!ready) {
      seq.current++; // drop any in-flight page for the previous strategy
      setLoading(false);
      return;
    }
    load(null, true);
  }, [load, ready]);

  // Debounce the search box; the server filters before pagination.
  useEffect(() => {
    const timer = setTimeout(() => setSearchApplied(search.trim()), 250);
    return () => clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    setTrace(null);
    setTraceError(false);

    if (!selected) return;
    let live = true;
    fetchTrace(run.run_id, selected)
      .then((t) => live && setTrace(t))
      .catch(() => {
        if (live) {
          setTrace(null);
          setTraceError(true);
        }
      });
    return () => {
      live = false;
    };
  }, [run.run_id, selected, traceAttempt]);

  async function compute(keys: StrategyKey[], scope: StrategyKey | "all") {
    setComparing(scope);
    setCompareError(null);
    try {
      const result = await compareRun(run.run_id, keys, false);
      setReports((prev) => ({
        ...prev,
        ...Object.fromEntries(result.results.map((r) => [r.strategy, r])),
      }));
    } catch (e) {
      setCompareError(
        e instanceof ApiFailure ? e.body.message : "Comparison failed. Check the local API.",
      );
    } finally {
      setComparing(null);
    }
  }

  async function runCompare() {
    setComparing("all");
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
        e instanceof ApiFailure ? e.body.message : "Comparison failed. Check the local API.",
      );
    } finally {
      setComparing(null);
    }
  }

  // Selecting a strategy that has not been compared yet computes it locally
  // on demand — a deterministic, free request. Controls stay mounted; the
  // previous result stays available if the request fails.
  function selectStrategy(key: StrategyKey) {
    if (comparing && !reports[key]) return;
    setStrategy(key);
    if (!reports[key]) void compute([key], key);
  }

  const plan = trace?.plans.find((p) => p.strategy === strategy);
  const issues = run.warnings.filter((w) => w.count > 0);
  const failed = report?.checks.filter((c) => !c.passed) ?? [];
  const wrong = report?.checks.find((c) => c.name === "amount_per_order")?.mismatch_count ?? 0;
  const summaries = Object.fromEntries(
    ALL.map((k) => {
      const r = reports[k];
      return [
        k,
        comparing === k
          ? "Computing…"
          : r
            ? r.passed && !run.blocked
              ? "Matched"
              : fmtSigned(r.totals.difference_cents, run.currency)
            : undefined,
      ];
    }),
  );
  // A deliberate selection brings the comparison controls into view on
  // desktop; on phones the trace sits far above the ledger, so bring the
  // trace itself into view instead. Runs after commit so the panel exists.
  const [scrollTick, setScrollTick] = useState(0);
  function select(key: string) {
    setSelected(key);
    setScrollTick((n) => n + 1);
  }
  useEffect(() => {
    if (!scrollTick) return;
    const narrow = window.innerWidth <= 620;
    workspace.current
      ?.querySelector(sqlOpen ? ".trace-context" : narrow ? ".flow" : ".plans")
      ?.scrollIntoView?.({ block: "start" });
  }, [scrollTick]);
  // Compare the same order under each strategy, even if the current result is empty.
  async function traceEqualPayments() {
    setFinding(true);
    setFindError(false);
    try {
      const candidates = await fetchOrders(
        run.run_id,
        "naive_join",
        "equal_payments",
        null,
        null,
      );
      const example =
        candidates.orders.find((o) => o.items === 2 && o.payments === 2) ??
        candidates.orders.find((o) => o.items > 1 && o.payments <= 4) ??
        candidates.orders[0];
      if (!example) throw new Error("No example");
      firstPage.current = false;
      setFilter("equal_payments");
      setSearch("");
      setSearchApplied("");
      select(example.key);
    } catch {
      setFindError(true);
    } finally {
      setFinding(false);
    }
  }
  return (
    <CurrencyContext.Provider value={run.currency}>
      <main className="limit" ref={workspace}>
        <Overview
          benchmark={run.benchmark}
          counts={run.counts}
          strategy={strategy}
          onPlan={selectStrategy}
          summaries={summaries}
          disabled={(key) => !reports[key] && (!!run.blocked || !!comparing)}
        >
          {sqlOpen && !run.blocked && (
            <CustomSql
              runId={run.run_id}
              autoCheck={autoCheck}
              orderCount={run.counts.orders}
              sourceCents={run.source.payment_cents}
              grouped={reports.group_children}
              onClose={closeSql}
              onNeedGrouped={() => {
                if (!comparing && !reports.group_children)
                  void compute(["group_children"], "group_children");
              }}
              onFind={(orderId, key) => {
                firstPage.current = false;
                setFilter("all");
                setSearch(orderId);
                setSearchApplied(orderId);
                if (key) select(key);
                else setSelected(null);
              }}
            />
          )}
        </Overview>
        {run.blocked && (
          <p role="alert" className="error-box">
            Verification blocked. Some child rows reference missing orders.{" "}
            {issues.find((w) => w.kind === "orphan_children")?.sample[0]}
            <button onClick={onReset}>Choose files</button>
          </p>
        )}
        <div className="run-tools">
          <details className="issues">
            <summary>
              <InfoIcon />
              {issues.length ? "Review data (" + issues.length + ")" : "Input details"}{" "}
              <ChevronRight size={14} />
            </summary>
            <div>
              <b>
                {fmtInt(
                  strategy === "group_children"
                    ? run.counts.orders
                    : run.counts.estimated_joined_rows,
                )}{" "}
                join rows
              </b>
              {issues.map((w) => (
                <p key={w.kind}>{warningText(w)}</p>
              ))}
              <p>All orders · Sum of recorded payments · {run.currency}</p>
            </div>
          </details>
          {run.source.orders_with_equal_payment_amounts > 0 && (
            <button className="find" disabled={finding} onClick={traceEqualPayments}>
              {finding ? <Loader2 className="spin" size={15} /> : <ScanSearch size={15} />}Trace
              equal payments
            </button>
          )}
          <button
            className="secondary"
            aria-expanded={sqlOpen}
            disabled={!!run.blocked}
            onClick={() =>
              sqlOpen
                ? workspace.current
                    ?.querySelector(".custom-sql")
                    ?.scrollIntoView?.({ block: "start" })
                : setSqlOpen(true)
            }
          >
            <Terminal size={15} /> {sqlOpen ? "Back to custom SQL" : "Test custom SQL"}
          </button>
          {advisorEnabled && (
            <label
              className="consent"
              title="Optional. Sends only aggregate counts to Fireworks when you compare. May incur charges."
            >
              <input
                type="checkbox"
                disabled={!!run.blocked || !!comparing}
                checked={adviceConsent}
                onChange={(e) => setAdviceConsent(e.target.checked)}
              />
              <Sparkles size={15} /> Ask Nexus on compare
            </label>
          )}
          <button
            className="secondary"
            onClick={runCompare}
            disabled={!!comparing || !!run.blocked}
          >
            {comparing === "all" ? (
              <Loader2 className="spin" size={15} />
            ) : (
              <GitCompare size={15} />
            )}
            {comparing === "all" ? "Comparing…" : "Compare all strategies"}
          </button>
          {report?.passed && !run.blocked ? (
            <a
              href={exportUrl(run.run_id, strategy)}
              className="primary"
              download="rowflow_export.zip"
            >
              <Download size={15} /> Export {report.label} bundle
            </a>
          ) : (
            <a href="#verification" className="secondary status-link">
              <TriangleAlert size={15} />
              {failed.length ? failed.length + " failed checks" : "View checks"}
            </a>
          )}
        </div>
        {findError && (
          <p role="alert" className="error-box">
            Could not load an equal-payment order. Try again or reimport the files.
          </p>
        )}
        {adviceConsent && (
          <p className="notice">
            Comparing sends aggregate counts to Fireworks. No order IDs or records are sent. API
            charges may apply.
          </p>
        )}
        {advisory && <AdvisoryPanel advisory={advisory} />}
        {compareError && (
          <div className="error-box" role="alert">
            {compareError}{" "}
            <button onClick={() => (report ? runCompare() : compute([strategy], strategy))}>
              Retry
            </button>
          </div>
        )}
        {!report && !compareError && (
          <p className="notice" role="status">
            <Loader2 className="spin" size={16} />
            Computing locally…
          </p>
        )}
        {report && (
          <Totals
            source={run.source.payment_cents}
            reported={report.totals.reported_cents}
            diff={report.totals.difference_cents}
            wrong={wrong}
            count={run.counts.orders}
            passed={report.passed}
            blocked={!!run.blocked}
          />
        )}
        {selected &&
          (traceError ? (
            <div className="error-box" role="alert">
              <span>Could not load the trace.</span>
              <button onClick={() => setTraceAttempt((v) => v + 1)}>Retry</button>
            </div>
          ) : trace && trace.key === selected && plan ? (
            <PaymentFlow
              key={trace.key}
              order={trace.order_id}
              items={trace.source.item_ids}
              payments={plan.payment_copies}
              plan={plan}
              source={centsBig(trace.source.paid_cents)}
              details={trace}
              onUnpin={() => setSelected(null)}
            />
          ) : (
            <div className="flow pending" role="status">
              <Loader2 className="spin" size={18} /> Tracing payments…
            </div>
          ))}
        {report && (
          <>
            <Ledger
              orders={orders}
              total={page?.total ?? 0}
              selected={selected}
              onSelect={select}
              filter={filter}
              onFilter={setFilter}
              search={search}
              onSearch={setSearch}
              loading={loading}
              sql={report.sql}
              extra={
                <>
                  {listError && (
                    <div className="error-box" role="alert">
                      {listError}
                      <button onClick={() => load(null, true)}>Retry</button>
                    </div>
                  )}
                  {filter === "changed" && report.passed && !loading && orders.length === 0 && (
                    <button
                      className="secondary show-all"
                      onClick={() => {
                        setFilter("all");
                        setSearch("");
                      }}
                    >
                      Show all orders
                    </button>
                  )}
                  {page?.next_cursor && (
                    <div className="load-row">
                      <span>
                        {fmtInt(orders.length)} of {fmtInt(page.total)} loaded
                      </span>
                      <button
                        className="secondary"
                        disabled={loading}
                        onClick={() => load(page.next_cursor, false)}
                      >
                        {loading ? "Loading…" : "Load more"}
                      </button>
                    </div>
                  )}
                </>
              }
            />
            <section className="panel verification" id="verification" aria-label="Checks">
              <div className="row">
                <h2>Verification checks</h2>
                <span>
                  {report.label} · {report.elapsed_ms.toFixed(1)} ms
                </span>
              </div>
              <CheckList checks={report.checks} />
              <p>
                {run.blocked
                  ? "Fix the missing parent orders before exporting."
                  : report.passed
                    ? "The bundle contains the selected built-in SQL, regression check, report and affected orders. Download custom SQL separately in the editor."
                    : "Export unlocks when all checks pass. Missing payments stay null."}
              </p>
            </section>
          </>
        )}
      </main>
    </CurrencyContext.Provider>
  );
}
