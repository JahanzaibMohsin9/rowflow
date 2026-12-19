// Three-slot CSV importer. Local processing only; detected column
// mappings are confirmed BEFORE any analysis runs.

import { useState } from "react";
import {
  ArrowLeft,
  CheckCircle2,
  FileSpreadsheet,
  Loader2,
  Play,
  SearchCheck,
  TriangleAlert,
} from "lucide-react";
import { ApiFailure, createRun, previewMapping, type ApiFailure as Failure } from "./api";
import type { RunCreated } from "./types";
import { fmtInt } from "./format";

type Slot = "orders" | "items" | "payments";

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

const MAX_MB = 25;
const MAX_ROWS = 250_000;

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
  onBack,
  onDiscard,
  onDone,
}: {
  onBack: () => void;
  onDiscard?: () => void;
  onDone: (run: RunCreated) => void;
}) {
  const [picked, setPicked] = useState<Partial<Record<Slot, File>>>({});
  const [mapping, setMapping] = useState<Record<string, Record<string, string>> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<null | "check" | "run">(null);
  const [drag, setDrag] = useState<Slot | null>(null);

  const ready = SLOTS.every((s) => picked[s.role]);

  function choose(role: Slot, file: File | undefined) {
    if (busy) return;
    if (file && (!/\.csv$/i.test(file.name) || file.size > MAX_MB * 1024 * 1024)) {
      setPicked((p) => ({ ...p, [role]: undefined }));
      setMapping(null);
      setError("Choose a CSV file up to " + MAX_MB + " MiB.");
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
    } catch (e) {
      setMapping(null);
      setError(describeError(e));
    } finally {
      setBusy(null);
    }
  }

  async function start() {
    if (!ready || !mapping) return;
    setBusy("run");
    setError(null);
    try {
      const run = await createRun(picked.orders!, picked.items!, picked.payments!);
      onDone(run);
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
          <p className="eyebrow">Local workspace</p>
          <h1>Import CSVs</h1>
        </div>
        <button className="ghost" disabled={!!busy} onClick={onBack}>
          <ArrowLeft size={16} /> Back to {onDiscard ? "analysis" : "sample"}
        </button>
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
                    {slot.fields.map((field) => (
                      <li key={field}>
                        {field} ← “{mapping[slot.role]?.[field]}”
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            );
          })}
        </div>
        <p className="foot">
          Three UTF-8 CSV files with headers, up to {MAX_MB} MiB and {fmtInt(MAX_ROWS)} rows
          each. Extra columns are ignored. Files never leave this machine.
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
              <CheckCircle2 size={18} />
              <span>
                Column mapping detected. Confirm the report definition:
                <b> One row per order · Sum of payment records · BRL</b>
              </span>
            </div>
            <div className="actions">
              <button className="primary" disabled={busy !== null} onClick={start}>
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
