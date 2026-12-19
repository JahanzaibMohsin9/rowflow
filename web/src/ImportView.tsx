// Three-slot CSV importer. Local processing only; detected column
// mappings (adjustable per field) and the report currency are confirmed
// BEFORE any analysis runs.

import { useState } from "react";
import {
  ArrowLeft,
  FlaskConical,
  CheckCircle2,
  FileSpreadsheet,
  Loader2,
  Play,
  SearchCheck,
  TriangleAlert,
} from "lucide-react";
import {
  ApiFailure,
  createBenchmarkRun,
  createRun,
  previewMapping,
  type ApiFailure as Failure,
} from "./api";
import { LOCAL_CONFIG, type AppConfig, type MappingIssue, type RunCreated } from "./types";
import { CURRENCIES, currencySymbol, fmtInt } from "./format";

type Slot = "orders" | "items" | "payments";
type Mapping = Record<string, Record<string, string | null>>;

// Every field mapped, and no column used twice within one file.
export function mappingProblem(mapping: Mapping): string | null {
  for (const slot of SLOTS) {
    const chosen = slot.fields.map((f) => mapping[slot.role]?.[f] ?? null);
    if (chosen.some((c) => !c)) return `Choose a column for every ${slot.title.toLowerCase()} field.`;
    if (new Set(chosen).size !== chosen.length)
      return `Two ${slot.title.toLowerCase()} fields use the same column.`;
  }
  return null;
}

const SLOTS: { role: Slot; title: string; hint: string; fields: string[] }[] = [
  {
    role: "orders",
    title: "Orders",
    hint: "one row per order, an order id column",
    fields: ["order_id"],
  },
  {
    role: "items",
    title: "Items",
    hint: "order id + item or line id per row",
    fields: ["order_id", "item_id"],
  },
  {
    role: "payments",
    title: "Payments",
    hint: "order id + payment id + amount per record",
    fields: ["order_id", "payment_id", "amount"],
  },
];


function describeError(error: unknown): string {
  if (error instanceof ApiFailure) {
    const b = (error as Failure).body;
    const where = [
      b.file ? `in the ${b.file} file` : "",
      b.row !== undefined ? `row ${b.row}` : "",
      b.column ? `column “${b.column}”` : b.field ? `field ${b.field}` : "",
      b.first_seen_row !== undefined ? `(first seen row ${b.first_seen_row})` : "",
    ]
      .filter(Boolean)
      .join(" ");
    const extra = b.expected?.length ? ` Expected one of: ${b.expected.join(", ")}.` : "";
    return `${b.message}${where ? ` — ${where}` : ""}.${extra}`;
  }
  return "The local API did not respond. Is it running on port 8000?";
}

