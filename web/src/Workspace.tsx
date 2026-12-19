import { useRef, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  ArrowRight,
  Check,
  CircleCheck,
  CodeXml,
  Copy,
  Database,
  FileSpreadsheet,
  GitMerge,
  GitPullRequest,
  Layers3,
  ListFilter,
  Search,
  Split,
  X,
} from "lucide-react";
import { fmtInt } from "./format";
import { useMoney } from "./currency";
import type { Cents, OrderSummary, StrategyKey } from "./types";

export const options = [
  { key: "naive_join", title: "Original join", icon: GitMerge },
  { key: "distinct_amounts", title: "Distinct amounts", icon: Split },
  { key: "group_children", title: "Group by order", icon: Layers3 },
] as const;

export function Overview({
  sample,
  benchmark,
  children,
  counts,
  strategy,
  onPlan,
  summaries,
  disabled,
}: {
  sample?: boolean;
  benchmark?: boolean;
  children?: ReactNode;
  counts: { orders: number; items: number; payments: number };
  strategy: StrategyKey;
  onPlan: (k: StrategyKey) => void;
  summaries?: Partial<Record<StrategyKey, string>>;
  disabled?: (key: StrategyKey) => boolean;
}) {
  return (
    <div className="intro">
      <div>
        <div className="row">
          <h1>Payment reconciliation</h1>
          {sample && (
            <span className="badge">
              <Database size={13} />
              Sample data
            </span>
          )}
        </div>
        <p className="meta">
          {sample
            ? "Synthetic dataset"
            : benchmark
              ? "Synthetic USD benchmark"
              : "Imported CSVs"}
          <i />
          {fmtInt(counts.orders)} orders
          <i />
          {fmtInt(counts.items)} items
          <i />
          {fmtInt(counts.payments)} payments
        </p>
      </div>
      {children && (
        <>
          <a className="secondary" href="#strategies">
            Explore built-in strategies <ArrowRight size={15} />
          </a>
          {children}
          <h2 className="trace-context" id="strategies">
            Built-in strategies
          </h2>
        </>
      )}
      <div className="strategy-wrap">
        <div className="plans" role="group" aria-label="SQL strategy">
          {options.map(({ key, title, icon: Icon }) => (
            <button
              key={key}
              disabled={disabled?.(key)}
              onClick={() => onPlan(key)}
              aria-pressed={strategy === key}
            >
              <Icon size={16} />
              <span>
                {title}
                {summaries && <small>{summaries[key] ?? "not compared"}</small>}
              </span>
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}

export function Totals({
  source,
  reported,
  diff,
  wrong,
  count,
  passed,
  blocked,
}: {
  source: Cents;
  reported: Cents;
  diff: Cents;
  wrong: number;
  count: number;
  passed: boolean;
  blocked?: boolean;
}) {
  const { fmt, fmtSigned } = useMoney();
  const delta = BigInt(diff),
    total = BigInt(source);
  const pct =
    total > 0n && delta !== 0n
      ? Number(((delta < 0n ? -delta : delta) * 1000n + total / 2n) / total) / 10
      : 0;
  return (
    <section
      className={
        String(reported).length >= 9 || String(source).length >= 9 ? "totals large" : "totals"
      }
      aria-live="polite"
      aria-label="Report totals"
    >
      <div>
        <span>
          <Database />
          Source payments
        </span>
        <strong>{fmt(source)}</strong>
      </div>
      <div>
        <span>
          <FileSpreadsheet />
          Reported total
        </span>
        <strong>{fmt(reported)}</strong>
      </div>
      <div className={blocked ? "" : passed ? "good" : delta === 0n ? "" : "bad"}>
        <span>
          {passed && !blocked ? <CircleCheck /> : <GitPullRequest />}
          {blocked ? "Difference" : passed ? "Reconciled on this input" : "Difference"}
        </span>
        <strong>
          {fmtSigned(diff)}
          {pct > 0 && pct < 10000 && (
            <em>
              {delta > 0n ? "↑" : "↓"} {pct.toFixed(1)}%
            </em>
          )}
        </strong>
      </div>
      <div className={wrong ? "bad" : ""}>
        <span>{wrong ? <AlertTriangle /> : <CircleCheck />}Mismatched orders</span>
        <strong>
          {fmtInt(wrong)} <small>/ {fmtInt(count)}</small>
        </strong>
      </div>
    </section>
  );
}

export function shortId(id: string) {
  return id.length > 15 ? id.slice(0, 8) + "…" + id.slice(-4) : id;
}

export function SqlButton({ sql }: { sql: string }) {
  const modal = useRef<HTMLDialogElement>(null);
  const [copy, setCopy] = useState("Copy SQL");
  return (
    <>
      <button className="secondary" onClick={() => modal.current?.showModal()}>
        <CodeXml size={16} />
        View SQL
      </button>
      <dialog
        ref={modal}
        className="sql"
        aria-label="Executed SQL"
        onClick={(e) => {
          if (e.target === modal.current) modal.current.close();
        }}
      >
        <article>
          <div className="row">
            <h2>Executed SQL</h2>
            <button
              className="secondary"
              onClick={async () => {
                try {
                  await navigator.clipboard.writeText(sql);
                  setCopy("Copied");
                } catch {
                  setCopy("Select SQL to copy");
                }
                setTimeout(() => setCopy("Copy SQL"), 2000);
              }}
            >
              {copy === "Copied" ? <Check size={14} /> : <Copy size={14} />}
              {copy}
            </button>
            <button
              className="icon"
              aria-label="Close SQL"
              onClick={() => modal.current?.close()}
            >
              <X size={18} />
            </button>
          </div>
          <pre>{sql}</pre>
        </article>
      </dialog>
    </>
  );
}

export const filters = [
  ["all", "All orders"],
  ["changed", "Changed"],
  ["equal_payments", "Equal payments"],
  ["missing", "Missing records"],
] as const;

export function Ledger({
  orders,
  selected,
  onSelect,
  filter,
  onFilter,
  search,
  onSearch,
  total,
  extra,
  loading,
  sql,
}: {
  orders: OrderSummary[];
  selected: string | null;
  onSelect: (id: string) => void;
  filter: string;
  onFilter: (value: string) => void;
  search: string;
  onSearch: (v: string) => void;
  total: number;
  extra?: ReactNode;
  loading?: boolean;
  sql: string;
}) {
  const { fmt, fmtSigned } = useMoney();
  return (
    <section className="panel evidence" aria-label="Evidence">
      <div className="ledger-head">
        <h2>
          Order ledger <small>{fmtInt(total)}</small>
        </h2>
        <label className="search">
          <Search size={15} />
          <input
            value={search}
            onChange={(e) => onSearch(e.target.value)}
            placeholder="Search order ID"
            aria-label="Search order ids"
          />
          {search && (
            <button aria-label="Clear search" onClick={() => onSearch("")}>
              <X size={14} />
            </button>
          )}
        </label>
        <label className="filter">
          <ListFilter size={16} />
          <select
            aria-label="Evidence filter"
            title="Filter orders"
            value={filter}
            onChange={(e) => onFilter(e.target.value)}
          >
            {filters.map(([k, label]) => (
              <option key={k} value={k}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <SqlButton sql={sql} />
      </div>
      <div className="ledger" aria-busy={loading}>
        <div className="line legend wide">
          <span>Order ID</span>
          <span>Items</span>
          <span>Payments</span>
          <span>Source</span>
          <span>Reported</span>
          <span>Difference</span>
          <span>Status</span>
          <span />
        </div>
        {orders.map((o) => {
          const missing = !o.items || o.missing_payments;
          return (
            <button
              key={o.key}
              className="line wide"
              aria-pressed={selected === o.key}
              onClick={() => onSelect(o.key)}
            >
              <b data-label="Order ID" title={o.order_id}>
                {shortId(o.order_id)}
              </b>
              <span data-label="Items">{fmtInt(o.items)}</span>
              <span data-label="Payments">{fmtInt(o.payments)}</span>
              <span data-label="Source">{fmt(o.source_cents)}</span>
              <span data-label="Reported">{fmt(o.reported_cents)}</span>
              <span data-label="Difference" className={o.changed ? "bad" : ""}>
                {fmtSigned(o.difference_cents)}
              </span>
              <span className="state">
                <span className={o.changed ? "mismatch" : missing ? "missing" : "match"}>
                  <i />
                  {o.changed ? "Mismatch" : missing ? "Review" : "Matched"}
                </span>
              </span>
              <ArrowRight size={15} />
            </button>
          );
        })}
        {orders.length === 0 && (
          <p className="empty">
            {loading
              ? "Loading orders…"
              : "No matching orders. Try a different filter or search."}
          </p>
        )}
      </div>
      {extra}
    </section>
  );
}
