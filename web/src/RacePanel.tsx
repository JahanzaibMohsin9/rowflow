// 4-lane parallel Fireworks Ultra-Fast repair race receipt.
// Shows every lane side by side with its model, strategy, latency and the
// oracle's verdict. The oracle (server-side sandbox + independent pre-join
// totals) is the only judge; a lane's own answer is never trusted. When a
// live race is unavailable or rate-limited the parent passes a recorded
// replay, clearly labelled as measured earlier and not a live call.

import { CheckCircle2, Download, History, Play, ShieldCheck, Timer, TriangleAlert, XCircle } from "lucide-react";
import type { LaneReceipt, RaceResult } from "./types";
import { fmtInt } from "./format";

const ERROR_LABEL: Record<string, string> = {
  timeout: "TIMED OUT",
  invalid: "NO USABLE SQL",
  rate_limited: "RATE LIMITED",
  unavailable: "UNAVAILABLE",
  error: "PROVIDER ERROR",
};

function laneStatus(r: LaneReceipt, result: RaceResult): { label: string; kind: string } {
  if (r.passed) {
    const won = r.round === result.winning_round && r.lane === result.winning_lane;
    return won ? { label: "WINNER", kind: "winner" } : { label: "PASS", kind: "pass" };
  }
  if (r.error) {
    if (r.error.startsWith("refused")) return { label: "REFUSED BY SANDBOX", kind: "fail" };
    return { label: ERROR_LABEL[r.error] ?? "ERROR", kind: "fail" };
  }
  return { label: "REJECTED BY ORACLE", kind: "fail" };
}

export type DiffLine = { type: "same" | "add" | "del"; text: string };

const SQL_BREAKS: [RegExp, string][] = [
  [/\s+(LEFT\s+JOIN)\b/gi, "\n$1"],
  [/\s+(RIGHT\s+JOIN)\b/gi, "\n$1"],
  [/\s+(INNER\s+JOIN)\b/gi, "\n$1"],
  [/\s+(GROUP\s+BY)\b/gi, "\n$1"],
  [/\s+(ORDER\s+BY)\b/gi, "\n$1"],
  [/\s+(UNION\s+ALL)\b/gi, "\n$1"],
  [/\s+(WITH)\b/gi, "\n$1"],
  [/\s+(SELECT)\b/gi, "\n$1"],
  [/\s+(FROM)\b/gi, "\n$1"],
  [/\s+(WHERE)\b/gi, "\n$1"],
  [/\s+(HAVING)\b/gi, "\n$1"],
  [/\s+((?<!LEFT\s)(?<!RIGHT\s)(?<!INNER\s)(?<!OUTER\s)(?<!CROSS\s)JOIN)\b/gi, "\n$1"],
];

/** Lightly pretty-print a single-line SQL statement on major keywords for
 * the visual diff ONLY. Multi-line SQL is returned unchanged, and the raw
 * verified SQL is always what gets applied, executed and exported. */
export function prettySql(sql: string): string {
  const trimmed = sql.trim();
  if (trimmed.includes("\n")) return sql;
  let out = trimmed;
  for (const [pattern, replacement] of SQL_BREAKS) out = out.replace(pattern, replacement);
  return out;
}

/** Smallest line diff (LCS) between the submitted SQL and the verified SQL. */
export function diffLines(before: string, after: string): DiffLine[] {
  const a = before.replace(/\r\n/g, "\n").split("\n");
  const b = after.replace(/\r\n/g, "\n").split("\n");
  const n = a.length;
  const m = b.length;
  // Keep pasted SQL with thousands of blank lines from exhausting browser memory.
  if (n * m > 1_000_000) {
    return [
      ...a.map(text => ({ type: "del" as const, text })),
      ...b.map(text => ({ type: "add" as const, text })),
    ];
  }
  const lcs: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      lcs[i][j] = a[i] === b[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
    }
  }
  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      out.push({ type: "same", text: a[i] });
      i++;
      j++;
    } else if (lcs[i + 1][j] >= lcs[i][j + 1]) {
      out.push({ type: "del", text: a[i++] });
    } else {
      out.push({ type: "add", text: b[j++] });
    }
  }
  while (i < n) out.push({ type: "del", text: a[i++] });
  while (j < m) out.push({ type: "add", text: b[j++] });
  return out;
}

function speedup(result: RaceResult): string | null {
  if (!result.wall_ms || !result.sum_lane_ms) return null;
  const factor = result.sum_lane_ms / result.wall_ms;
  return `${factor.toFixed(1)}× lane time / wall time`;
}