export default function ImportView({
  config = LOCAL_CONFIG,
  onBack,
  onDiscard,
  onDone,
}: {
  config?: AppConfig;
  onBack: () => void;
  onDiscard?: () => void;
  onDone: (run: RunCreated) => void;
}) {
  const maxMb = Math.round((config.max_file_bytes / (1024 * 1024)) * 10) / 10;
  const [picked, setPicked] = useState<Partial<Record<Slot, File>>>({});
  const [mapping, setMapping] = useState<Mapping | null>(null);
  const [headers, setHeaders] = useState<Record<string, string[]>>({});
  const [issues, setIssues] = useState<MappingIssue[]>([]);
  const [currency, setCurrency] = useState<string>("BRL");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<null | "check" | "run" | "bench">(null);
  const [drag, setDrag] = useState<Slot | null>(null);

  const ready = SLOTS.every((s) => picked[s.role]);

  function choose(role: Slot, file: File | undefined) {
    if (busy) return;
    if (file && (!/\.csv$/i.test(file.name) || file.size > config.max_file_bytes)) {
      setPicked((p) => ({ ...p, [role]: undefined }));
      setMapping(null);
      setError("Choose a CSV file up to " + maxMb + " MiB.");
      return;
    }
    setPicked((p) => ({ ...p, [role]: file }));
    setMapping(null);
    setError(null);
  }

  async function check() {
    if (!ready) return;
    setBusy("check");
    setError(null);
    try {
      const result = await previewMapping(picked.orders!, picked.items!, picked.payments!);
      setMapping(result.mapping);
      setHeaders(result.headers);
      setIssues(result.issues);
    } catch (e) {
      setMapping(null);
      setError(describeError(e));
    } finally {
      setBusy(null);
    }
  }

  const problem = mapping ? mappingProblem(mapping) : null;

  function pick(role: Slot, field: string, column: string) {
    setMapping((m) => (m ? { ...m, [role]: { ...m[role], [field]: column || null } } : m));
  }

  async function start() {
    if (!ready || !mapping || problem) return;
    setBusy("run");
    setError(null);
    try {
      const run = await createRun(picked.orders!, picked.items!, picked.payments!, {
        mapping: mapping as Record<string, Record<string, string>>,
        currency,
      });
      onDone(run);
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(null);
    }
  }

  async function benchmark() {
    setBusy("bench");
    setError(null);
    try {
      onDone(await createBenchmarkRun());
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <main>
      <div className="intro">
        <div>
          <p className="eyebrow">{config.public_demo ? "Public demo" : "Local workspace"}</p>
          <h1>Import CSVs</h1>
        </div>
        <div className="intro-actions">
          <button className="secondary bench" disabled={!!busy} onClick={benchmark}>
            {busy === "bench" ? (
              <Loader2 className="spin" size={16} />
            ) : (
              <FlaskConical size={16} />
            )}
            {busy === "bench" ? "Generating 2,000 orders…" : "Try 2,000-order USD dataset"}
          </button>
          <button className="ghost" disabled={!!busy} onClick={onBack}>
            <ArrowLeft size={16} /> Back to {onDiscard ? "analysis" : "sample"}
          </button>
        </div>
      </div>
      {onDiscard && (
        <div className="notice">
          Starting a new analysis replaces the current run.
          <button className="ghost" disabled={!!busy} onClick={onDiscard}>
            Discard run and return to sample
          </button>
        </div>
      )}
      <section className="panel importer">
        <div className="slots">
          {SLOTS.map((slot) => {
            const file = picked[slot.role];
            return (
              <div
                className={drag === slot.role ? "slot over" : "slot"}
                key={slot.role}
                onDragOver={(e) => {
                  e.preventDefault();
                  if (!busy) setDrag(slot.role);
                }}
                onDragLeave={() => setDrag(null)}
                onDrop={(e) => {
                  e.preventDefault();
                  setDrag(null);
                  if (busy) return;
                  if (e.dataTransfer.files.length !== 1) {
                    setError("Drop one CSV in each slot.");
                    return;
                  }
                  choose(slot.role, e.dataTransfer.files[0]);
                }}
              >
                <span className="slot-title">{slot.title}</span>
                <input
                  disabled={!!busy}
                  type="file"
                  accept=".csv,text/csv"
                  id={`file-${slot.role}`}
                  onChange={(e) => choose(slot.role, e.target.files?.[0])}
                />
                <label htmlFor={`file-${slot.role}`} className={file ? "filled" : ""}>
                  <FileSpreadsheet size={18} />
                  {file ? (
                    <span>
                      <b>{file.name}</b>
                      <small>{fmtInt(Math.max(1, Math.round(file.size / 1024)))} KB</small>
                    </span>
                  ) : (
                    <span>
                      <b>Drop or choose {slot.title.toLowerCase()} CSV</b>
                      <small>{slot.hint}</small>
                    </span>
                  )}
                </label>
                {file && mapping && (
                  <ul className="mapped">
                    {slot.fields.map((field) => {
                      const issue = issues.find((i) => i.file === slot.role && i.field === field);
                      const value = mapping[slot.role]?.[field] ?? "";
                      return (
                        <li key={field} className={value ? "" : "unset"}>
                          <div className="map-row">
                            <span>{field} ←</span>
                            <select
                              aria-label={`${slot.title} ${field} column`}
                              disabled={busy !== null}
                              value={value}
                              onChange={(e) => pick(slot.role, field, e.target.value)}
                            >
                              <option value="">Choose column…</option>
                              {(headers[slot.role] ?? []).map((h) => (
                                <option key={h} value={h}>
                                  {h}
                                </option>
                              ))}
                            </select>
                          </div>
                          {issue && !value && (
                            <small>
                              {issue.problem === "ambiguous"
                                ? `Several columns match: ${issue.candidates.join(", ")}`
                                : "No matching column detected"}
                            </small>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>
            );
          })}
        </div>
        <p className="foot">
          Three UTF-8 CSV files with headers, up to {maxMb} MiB and{" "}
          {fmtInt(config.max_rows_per_table)} rows each. Extra columns are ignored.{" "}
          {config.public_demo
            ? "Public demo: files are processed in server memory, never stored, and expire after a few idle minutes."
            : "Files never leave this machine."}
        </p>
        {!mapping && (
          <div className="actions">
            <button className="primary" disabled={!ready || busy !== null} onClick={check}>
              {busy === "check" ? (
                <Loader2 className="spin" size={16} />
              ) : (
                <SearchCheck size={16} />
              )}
              {busy === "check" ? "Checking files…" : "Check files"}
            </button>
          </div>
        )}
        {mapping && (
          <div className="confirm">
            <div className="confirm-line">
              {problem ? <TriangleAlert size={18} /> : <CheckCircle2 size={18} />}
              <span>
                {problem ?? (issues.length ? "Columns chosen." : "Column mapping detected.")}{" "}
                Confirm the report definition:
                <b> One row per order · Sum of payment records · {currency}</b>
              </span>
            </div>
            <div className="actions">
              <label className="currency-pick">
                Currency
                <select
                  aria-label="Report currency"
                  disabled={busy !== null}
                  value={currency}
                  onChange={(e) => setCurrency(e.target.value)}
                >
                  {CURRENCIES.map((c) => (
                    <option key={c} value={c}>
                      {c} ({currencySymbol(c)})
                    </option>
                  ))}
                </select>
              </label>
              <button className="primary" disabled={busy !== null || !!problem} onClick={start}>
                {busy === "run" ? <Loader2 className="spin" size={16} /> : <Play size={16} />}
                {busy === "run" ? "Analyzing…" : "Start analysis"}
              </button>
            </div>
          </div>
        )}
        {busy === "run" && (
          <p role="status" className="import-loading">
            Reading files and comparing orders on this device. Large imports may take a few
            seconds.
          </p>
        )}
        {error && (
          <div className="import-error" role="alert">
            <TriangleAlert size={16} />
            <span>{error}</span>
            <button className="ghost" onClick={() => setError(null)}>
              Dismiss
            </button>
          </div>
        )}
      </section>
    </main>
  );
}
