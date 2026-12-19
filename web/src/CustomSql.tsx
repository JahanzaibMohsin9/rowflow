// "Test custom SQL": paste or edit a read-only SELECT, run it in the run's
// sandboxed DuckDB, and see exactly which orders it gets wrong and by how
// much — compared with the verified Group by order plan. The check itself is
// deterministic and local. Repair is opt-in: consent sends only the SQL, the
// fixed schema and anonymized failure shapes to Fireworks Nexus Auto, and
// every candidate it returns is still judged by the local oracle.

import { useEffect, useState } from "react";
import {
  CheckCircle2,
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
// in the UI. Shown when a live repair is unavailable or rate-limited.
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
}: {
  repair: RepairResult;
  before: number | null;
  applied: boolean;
  onApply: (sql: string) => void;
  recorded?: { date: string | null };
}) {
  const chain: string[] = [];
  if (before !== null) chain.push(String(before));
  for (const r of repair.rounds) if (r.mismatch_count !== null) chain.push(String(r.mismatch_count));
  return (
    <div className={"repair-receipt " + (repair.status === "verified" ? "good" : "bad")}>
      {recorded && (
        <p className="recorded-tag">
          <History size={14} /> Recorded replay — measured {recorded.date ?? "earlier"} on the
          2,000-order USD benchmark, not a live call
        </p>
      )}
      <p className="repair-head" role="status">
        <b>
          {repair.status === "verified"
            ? `Repair verified in round ${repair.rounds.length}`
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
      {repair.note && repair.status !== "verified" && <p className="repair-note">{repair.note}</p>}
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
          <code className="final-sql">{repair.final_sql}</code>
          <button
            className="primary"
            disabled={applied}
            onClick={() => onApply(repair.final_sql!)}
          >
            {applied ? <CheckCircle2 size={15} /> : <Play size={15} />}
            {applied ? "Applied to editor" : "Apply verified SQL"}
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
  const [consent, setConsent] = useState(false);
  const [repairing, setRepairing] = useState(false);
  const [repair, setRepair] = useState<RepairResult | null>(null);
  const [repairError, setRepairError] = useState<string | null>(null);
  const [applied, setApplied] = useState(false);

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

  function resetRepair() {
    setRepair(null);
    setRepairError(null);
    setApplied(false);
  }

  function choose(p: SqlPreset) {
    setActive(p.key);
    setSql(p.sql);
    setResult(null);
    setError(null);
    resetRepair();
  }

  async function runRepair() {
    if (!consent) return;
    setRepairing(true);
    setRepairError(null);
    try {
      setRepair(await repairSql(runId, sql, true));
    } catch (e) {
      setRepair(null);
      setRepairError(
        e instanceof ApiFailure
          ? e.body.message || "The repair request was refused."
          : "The local API did not respond.",
      );
    } finally {
      setRepairing(false);
    }
  }

  function applySql(finalSql: string) {
    setSql(finalSql);
    setResult(null);
    setError(null);
    setApplied(true);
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
  const recorded = active && preset && preset.sql === sql ? RECORDED.presets[active] : undefined;
  const showRecorded =
    !!recorded?.repair && !!repair && repair.status !== "verified" && !applied;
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
          resetRepair();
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
      {((result && !result.passed) || repair || repairError) && (
        <div className="repair">
          {result && !result.passed && !repair && (
            <>
              <label className="repair-consent">
                <input
                  type="checkbox"
                  checked={consent}
                  disabled={repairing}
                  onChange={(e) => setConsent(e.target.checked)}
                />
                <ShieldCheck size={15} />
                <span>
                  Send this SQL, the fixed table schema and up to 3 anonymized failure shapes
                  (item and payment counts, rounded amounts — never order IDs or rows) to
                  Fireworks Nexus Auto. Optional; provider charges may apply. Every candidate
                  is still judged by the local oracle.
                </span>
              </label>
              <div className="actions">
                <button
                  className="primary"
                  disabled={!consent || repairing}
                  onClick={runRepair}
                >
                  {repairing ? (
                    <Loader2 className="spin" size={15} />
                  ) : (
                    <Sparkles size={15} />
                  )}
                  {repairing ? "Repairing…" : "Repair with Fireworks Nexus"}
                </button>
              </div>
            </>
          )}
          {repairError && (
            <p className="error-box" role="alert">
              {repairError}
            </p>
          )}
          {repair && (
            <Receipt
              repair={repair}
              before={result?.mismatch_total ?? recorded?.initial_mismatch_count ?? null}
              applied={applied}
              onApply={applySql}
            />
          )}
          {showRecorded && recorded?.repair && (
            <Receipt
              repair={recorded.repair}
              before={recorded.initial_mismatch_count ?? null}
              applied={applied}
              onApply={applySql}
              recorded={{ date: RECORDED.generated_at }}
            />
          )}
        </div>
      )}
    </section>
  );
}
