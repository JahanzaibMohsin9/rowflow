import { useState, type ReactNode } from "react";
import {
  ArrowDown,
  CircleCheck,
  CircleMinus,
  Copy,
  CreditCard,
  GitFork,
  Info,
  Layers,
  RotateCcw,
  Sigma,
  X,
  Zap,
} from "lucide-react";
import type { OrderTrace, TracePlan } from "./types";
import { fmtInt } from "./format";
import { useMoney } from "./currency";
import { shortId } from "./Workspace";

type Payment = TracePlan["payment_copies"][number];
type Lane = { source: number; label: string; copies: number; extra: boolean; amount: bigint };
function lanesFor(payments: Payment[], items: string[], joined: boolean) {
  const lanes: Lane[] = [];
  const limit = Math.floor(4 / payments.length);
  payments.forEach((payment, source) => {
    const count = Math.min(limit, Math.max(1, payment.copies));
    for (let i = 0; i < count; i++) {
      // Collapse only the tail when a single payment would fill the whole diagram.
      const copies = i === count - 1 ? payment.copies - i : 1;
      lanes.push({
        source,
        copies,
        amount: BigInt(payment.cents) * BigInt(copies),
        extra: i > 0 || copies > 1,
        label:
          copies === 0
            ? "Skipped"
            : copies > 1
              ? fmtInt(copies) + " rows"
              : joined && items.length
                ? "Item " + items[i]
                : "Counted",
      });
    }
  });
  return lanes;
}

function Wires({
  rows,
  sources,
  right,
  focus,
}: {
  rows: Lane[];
  sources: number;
  right?: boolean;
  focus: number | null;
}) {
  return (
    <svg
      aria-hidden="true"
      className={"wires" + (right ? " right" : "")}
      viewBox="0 0 100 100"
      preserveAspectRatio="none"
    >
      {rows.map((r, i) => {
        const mid = ((i + 0.5) * 100) / rows.length;
        const start = right ? mid : ((r.source + 0.5) * 100) / sources;
        const end = right ? 50 : mid;
        const d = "M0 " + start + " C48 " + start + " 52 " + end + " 100 " + end;
        return (
          <g
            key={i}
            className={
              (r.copies === 0 ? "lost" : r.extra ? "extra" : "normal") +
              (focus !== null && focus !== r.source ? " dim" : "")
            }
          >
            <path vectorEffect="non-scaling-stroke" d={d} className="halo" />
            <path vectorEffect="non-scaling-stroke" d={d} className="wire" />
            {r.copies !== 0 && (
              <path
                vectorEffect="non-scaling-stroke"
                pathLength="100"
                d={d}
                className="spark"
              />
            )}
          </g>
        );
      })}
    </svg>
  );
}

