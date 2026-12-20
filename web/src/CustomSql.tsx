// "Test custom SQL": paste or edit a read-only SELECT, run it in the run's
// sandboxed DuckDB, and see exactly which orders it gets wrong and by how
// much — compared with the verified Group by order plan. The check itself is
// deterministic. Live repair is opt-in and sends the SQL verbatim, the
// fixed schema and failure details to Fireworks Nexus Auto, and
// every candidate it returns is still judged by the local oracle.

import { useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  Download,
  CodeXml,
  History,
  Loader2,
  Play,
  ShieldCheck,
  Sparkles,
  Terminal,
  TriangleAlert,
  X,
} from "lucide-react";
import { ApiFailure, checkSql, fetchSqlPresets, repairSql } from "./api";
import shifted from "./shiftedPayments.json";
import recordedFile from "./recordedRepair.json";
import type {
  CustomSqlResult,
  RepairResult,
  RepairRound,
  SqlPreset,
  StrategyReport,
} from "./types";
import { fmtInt } from "./format";
import { useMoney } from "./currency";
import { Totals, shortId } from "./Workspace";

type RecordedEntry = {
  preset?: string;
  initial_mismatch_count?: number | null;
  repair?: RepairResult;
};

// Receipts measured once on the 2,000-order USD benchmark, labelled as such
// in the UI. Replay requires an exact preset match and always runs a fresh check.
const RECORDED = recordedFile as unknown as {
  generated_at: string | null;
  source: string;
  presets: Record<string, RecordedEntry>;
};

const STATUS_TEXT: Record<string, string> = {
  verified: "verified",
  failed: "not repaired",
  unavailable: "advisor unavailable",
  rate_limited: "rate limited",
  timeout: "timed out",
  error: "provider error",
  invalid: "unusable reply",
};

function Receipt({
  repair,
  before,
  applied,
  onApply,
  recorded,
  pending,
}: {
  repair: RepairResult;
  before: number | null;
  applied: boolean;
  pending: boolean;
  onApply: (sql: string) => void;
  recorded?: { date: string | null };
}) {
  const chain: string[] = [];
  if (before !== null) chain.push(String(before));
  for (const r of repair.rounds)
    if (r.mismatch_count !== null) chain.push(String(r.mismatch_count));
  return (
    <div
      className={
        "repair-receipt " +
        (recorded ? "historic" : repair.status === "verified" ? "good" : "bad")
      }
    >
      {recorded && (
        <p className="recorded-tag">
          <History size={14} /> Recorded replay — measured {recorded.date ?? "earlier"} on the
          2,000-order USD benchmark, not a live call
        </p>
      )}
      <p className="repair-head" role="status">
        <b>
          {repair.status === "verified"
            ? recorded
              ? "Historical benchmark result"
              : `Repair verified in round ${repair.rounds.length}`
            : `Repair ${STATUS_TEXT[repair.status] ?? repair.status}`}
        </b>
        {chain.length > 0 && (
          <span className="chain" aria-label="Mismatched orders per round">
            {chain.join(" → ")}
          </span>
        )}
        <small>
          {repair.model ?? "no model served"} · {repair.total_elapsed_ms} ms
        </small>
      </p>
      {repair.note && repair.status !== "verified" && (
        <p className="repair-note">{repair.note}</p>
      )}
      {repair.rounds.length > 0 && (
        <ol className="rounds">
          {repair.rounds.map((r: RepairRound) => (
            <li key={r.round} className={r.passed ? "pass" : "fail"}>
              <span className="round-no">Round {r.round}</span>
              <span className="round-model">{r.model ?? "—"}</span>
              <span className="round-ms">{r.elapsed_ms} ms</span>
              <span className="round-out">
                {r.error
                  ? `refused: ${r.error}`
                  : r.passed
                    ? "pass · 0 mismatches"
                    : `${r.mismatch_count ?? "?"} wrong · ${r.failed_checks.join(", ") || "failed"}`}
              </span>
            </li>
          ))}
        </ol>
      )}
      {repair.final_sql && (
        <div className="apply-row">
          <details>
            <summary>
              Candidate SQL <ChevronDown size={14} />
            </summary>
            <code className="final-sql">{repair.final_sql}</code>
          </details>
          <button
            className="primary"
            disabled={applied || pending}
            onClick={() => onApply(repair.final_sql!)}
          >
            {applied ? <CheckCircle2 size={15} /> : <Play size={15} />}
            {applied
              ? "Applied to editor"
              : recorded
                ? "Load recorded SQL and recheck"
                : "Apply verified SQL and recheck"}
          </button>
        </div>
      )}
    </div>
  );
}

