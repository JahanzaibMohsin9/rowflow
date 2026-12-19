// @vitest-environment jsdom
// Upgrade 2: the "Test custom SQL" drawer.

import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import * as api from "./api";
import RunView from "./RunView";
import type { CustomSqlResult, OrdersPage, RunCreated, SqlPreset, StrategyReport } from "./types";

vi.mock("./api", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  fetchOrders: vi.fn(),
  fetchTrace: vi.fn(),
  compareRun: vi.fn(),
  fetchSqlPresets: vi.fn(),
  checkSql: vi.fn(),
}));

const { fetchOrders, fetchTrace, compareRun, fetchSqlPresets, checkSql } = vi.mocked(api);

const baseline: StrategyReport = {
  strategy: "naive_join",
  label: "Original join",
  provenance: "built_in",
  sql: "-- naive",
  elapsed_ms: 5,
  totals: { reported_cents: 136046, difference_cents: 65678, orders_reported: 5 },
  checks: [],
  passed: false,
};

const run: RunCreated = {
  run_id: "run-1",
  metric: "payments_per_order",
  currency: "USD",
  mapping: {},
  counts: { orders: 5, items: 7, payments: 6, estimated_joined_rows: 11 },
  source: {
    payment_records: 6,
    payment_cents: 70368,
    orders_without_items: 1,
    orders_without_payments: 1,
    orders_with_equal_payment_amounts: 1,
  },
  warnings: [],
  blocked: null,
  baseline,
  strategies: [],
};

const empty: OrdersPage = {
  strategy: "naive_join",
  filter: "changed",
  search: null,
  total: 0,
  mismatch_count: 0,
  next_cursor: null,
  orders: [],
};

const presets: SqlPreset[] = [
  { key: "inner_join", label: "INNER JOIN drops orders without items", why: "w1", sql: "SELECT 1 -- inner" },
  { key: "sum_distinct", label: "SUM(DISTINCT) drops equal payments", why: "Two payments collapse.", sql: "SELECT 2 -- distinct" },
];

const result: CustomSqlResult = {
  label: "Custom SQL",
  columns: ["order_id", "paid_cents", "payment_count"],
  elapsed_ms: 3.2,
  rows_returned: 5,
  totals: { source_cents: 70368, reported_cents: 46429, difference_cents: -23939 },
  checks: [
    { name: "order_set", label: "Result contains exactly the source orders", passed: true, mismatch_count: 0, sample_ids: [] },
    { name: "amount_per_order", label: "Payment amount per order matches the independent total", passed: false, mismatch_count: 1, sample_ids: ["00042"] },
  ],
  passed: false,
  mismatch_total: 1,
  mismatches: [
    {
      order_id: "00042",
      source_cents: 47878,
      reported_cents: 23939,
      difference_cents: -23939,
      reason: "payment total differs from the source records",
    },
  ],
};

beforeEach(() => {
  vi.clearAllMocks();
  fetchOrders.mockResolvedValue(empty);
  fetchSqlPresets.mockResolvedValue(presets);
  checkSql.mockResolvedValue(result);
  compareRun.mockResolvedValue({
    advisory: null,
    results: [
      {
        ...baseline,
        strategy: "group_children",
        label: "Group by order",
        totals: { reported_cents: 70368, difference_cents: 0, orders_reported: 5 },
        passed: true,
      },
    ],
  });
});

afterEach(cleanup);

async function openDrawer() {
  render(<RunView run={run} onReset={() => undefined} />);
  fireEvent.click(screen.getByRole("button", { name: /Test custom SQL/ }));
  const drawer = await screen.findByRole("region", { name: "Test custom SQL" });
  await within(drawer).findByRole("button", { name: /SUM\(DISTINCT\)/ });
  return drawer;
}

it("runs a broken preset and names the wrong order and its drift, locally", async () => {
  const drawer = await openDrawer();
  // The first preset is loaded into the editor.
  expect((within(drawer).getByLabelText("Custom SQL") as HTMLTextAreaElement).value).toBe(
    "SELECT 1 -- inner",
  );

  fireEvent.click(within(drawer).getByRole("button", { name: /SUM\(DISTINCT\)/ }));
  expect(within(drawer).getByText("Two payments collapse.")).toBeTruthy();
  fireEvent.click(within(drawer).getByRole("button", { name: /Run check/ }));

  await waitFor(() => expect(checkSql).toHaveBeenCalledWith("run-1", "SELECT 2 -- distinct"));
  expect(await within(drawer).findByText(/1 order wrong · drift -\$239\.39/)).toBeTruthy();
  const row = within(drawer).getByRole("button", { name: /00042/ });
  expect(within(row).getByText("$478.78")).toBeTruthy();
  expect(within(row).getByText("$239.39")).toBeTruthy();
  expect(within(row).getByText("-$239.39")).toBeTruthy();
  await waitFor(() =>
    expect(
      within(drawer).getByText("Group by order").closest("p")?.textContent,
    ).toContain("$703.68 · passes every check"),
  );
  // The comparison plan is computed locally — never an advisor request.
  expect(compareRun).toHaveBeenCalledTimes(1);
  expect(compareRun).toHaveBeenCalledWith("run-1", ["group_children"], false);
  expect(fetchTrace).not.toHaveBeenCalled();
});

it("lets the user edit SQL and shows a refusal from the sandbox", async () => {
  checkSql.mockRejectedValueOnce(
    new api.ApiFailure(422, {
      error: "invalid_input",
      message: "keyword not allowed in a read-only check: DROP",
    }),
  );
  const drawer = await openDrawer();
  const editor = within(drawer).getByLabelText("Custom SQL");
  fireEvent.change(editor, { target: { value: "DROP TABLE orders" } });
  fireEvent.click(within(drawer).getByRole("button", { name: /Run check/ }));
  expect(await within(drawer).findByRole("alert")).toBeTruthy();
  expect(within(drawer).getByRole("alert").textContent).toContain("DROP");
  expect(checkSql).toHaveBeenCalledWith("run-1", "DROP TABLE orders");
});

it("finds a wrong order in the ledger with one click", async () => {
  const drawer = await openDrawer();
  fireEvent.click(within(drawer).getByRole("button", { name: /Run check/ }));
  fireEvent.click(await within(drawer).findByRole("button", { name: /00042/ }));
  expect((screen.getByLabelText("Search order ids") as HTMLInputElement).value).toBe("00042");
  expect((screen.getByLabelText("Evidence filter") as HTMLSelectElement).value).toBe("all");
});

it("is unavailable when the run is blocked by orphan rows", () => {
  render(<RunView run={{ ...run, blocked: "orphan_children" }} onReset={() => undefined} />);
  expect(
    (screen.getByRole("button", { name: /Test custom SQL/ }) as HTMLButtonElement).disabled,
  ).toBe(true);
});