export default function PaymentFlow({
  order,
  items,
  payments,
  plan,
  source,
  details,
  onUnpin,
  children,
}: {
  order: string;
  items: string[];
  payments: Payment[];
  plan: TracePlan;
  source: bigint | null;
  details?: OrderTrace;
  onUnpin?: () => void;
  children?: ReactNode;
}) {
  const { fmt, formatCents } = useMoney();
  const [replay, setReplay] = useState(0);
  const [hover, setHover] = useState<number | null>(null);
  const [locked, setLocked] = useState<number | null>(null);
  const active = locked ?? hover;
  const [copied, setCopied] = useState(false);
  const [offset, setOffset] = useState(0);
  const selected = payments.slice(offset, offset + 4);
  const joined = plan.strategy === "naive_join";
  const lanes = lanesFor(selected, items, joined);
  const delta =
    source === null || plan.reported_cents === null
      ? null
      : BigInt(plan.reported_cents) - source;
  const count = payments.reduce((n, p) => n + p.copies, 0);
  const problem = count !== payments.length;
  const status =
    delta === null
      ? "Missing payment"
      : delta > 0n
        ? "Overstated"
        : delta < 0n
          ? "Understated"
          : problem
            ? "Count mismatch"
            : "Matched";
  const description = !payments.length
    ? "This order has no payment records. Missing amounts stay null."
    : problem && joined
      ? fmtInt(payments.length) +
        " " +
        (payments.length === 1 ? "payment matches " : "payments each match ") +
        fmtInt(items.length) +
        " items. The join counts " +
        fmtInt(count) +
        " payment rows."
      : problem
        ? "Distinct amounts drops separate payments of the same value. Skipped IDs illustrate one possible ordering."
        : plan.strategy === "group_children"
          ? "Payments are summed before the join. Each record contributes exactly once."
          : plan.strategy === "distinct_amounts"
            ? "Every payment has a different value on this order. Distinct amounts keeps them all."
            : items.length
              ? "Each payment matches one item. The join preserves this order’s total."
              : "No items matched. The left join preserves each payment.";
  return (
    <section className="flow" aria-label="Pinned order trace">
      <div className="flow-head">
        <GitFork size={19} />
        <h2 title={order}>
          Order trace <span>{shortId(order)}</span>
        </h2>
        {details && (
          <button
            aria-label="Copy order id"
            className="icon"
            onClick={async () => {
              try {
                await navigator.clipboard.writeText(order);
                setCopied(true);
                setTimeout(() => setCopied(false), 1400);
              } catch {
                setCopied(false);
              }
            }}
          >
            {copied ? <CircleCheck size={15} /> : <Copy size={15} />}
          </button>
        )}
        <div className="flow-actions">
          {children}
          {!!payments.length && (
            <button
              onClick={() => {
                setLocked(null);
                setHover(null);
                setReplay((v) => v + 1);
              }}
              aria-label="Replay flow"
            >
              <RotateCcw size={15} /> Replay
            </button>
          )}
          {onUnpin && (
            <button onClick={onUnpin} aria-label="Unpin order" className="icon">
              <X size={16} />
            </button>
          )}
        </div>
      </div>
      {!payments.length ? (
        <div className="empty-flow">
          <CircleMinus />
          No payments for this order
        </div>
      ) : (
        <div
          className={replay ? "diagram playing" : "diagram"}
          key={order + plan.strategy + ":" + offset}
        >
          <div className="stage left-stage">
            <div className="stage-name">
              Source payments <span>{fmtInt(payments.length)}</span>
            </div>
            <div className="nodes">
              {selected.map((p, i) => (
                <button
                  key={p.payment_id}
                  title={"Payment " + p.payment_id}
                  aria-label={
                    "Payment " +
                    p.payment_id +
                    " · " +
                    fmt(p.cents) +
                    " counted " +
                    p.copies +
                    " times"
                  }
                  className={"node origin" + (active !== null && active !== i ? " dim" : "")}
                  aria-pressed={locked === i}
                  onMouseEnter={() => setHover(i)}
                  onMouseLeave={() => setHover(null)}
                  onFocus={() => setHover(i)}
                  onBlur={() => setHover(null)}
                  onClick={() => setLocked(locked === i ? null : i)}
                >
                  <CreditCard size={17} />
                  <span>P{offset + i + 1}</span>
                  <b>{fmt(p.cents)}</b>
                </button>
              ))}
            </div>
          </div>
          <div className="wire-space" key={"in" + replay}>
            <Wires rows={lanes} sources={selected.length} focus={active} />
          </div>
          <div className="stage">
            <div className="stage-name">
              {joined
                ? "Joined rows"
                : plan.strategy === "group_children"
                  ? "Payments counted"
                  : "Distinct values"}{" "}
              <span>{fmtInt(count)}</span>
            </div>
            <div className="nodes">
              {lanes.map((r, i) => (
                <div
                  key={i}
                  className={
                    "node middle " +
                    (!r.copies ? "lost" : r.extra ? "extra" : "normal") +
                    (active !== null && active !== r.source ? " dim" : "")
                  }
                >
                  <span>P{offset + r.source + 1}</span>
                  <small title={r.label}>{r.label}</small>
                  {r.extra ? (
                    <Copy size={13} aria-label="Repeated" />
                  ) : !r.copies ? (
                    <CircleMinus size={13} />
                  ) : null}
                  <b>{fmt(r.copies ? r.amount.toString() : selected[r.source].cents)}</b>
                </div>
              ))}
            </div>
          </div>
          <div className="wire-space" key={"out" + replay}>
            <Wires rows={lanes} sources={selected.length} right focus={active} />
          </div>
          <div className="stage right-stage">
            <div className="stage-name">Order total</div>
            <div key={"sum" + replay} className={"result" + (problem ? " error" : "")}>
              <div>
                <Sigma size={16} /> Reported
              </div>
              <strong>{fmt(plan.reported_cents)}</strong>
              <p>
                Source <b>{source === null ? "Missing" : formatCents(source)}</b>
              </p>
              <span>
                {problem ? <Zap size={13} /> : <CircleCheck size={13} />}
                {status}
                {delta !== null && delta !== 0n
                  ? " by " + formatCents(delta < 0n ? -delta : delta)
                  : ""}
              </span>
            </div>
          </div>
        </div>
      )}
      <div className="flow-foot">
        <Info size={15} />
        <p>{description}</p>
        {payments.length > 4 && (
          <div className="pages">
            <button
              disabled={!offset}
              onClick={() => {
                setLocked(null);
                setOffset(offset - 4);
              }}
            >
              Prev
            </button>
            {offset + 1}–{offset + selected.length} of {fmtInt(payments.length)}
            <button
              disabled={offset + 4 >= payments.length}
              onClick={() => {
                setLocked(null);
                setOffset(offset + 4);
              }}
            >
              Next
            </button>
          </div>
        )}
        {details && (
          <details className="source-info">
            <summary>
              <Layers size={14} />
              Source rows <ArrowDown size={13} />
            </summary>
            <div>
              <b>Order {order}</b> · orders.csv row {details.source.orders_csv_row}
              <p>
                Items ·{" "}
                {items
                  .slice(0, 100)
                  .map((id, i) => id + " (row " + details.source.item_csv_rows[i] + ")")
                  .join(", ") || "none"}
                {items.length > 100 ? " · first 100 shown" : ""}
              </p>
              {payments.length > 4 && (
                <p className="source-page">
                  Payments {offset + 1}–{offset + selected.length} of {fmtInt(payments.length)}{" "}
                  (current page) · use Prev / Next to list the rest
                </p>
              )}
              {selected.map((p, i) => (
                <p key={i}>
                  P{offset + i + 1} · ID {p.payment_id} · payments.csv row{" "}
                  {details.source.payment_csv_rows[offset + i]} · {fmt(p.cents)} ·{" "}
                  {fmtInt(p.copies)} contributions
                </p>
              ))}
              <p>
                Original item × payment pairs · {fmtInt(details.join.pair_count)}
                {details.join.truncated ? " (first 400 shown)" : ""}
              </p>
              <p>
                {details.join.pairs
                  .map((pair) => (pair.item_id ?? "∅") + " × " + (pair.payment_id ?? "∅"))
                  .join(", ")}
              </p>
              {details.plans.map((p) => (
                <p key={p.strategy}>
                  {p.label} · {fmt(p.reported_cents)}
                </p>
              ))}
            </div>
          </details>
        )}
      </div>
    </section>
  );
}
