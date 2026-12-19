import { useState } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";
import PaymentFlow from "./PaymentFlow";
import { CurrencyContext } from "./currency";
import { Overview, Ledger, Totals } from "./Workspace";
import type { StrategyKey, TracePlan } from "./types";

const plans = {
  naive_join: "joined",
  distinct_amounts: "distinct",
  group_children: "grouped",
} as const;
type Order = {
  id: string;
  items: number;
  payments: number[];
  expected: number | null;
  results: Record<"joined" | "distinct" | "grouped", number | null>;
};
export type Sample = { currency: string; queries: Record<string, string>; orders: Order[] };

export default function SampleView({ data }: { data: Sample }) {
  const [strategy, setStrategy] = useState<StrategyKey>("naive_join");
  const [id, setId] = useState(data.orders[0].id);
  const [filter, setFilter] = useState("all");
  const [search, setSearch] = useState("");
  const plan = plans[strategy];
  const orders = data.orders.map((o) => {
    const reported = o.results[plan];
    return {
      key: o.id,
      order_id: o.id,
      items: o.items,
      payments: o.payments.length,
      distinct_amounts: new Set(o.payments).size,
      source_cents: o.expected,
      reported_cents: reported,
      difference_cents: reported === null || o.expected === null ? null : reported - o.expected,
      equal_amounts: new Set(o.payments).size < o.payments.length,
      missing_payments: o.expected === null,
      changed: reported !== o.expected,
    };
  });
  const visible = orders.filter(
    (o) =>
      o.key.toLowerCase().includes(search.trim().toLowerCase()) &&
      (filter === "all" ||
        (filter === "changed" && o.changed) ||
        (filter === "missing" && (!o.items || o.missing_payments)) ||
        (filter === "equal_payments" && o.equal_amounts)),
  );
  const source = orders.reduce((s, o) => s + (o.source_cents ?? 0), 0);
  const reported = orders.reduce((s, o) => s + (o.reported_cents ?? 0), 0);
  const wrong = orders.filter((o) => o.changed).length;
  const index = orders.findIndex((o) => o.key === id);
  const row = data.orders[index];
  const trace: TracePlan = {
    strategy,
    label: plan,
    reported_cents: row.results[plan],
    why: "",
    payment_copies: row.payments.map((cents, i) => ({
      payment_id: String(i + 1),
      cents,
      copies:
        plan === "joined"
          ? Math.max(1, row.items)
          : plan === "distinct" && row.payments.indexOf(cents) !== i
            ? 0
            : 1,
    })),
  };
  function select(key: string) {
    setId(key);
    document.querySelector(".intro")?.scrollIntoView?.({ block: "start" });
  }
  return (
    <CurrencyContext.Provider value={data.currency}>
    <main className="limit">
      <Overview
        sample
        strategy={strategy}
        onPlan={setStrategy}
        counts={{
          orders: orders.length,
          items: orders.reduce((s, o) => s + o.items, 0),
          payments: orders.reduce((s, o) => s + o.payments, 0),
        }}
      />
      <Totals
        source={source}
        reported={reported}
        diff={reported - source}
        wrong={wrong}
        count={orders.length}
        passed={wrong === 0}
      />
      <PaymentFlow
        key={id}
        order={id}
        items={Array.from({ length: row.items }, (_, i) => String(i + 1))}
        plan={trace}
        payments={trace.payment_copies}
        source={row.expected === null ? null : BigInt(row.expected)}
      >
        <div className="stepper">
          <button
            aria-label="Previous order"
            onClick={() => setId(orders[(index + orders.length - 1) % orders.length].key)}
          >
            <ChevronLeft size={16} />
          </button>
          {index + 1} / {orders.length}
          <button
            aria-label="Next order"
            onClick={() => setId(orders[(index + 1) % orders.length].key)}
          >
            <ChevronRight size={16} />
          </button>
        </div>
      </PaymentFlow>
      <Ledger
        orders={visible}
        total={visible.length}
        selected={id}
        onSelect={select}
        filter={filter}
        onFilter={setFilter}
        search={search}
        onSearch={setSearch}
        sql={data.queries[plan]}
      />
    </main>
    </CurrencyContext.Provider>
  );
}