const STARTER = `SELECT o.order_id,
       SUM(p.cents) AS paid_cents
FROM orders o
LEFT JOIN payments p ON p.order_id = o.order_id
GROUP BY o.order_id`;

export default function CustomSql({
  runId,
  autoCheck = false,
  orderCount,
  sourceCents,
  grouped,
  onClose,
  onFind,
  onNeedGrouped,
}: {
  runId: string;
  autoCheck?: boolean;
  orderCount: number;
  sourceCents: number | string;
  grouped?: StrategyReport;
  onClose: () => void;
  onFind: (orderId: string, key?: string | null) => void;
  onNeedGrouped?: () => void;
}) {
  const { fmt, fmtSigned } = useMoney();
  const [presets, setPresets] = useState<SqlPreset[]>([]);
  const [active, setActive] = useState<SqlPreset | null>(null);
  const [sql, setSql] = useState(STARTER);
  const [busy, setBusy] = useState(false);
  const [repairing, setRepairing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<CustomSqlResult | null>(null);
  const [consent, setConsent] = useState(false);
  const [repair, setRepair] = useState<RepairResult | null>(null);
  const [repairError, setRepairError] = useState<string | null>(null);
  const [applied, setApplied] = useState<"live" | "recorded" | null>(null);
  const [before, setBefore] = useState<number | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [editing, setEditing] = useState(true);
  const edited = useRef(false);
  const panel = useRef<HTMLElement>(null);
  const verdict = useRef<HTMLDivElement>(null);
  const pending = busy || repairing;
  const isShifted = active?.key === shifted.preset.key;
  const receipt = isShifted ? shifted as unknown as RecordedEntry
    : active ? RECORDED.presets[active.key] : undefined;
  const recorded = receipt?.repair;
  const canReplay = recorded?.status === "verified" && !!recorded.final_sql;
  const matches = result?.mismatches ?? [];

  useEffect(() => {
    let live = true;
    if (!autoCheck) panel.current?.scrollIntoView?.({ block: "start" });
    fetchSqlPresets()
      .then((list) => {
        if (!live) return;
        const demo = list.find((p) => p.key === "group_by_payment_id");
        const first = demo ?? list[0];
        setPresets(demo ? [demo, shifted.preset, ...list.filter((p) => p !== demo)] : list);
        if (!first || edited.current) return;
        choose(first);
        if (autoCheck && demo) void run(demo.sql);
      })
      .catch(() => {
        if (live && autoCheck)
          setError("Could not load the example. Paste a SELECT to run a check.");
      });
    return () => {
      live = false;
    };
  }, []);

  function reset() {
    setConsent(false);
    setRepair(null);
    setRepairError(null);
    setApplied(null);
    setBefore(null);
    setResult(null);
    setError(null);
    setExpanded(false);
    setEditing(true);
  }

  function choose(p: SqlPreset) {
    reset();
    setActive(p);
    setSql(p.sql);
  }

  async function run(query: string, source?: "live" | "recorded") {
    edited.current = true;
    setBusy(true);
    setError(null);
    setConsent(false);
    setExpanded(false);
    setResult(null);
    if (source) {
      setSql(query);
      setApplied(source);
      setBefore(result?.mismatch_total ?? null);
      setEditing(false);
    }
    try {
      const next = await checkSql(runId, query);
      setResult(next);
      setEditing(false);
      if (!grouped) onNeedGrouped?.();
    } catch (e) {
      setEditing(true);
      setError(
        e instanceof ApiFailure
          ? e.body.message || "The query was refused."
          : "The API did not respond.",
      );
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    if (!result || !verdict.current) return;
    const rect = verdict.current.getBoundingClientRect();
    if (rect.top < 0 || rect.top + 320 > window.innerHeight)
      verdict.current.scrollIntoView?.({ block: "start" });
  }, [result]);

  async function runRepair() {
    if (!consent || pending) return;
    setRepairing(true);
    setRepairError(null);
    setBefore(result?.mismatch_total ?? null);
    setConsent(false);
    try {
      setRepair(await repairSql(runId, sql, true));
    } catch (e) {
      setRepairError(
        e instanceof ApiFailure
          ? e.body.message || "The repair request was refused."
          : "The API did not respond.",
      );
    } finally {
      setRepairing(false);
    }
  }

  const liveVerified = repair?.status === "verified";
  const showRecorded =
    canReplay && !liveVerified && (!!repair || !!repairError || applied === "recorded");
  const labels: Record<string, string> = {
    group_by_payment_id: "Split payments",
    inner_join: "INNER JOIN",
    coalesce_zero: "COALESCE(SUM, 0)",
    sum_distinct: "SUM(DISTINCT)",
    ungrouped_cte: "Ungrouped CTE",
  };
  return (
    <section ref={panel} className="panel custom-sql" aria-label="Test custom SQL">
      <div className="row">
        <h2>
          <Terminal size={18} /> Test custom SQL
        </h2>
        <button
          className="icon"
          aria-label="Close custom SQL"
          disabled={repairing}
          onClick={onClose}
        >
          <X size={16} />
        </button>
      </div>
      {presets.length > 0 && (
        <div className="presets" role="group" aria-label="Broken SQL examples">
          {presets.map((p) => (
            <button
              key={p.key}
              disabled={pending}
              aria-pressed={active === p && !applied}
              title={p.label}
              onClick={() => choose(p)}
            >
              {labels[p.key] ?? p.label}
            </button>
          ))}
        </div>
      )}
      <div className="editor-top">
        {active && !applied ? (
          <p className="why">{active.why}</p>
        ) : (
          <b>
            {applied === "recorded"
              ? "Recorded candidate"
              : applied
                ? "Live Nexus candidate"
                : "Your query"}
          </b>
        )}
        {result && (
          <button
            className="secondary"
            disabled={pending}
            aria-expanded={editing}
            onClick={() => setEditing(!editing)}
          >
            <CodeXml size={15} />
            {editing ? "Hide SQL" : "View or edit SQL"}
          </button>
        )}
      </div>
      <div hidden={!editing}>
        <p className="hint">
          Read-only <code>SELECT</code> over <code>orders(order_id)</code>,{" "}
          <code>items(order_id, item_id)</code> and{" "}
          <code>payments(order_id, payment_id, cents)</code>. Return <code>order_id</code> and{" "}
          <code>paid_cents</code> (integer cents), optionally <code>item_count</code> and{" "}
          <code>payment_count</code>. Checking uses no model calls.
        </p>
        <textarea
          aria-label="Custom SQL"
          spellCheck={false}
          readOnly={pending}
          value={sql}
          rows={Math.min(14, Math.max(5, sql.split("\n").length + 1))}
          onChange={(e) => {
            edited.current = true;
            setSql(e.target.value);
            setActive(null);
            reset();
          }}
          onKeyDown={(e) => {
            if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
              e.preventDefault();
              if (!pending && sql.trim()) void run(sql);
            }
          }}
        />
        <div className="actions">
          <small>Ctrl + Enter to run</small>
          <button
            className="primary"
            disabled={pending || !sql.trim()}
            onClick={() => run(sql)}
          >
            <Play size={15} />
            {busy ? "Checking…" : "Run check"}
          </button>
        </div>
      </div>
      {busy && (
        <p className="notice" role="status">
          <Loader2 className="spin" size={15} />
          Checking against {fmtInt(orderCount)} orders…
        </p>
      )}
      {error && (
        <p className="error-box" role="alert">
          {error}
        </p>
      )}
      {result && (
        <div className="sql-result" ref={verdict}>
          <p role="status" className={result.passed ? "verdict good" : "verdict bad"}>
            {result.passed ? <CheckCircle2 size={17} /> : <TriangleAlert size={17} />}
            {result.passed
              ? applied
                ? "Repair verified on this dataset"
                : "Your query reconciles with the independent per-order totals."
              : fmtInt(result.mismatch_total) +
                " order" +
                (result.mismatch_total === 1 ? "" : "s") +
                " wrong · drift " +
                fmtSigned(result.totals.difference_cents)}
            {applied && before !== null && (
              <b className="change-count">
                {fmtInt(before)} → {fmtInt(result.mismatch_total)} mismatches
              </b>
            )}
            <small>
              {fmtInt(result.rows_returned)} rows · {result.elapsed_ms.toFixed(1)} ms
            </small>
          </p>
          <Totals
            source={sourceCents}
            reported={result.totals.reported_cents}
            diff={result.totals.difference_cents}
            wrong={result.mismatch_total}
            count={orderCount}
            passed={result.passed}
          />
          {result.passed && (
            <div className="sql-download">
              <span>
                This file contains the exact checked query. Strategy bundles use the built-in
                SQL.
              </span>
              <a
                className="primary"
                download={applied ? "rowflow-nexus.sql" : "rowflow-custom.sql"}
                href={"data:application/sql;charset=utf-8," + encodeURIComponent(sql)}
              >
                <Download size={15} />
                {applied ? "Download Nexus SQL" : "Download checked SQL"}
              </a>
            </div>
          )}
          {!result.passed && !applied && !liveVerified && (
            <div className="repair">
              <div className="repair-cta">
                <div>
                  <h3>
                    <Sparkles size={17} /> Repair with Nexus Auto
                  </h3>
                  <p>Every proposal must pass the same independent checks.</p>
                </div>
                {canReplay && !showRecorded && (
                  <button
                    className="secondary"
                    disabled={pending}
                    onClick={() => run(recorded!.final_sql!, "recorded")}
                  >
                    <History size={15} />
                    Replay recorded repair
                  </button>
                )}
                <button className="primary" disabled={!consent || pending} onClick={runRepair}>
                  {repairing ? <Loader2 className="spin" size={15} /> : <Sparkles size={15} />}
                  {repairing ? "Repairing…" : "Repair with Fireworks Nexus"}
                </button>
              </div>
              <label className="repair-consent">
                <input
                  type="checkbox"
                  checked={consent}
                  disabled={pending}
                  onChange={(e) => setConsent(e.target.checked)}
                />
                <ShieldCheck size={15} />
                <span>
                  Send this SQL verbatim, including comments and literals, to Fireworks with the
                  schema, failed checks and up to 3 examples with counts and rounded amounts.
                  Remove sensitive text first. Live calls may cost money. Replay uses no model
                  calls.
                </span>
              </label>
            </div>
          )}
          {repairError && (
            <p className="error-box" role="alert">
              {repairError}
            </p>
          )}
          {repair && (
            <Receipt
              repair={repair}
              before={before}
              applied={applied === "live"}
              pending={pending}
              onApply={(q) => run(q, "live")}
            />
          )}
          {showRecorded && recorded && (
            <Receipt
              repair={recorded}
              recorded={{ date: isShifted ? shifted.generated_at : RECORDED.generated_at }}
              before={
                receipt?.initial_mismatch_count ?? null
              }
              pending={pending}
              applied={applied === "recorded"}
              onApply={(q) => run(q, "recorded")}
            />
          )}
          {applied && !result.passed && (
            <p role="alert" className="error-box">
              The candidate failed on these orders. Edit the query or select a preset to start
              over.
            </p>
          )}
          <p className="compare-line">
            <b>Group by order</b> ·{" "}
            {grouped
              ? fmt(grouped.totals.reported_cents) +
                " · " +
                (grouped.passed ? "passes every check" : "fails")
              : "computing locally…"}
          </p>
          <ul className="checks">
            {result.checks.map((c) => (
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
          {!!matches.length && (
            <div className="sql-mismatches">
              <h3>
                Orders to review{" "}
                <small>
                  {fmtInt(expanded ? matches.length : Math.min(3, matches.length))} of{" "}
                  {fmtInt(result.mismatch_total)}
                </small>
                {matches.length > 3 && (
                  <button aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
                    {expanded ? "Show fewer" : "Show " + matches.length + " examples"}
                  </button>
                )}
              </h3>
              <div className="sql-miss legend" aria-hidden="true">
                <span>Order ID</span>
                <span>Source</span>
                <span>Query sum</span>
                <span>Drift</span>
                <span>Why</span>
              </div>
              {matches.slice(0, expanded ? matches.length : 3).map((m) => (
                <button
                  key={m.order_id}
                  className="sql-miss"
                  disabled={m.order_key === null}
                  title={
                    m.order_key === null
                      ? "No source order"
                      : "Trace " + m.order_id + " in the built-in strategy"
                  }
                  onClick={() => onFind(m.order_id, m.order_key)}
                >
                  <b data-label="Order ID">{shortId(m.order_id)}</b>
                  <span data-label="Source">{fmt(m.source_cents)}</span>
                  <span data-label="Query sum">{fmt(m.reported_cents)}</span>
                  <span
                    data-label="Drift"
                    className={
                      m.difference_cents != null && BigInt(m.difference_cents) !== 0n
                        ? "bad"
                        : ""
                    }
                  >
                    {fmtSigned(m.difference_cents)}
                  </span>
                  <small>
                    {m.result_rows && m.result_rows > 1 ? (
                      <>
                        {fmtInt(m.result_rows)} rows ·{" "}
                        {m.contributions?.map((value) => fmt(value)).join(" + ")}
                        {m.result_rows > 4 ? " + …" : ""}
                      </>
                    ) : (
                      m.reason
                    )}
                  </small>
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