export default function RacePanel({
  result,
  originalSql,
  onApply,
  applied,
  onExport,
  busy,
  recorded,
}: {
  result: RaceResult;
  originalSql: string;
  onApply: (sql: string) => void;
  applied: boolean;
  onExport?: (sql: string) => void;
  busy?: boolean;
  recorded?: { date: string | null };
}) {
  const verified = result.status === "verified" && !!result.final_sql;
  if (verified && result.winning_lane == null && result.rounds.length === 0) {
    return (
      <section className="race-panel" aria-label="4-lane repair race">
        <p className="race-head good" role="status">
          <CheckCircle2 size={17} />
          <b>The query already reconciles. No model calls were needed.</b>
        </p>
        {onExport && (
          <button className="secondary" disabled={busy} onClick={() => onExport(result.final_sql!)}>
            <Download size={15} /> Export verified bundle
          </button>
        )}
      </section>
    );
  }
  const rounds = Array.from(new Set(result.rounds.map((r) => r.round))).sort((x, y) => x - y);
  const speed = speedup(result);
  const longest = Math.max(1, ...result.rounds.map(r => r.elapsed_ms));
  return (
    <section className="race-panel" aria-label="4-lane repair race">
      {recorded && (
        <p className="recorded-tag">
          <History size={14} /> Recorded replay — measured {recorded.date ?? "earlier"} on the
          bundled benchmark · no live calls
        </p>
      )}
      <p className={"race-head " + (verified ? "good" : "bad")} role="status">
        {verified ? <CheckCircle2 size={17} /> : <TriangleAlert size={17} />}
        <b>
          {verified
            ? `Lane ${result.winning_lane} wins · oracle-verified in round ${result.winning_round}`
            : `Race ${result.status.replace("_", " ")}`}
        </b>
        {!verified && result.note && <span className="race-note">{result.note}</span>}
      </p>
      <div className="race-stats">
        <span>
          <Timer size={14} /> Race duration <b>{fmtInt(result.wall_ms)} ms</b>
        </span>
        <span>
          Total lane time <b>{fmtInt(result.sum_lane_ms)} ms</b>
        </span>
        {speed && <span className="speed">{speed}</span>}
        {result.first_pass_ms != null && (
          <span>
            Winning response <b>{fmtInt(result.first_pass_ms)} ms</b>
          </span>
        )}
        {result.model && (
          <span>
            <ShieldCheck size={14} /> Winner model <b>{result.model}</b>
          </span>
        )}
      </div>
      {rounds.map((round) => (
        <div key={round} className="race-round">
          <h3>
            Round {round} <small>{round === 1 ? "single-shot candidates" : "counterexample feedback"}</small>
          </h3>
          <div className="race-lanes">
            {result.rounds
              .filter((r) => r.round === round)
              .sort((x, y) => x.lane - y.lane)
              .map((r) => {
                const status = laneStatus(r, result);
                return (
                  <article key={`${round}-${r.lane}`} className={"lane-card " + status.kind}>
                    <header>
                      <span className="lane-no">Lane {r.lane}</span>
                      <span className={"lane-status " + status.kind}>
                        {status.kind === "fail" ? <XCircle size={13} /> : <CheckCircle2 size={13} />}
                        {status.label}
                      </span>
                    </header>
                    <h4>{r.strategy}</h4>
                    <p className="lane-model" title={`requested ${r.requested_model}`}>
                      {r.served_model || r.model || r.requested_model}
                    </p>
                    <div className="lane-track" aria-hidden="true">
                      <div style={{ width: `${100 * r.elapsed_ms / longest}%` }} />
                    </div>
                    <p className="lane-meta">
                      <span>{fmtInt(r.elapsed_ms)} ms</span>
                      {r.passed ? (
                        <span className="ok">0 mismatches</span>
                      ) : r.error ? (
                        <span className="bad">{r.error === "invalid" ? "No candidate" : r.error}</span>
                      ) : (
                        <span className="bad">
                          {r.mismatch_count != null ? `${fmtInt(r.mismatch_count)} wrong` : "failed"}
                        </span>
                      )}
                    </p>
                    {r.failed_checks.length > 0 && (
                      <p className="lane-checks">{r.failed_checks.join(" · ")}</p>
                    )}
                    {r.sql && (
                      <details>
                        <summary>Candidate SQL</summary>
                        <pre>{r.sql}</pre>
                      </details>
                    )}
                  </article>
                );
              })}
          </div>
        </div>
      ))}
      {verified && result.final_sql && (
        <div className="winning-sql">
          <h3>
            Winning SQL <small>oracle-verified · lane {result.winning_lane}</small>
          </h3>
          <pre className="sql-diff" aria-label="Winning SQL diff">
            {diffLines(prettySql(originalSql), prettySql(result.final_sql)).map((line, i) => (
              <span key={i} className={"diff-" + line.type}>
                {line.type === "add" ? "+ " : line.type === "del" ? "- " : "  "}
                {line.text}
                {"\n"}
              </span>
            ))}
          </pre>
          <div className="apply-row">
            <button className="primary" disabled={applied || busy} onClick={() => onApply(result.final_sql!)}>
              {applied ? <CheckCircle2 size={15} /> : <Play size={15} />}
              {applied ? "Applied to editor" : "Apply verified SQL"}
            </button>
            {onExport && (
              <button className="secondary" disabled={busy} onClick={() => onExport(result.final_sql!)}>
                <Download size={15} /> Export verified bundle
              </button>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
