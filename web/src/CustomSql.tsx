// "Test custom SQL": paste or edit a read-only SELECT, run it in the run's
// sandboxed DuckDB, and see exactly which orders it gets wrong and by how
// much — compared with the verified Group by order plan. Deterministic and
// local: no model call, nothing exported.

import { useEffect, useState } from "react";
import { CheckCircle2, Loader2, Play, Terminal, TriangleAlert, X } from "lucide-react";
import { ApiFailure, checkSql, fetchSqlPresets } from "./api";
import type { CustomSqlResult, SqlPreset, StrategyReport } from "./types";
import { fmtInt } from "./format";
import { useMoney } from "./currency";
import { Totals, shortId } from "./Workspace";

const STARTER = `SELECT o.order_id,
       SUM(p.cents) AS paid_cents
FROM orders o
LEFT JOIN payments p ON p.order_id = o.order_id
GROUP BY o.order_id`;

export default function CustomSql({
  runId,
  orderCount,
  sourceCents,
  grouped,
  onClose,
  onFind,
  onNeedGrouped,
}: {
  runId: string;
  orderCount: number;
  sourceCents: number | string;
  grouped?: StrategyReport;
  onClose: () => void;
  onFind: (orderId: string) => void;
  onNeedGrouped?: () => void;
}) {
  const { fmt, fmtSigned } = useMoney();
  const [presets, setPresets] = useState<SqlPreset[]>([]);
  const [active, setActive] = useState<string | null>(null);
  const [sql, setSql] = useState(STARTER);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<CustomSqlResult | null>(null);

  useEffect(() => {
    let live = true;
    fetchSqlPresets()
      .then((list) => {
        if (!live) return;
        setPresets(list);
        if (list.length) {
          setActive(list[0].key);
          setSql(list[0].sql);
        }
      })
      .catch(() => undefined); // presets are optional; the editor still works
    return () => {
      live = false;
    };
  }, []);

  function choose(p: SqlPreset) {
    setActive(p.key);
    setSql(p.sql);
    setResult(null);
    setError(null);
  }

  async function run() {
    setBusy(true);
    setError(null);
    try {
      setResult(await checkSql(runId, sql));
      // Compare against the verified plan: a free, local computation.
      if (!grouped) onNeedGrouped?.();
    } catch (e) {
      setResult(null);
      setError(
        e instanceof ApiFailure
          ? e.body.message || "The query was refused."
          : "The local API did not respond.",
      );
    } finally {
      setBusy(false);
    }
  }

  const preset = presets.find((p) => p.key === active);
  return (
    <section className="panel custom-sql" aria-label="Test custom SQL">
      <div className="row">
        <h2>
          <Terminal size={18} /> Test custom SQL
        </h2>
        <button className="icon" aria-label="Close custom SQL" onClick={onClose}>
          <X size={16} />
        </button>
      </div>
      <p className="hint">
        Read-only <code>SELECT</code> over <code>orders(order_id)</code>,{" "}
        <code>items(order_id, item_id)</code> and{" "}
        <code>payments(order_id, payment_id, cents)</code>. Return <code>order_id</code> and{" "}
        <code>paid_cents</code> (integer cents), optionally <code>item_count</code> and{" "}
        <code>payment_count</code>. Runs locally in a sandbox; nothing is exported or sent.
      </p>
      {presets.length > 0 && (
        <div className="presets" role="group" aria-label="Broken SQL examples">
          {presets.map((p) => (
            <button
              key={p.key}
              aria-pressed={active === p.key}
              disabled={busy}
              onClick={() => choose(p)}
            >
              {p.label}
            </button>
          ))}
        </div>
      )}
      {preset && preset.sql === sql && <p className="why">{preset.why}</p>}
      <textarea
        aria-label="Custom SQL"
        spellCheck={false}
        value={sql}
        rows={Math.min(16, Math.max(6, sql.split("\n").length + 1))}
        onChange={(e) => {
          setSql(e.target.value);
          setResult(null);
        }}
        onKeyDown={(e) => {
          if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && !busy) void run();
        }}
      />
      <div className="actions">
        <small>Ctrl + Enter to run</small>
        <button className="primary" disabled={busy || !sql.trim()} onClick={run}>
          {busy ? <Loader2 className="spin" size={15} /> : <Play size={15} />}
          {busy ? "Checking…" : "Run check"}
        </button>
      </div>
      {error && (
        <p className="error-box" role="alert">
          {error}
        </p>
      )}
      {result && (
        <div className="sql-result" role="status">
          <p className={result.passed ? "verdict good" : "verdict bad"}>
            {result.passed ? <CheckCircle2 size={17} /> : <TriangleAlert size={17} />}
            {result.passed
              ? "Your query reconciles with the independent per-order totals."
              : `${fmtInt(result.mismatch_total)} order${
                  result.mismatch_total === 1 ? "" : "s"
                } wrong · drift ${fmtSigned(result.totals.difference_cents)}`}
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
          <p className="compare-line">
            <b>Group by order</b> ·{" "}
            {grouped
              ? `${fmt(grouped.totals.reported_cents)} · ${
                  grouped.passed ? "passes every check" : "fails"
                }`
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
          {result.mismatches.length > 0 && (
            <div className="sql-mismatches">
              <h3>
                Orders it gets wrong{" "}
                <small>
                  {result.mismatches.length < result.mismatch_total
                    ? `largest ${fmtInt(result.mismatches.length)} of ${fmtInt(
                        result.mismatch_total,
                      )}`
                    : fmtInt(result.mismatch_total)}
                </small>
              </h3>
              <div className="sql-miss legend" aria-hidden="true">
                <span>Order ID</span>
                <span>Source</span>
                <span>Your query</span>
                <span>Drift</span>
                <span>Why</span>
              </div>
              {result.mismatches.map((m) => (
                <button
                  key={m.order_id}
                  className="sql-miss"
                  title={`Find ${m.order_id} in the ledger`}
                  onClick={() => onFind(m.order_id)}
                >
                  <b data-label="Order ID">{shortId(m.order_id)}</b>
                  <span data-label="Source">{fmt(m.source_cents)}</span>
                  <span data-label="Your query">{fmt(m.reported_cents)}</span>
                  <span data-label="Drift" className="bad">
                    {fmtSigned(m.difference_cents)}
                  </span>
                  <small>{m.reason}</small>
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
