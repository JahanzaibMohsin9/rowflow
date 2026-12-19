// The synthetic sample: immediately interactive, no upload needed.
// Extracted unchanged in spirit from the starter workbench.

import { useState } from "react";
import {
  ArrowRight,
  CheckCircle2,
  ChevronRight,
  Code2,
  Database,
  Info,
  TriangleAlert,
  Upload,
} from "lucide-react";
import { fmt, fmtSigned } from "./format";

const labels = {
  joined: "Original join",
  distinct: "Distinct amounts",
  grouped: "Group by order",
} as const;
type Plan = keyof typeof labels;
type Amount = number | null;

type Order = {
  id: string;
  items: number;
  payments: number[];
  expected: Amount;
  results: Record<Plan, Amount>;
};

export type Sample = {
  currency: string;
  queries: Record<Plan, string>;
  orders: Order[];
};

export default function SampleView({
  data,
  onImport,
}: {
  data: Sample;
  onImport: () => void;
}) {
  const [plan, setPlan] = useState<Plan>("joined");
  const [selected, choose] = useState(data.orders[0].id);
  const row = data.orders.find((o) => o.id === selected)!;
  const source = data.orders.reduce((s, o) => s + (o.expected ?? 0), 0);
  const reported = data.orders.reduce((s, o) => s + (o.results[plan] ?? 0), 0);
  const wrong = data.orders.filter((o) => o.results[plan] !== o.expected).length;
  const warnings = data.orders.filter((o) => !o.items || !o.payments.length).length;
  const copies = plan === "joined" ? Math.max(row.items, 1) : 1;
  return (
    <main>
      <div className="intro">
        <div>
          <p className="eyebrow">Payment audit / 01</p>
          <h1>Order reconciliation</h1>
        </div>
        <div className="source">
          <Database size={16} /> Synthetic sample · {data.orders.length} orders
        </div>
      </div>
      <section className="callout" aria-label="Real data">
        <div>
          <strong>This sample uses five invented orders.</strong>
          <span>
            Import your own order, item and payment CSVs to reconcile a real
            report. Everything is processed locally.
          </span>
        </div>
        <button className="primary" onClick={onImport}>
          <Upload size={16} /> Use my CSVs
        </button>
      </section>
      <div className="plans" role="group" aria-label="SQL strategy">
        {(Object.keys(labels) as Plan[]).map((p) => (
          <button key={p} aria-pressed={p === plan} onClick={() => setPlan(p)}>
            {labels[p]}
          </button>
        ))}
      </div>
      <section className="totals" aria-live="polite">
        <div>
          <span>Source payments</span>
          <strong>{fmt(source)}</strong>
        </div>
        <div>
          <span>Reported payments</span>
          <strong>{fmt(reported)}</strong>
        </div>
        <div className={wrong ? "warning" : "ok"}>
          <span>
            {wrong ? <TriangleAlert size={16} /> : <CheckCircle2 size={16} />}
            {wrong ? "Difference" : "Amounts match"}
          </span>
          <strong>{fmtSigned(reported - source)}</strong>
        </div>
      </section>
      <div className="panels">
        <section className="panel">
          <div className="panel-title">
            <h2>Order ledger</h2>
            <small>{wrong} mismatched</small>
          </div>
          <div className="ledger">
            <div className="line legend">
              <span>Order</span>
              <span>Source</span>
              <span>Report</span>
              <span />
            </div>
            {data.orders.map((o) => (
              <button
                key={o.id}
                className="line"
                aria-pressed={selected === o.id}
                onClick={() => choose(o.id)}
              >
                <b>{o.id}</b>
                <span>{fmt(o.expected)}</span>
                <span className={o.expected !== o.results[plan] ? "bad" : ""}>
                  {fmt(o.results[plan])}
                </span>
                <ChevronRight size={16} />
              </button>
            ))}
          </div>
          <p className="foot">
            <Info size={16} />
            {warnings} orders need review for missing items or payments.
          </p>
        </section>
        <section className="panel trace" aria-live="polite">
          <div className="panel-title">
            <h2>Payment trace</h2>
            <small>{row.id}</small>
          </div>
          <p>
            {row.items} item rows · {row.payments.length} payment records
          </p>
          {row.payments.map((value, i) => {
            const count =
              plan === "distinct" && row.payments.indexOf(value) !== i ? 0 : copies;
            return (
              <div className="payment" key={i}>
                <span>
                  P{1 + i} · {fmt(value)}
                </span>
                <ArrowRight size={15} />
                <b className={count === 1 ? "" : "bad"}>
                  {count ? "× " + count : "Skipped"}
                </b>
              </div>
            );
          })}
          {!row.payments.length && (
            <p>There is no payment record. The amount stays unknown.</p>
          )}
          <div className="subtotal">
            <b>Order total</b>
            <strong>{fmt(row.results[plan])}</strong>
          </div>
          <p>
            {plan === "joined"
              ? "Each item matches every payment for this order. Unmatched orders stay in the report."
              : plan === "distinct"
                ? "Equal amounts count only once, even when they belong to separate payments."
                : "Each table is summarized by order before the join. Every payment contributes once."}
          </p>
        </section>
      </div>
      <details className="panel">
        <summary>
          <Code2 size={18} /> Inspect executed SQL <ChevronRight size={16} />
        </summary>
        <pre>{data.queries[plan]}</pre>
      </details>
    </main>
  );
}
