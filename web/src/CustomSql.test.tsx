// @vitest-environment jsdom
// Upgrade 2: the "Test custom SQL" drawer.

import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "./api";
import RunView from "./RunView";
import type {
  CustomSqlResult,
  OrdersPage,
  RunCreated,
  SqlPreset,
  StrategyReport,
} from "./types";

vi.mock("./api", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  fetchOrders: vi.fn(),
  fetchTrace: vi.fn(),
  compareRun: vi.fn(),
  fetchSqlPresets: vi.fn(),
  checkSql: vi.fn(),
  repairSql: vi.fn(),
}));

// Recorded receipts as they would be shipped after a live benchmark run.
vi.mock("./recordedRepair.json", () => ({
  default: {
    generated_at: "2026-12-20T00:00:00Z",
    source: "recorded_replay",
    presets: {
      sum_distinct: {
        initial_mismatch_count: 1,
        repair: {
          status: "verified",
          note: "Verified locally against the independent oracle in round 1",
          final_sql: "SELECT recorded_fix FROM orders",
          rounds: [
            {
              round: 1,
              model: "accounts/fireworks/models/recorded-model",
              elapsed_ms: 812,
              passed: true,
              mismatch_count: 0,
              failed_checks: [],
              sql: "SELECT recorded_fix FROM orders",
              error: null,
            },
          ],
          total_elapsed_ms: 900,
          model: "accounts/fireworks/models/recorded-model",
        },
      },
    },
  },
}));

const { fetchOrders, fetchTrace, compareRun, fetchSqlPresets, checkSql, repairSql } =
  vi.mocked(api);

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
  {
    key: "inner_join",
    label: "INNER JOIN drops orders without items",
    why: "w1",
    sql: "SELECT 1 -- inner",
  },
  {
    key: "sum_distinct",
    label: "SUM(DISTINCT) drops equal payments",
    why: "Two payments collapse.",
    sql: "SELECT 2 -- distinct",
  },
];

const result: CustomSqlResult = {
  label: "Custom SQL",
  columns: ["order_id", "paid_cents", "payment_count"],
  elapsed_ms: 3.2,
  rows_returned: 5,
  totals: { source_cents: 70368, reported_cents: 46429, difference_cents: -23939 },
  checks: [
    {
      name: "order_set",
      label: "Result contains exactly the source orders",
      passed: true,
      mismatch_count: 0,
      sample_ids: [],
    },
    {
      name: "amount_per_order",
      label: "Payment amount per order matches the independent total",
      passed: false,
      mismatch_count: 1,
      sample_ids: ["00042"],
    },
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
    expect(within(drawer).getByText("Group by order").closest("p")?.textContent).toContain(
      "$703.68 · passes every check",
    ),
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

describe("counterexample-guided repair via Fireworks Nexus (opt-in)", () => {
  const verified = {
    status: "verified",
    note: "Verified locally against the independent oracle in round 2",
    final_sql: "SELECT fixed_sql FROM orders",
    rounds: [
      {
        round: 1,
        model: "accounts/fireworks/models/served-a",
        elapsed_ms: 640,
        passed: false,
        mismatch_count: 47,
        failed_checks: ["amount_per_order"],
        sql: "SELECT still_broken FROM orders",
        error: null,
      },
      {
        round: 2,
        model: "accounts/fireworks/models/served-a",
        elapsed_ms: 590,
        passed: true,
        mismatch_count: 0,
        failed_checks: [],
        sql: "SELECT fixed_sql FROM orders",
        error: null,
      },
    ],
    total_elapsed_ms: 1290,
    model: "accounts/fireworks/models/served-a",
  };

  it("requires consent, shows the round receipt and applies the verified SQL", async () => {
    repairSql.mockResolvedValue(verified);
    const drawer = await openDrawer();
    fireEvent.click(within(drawer).getByRole("button", { name: /SUM\(DISTINCT\)/ }));
    fireEvent.click(within(drawer).getByRole("button", { name: /Run check/ }));
    await within(drawer).findByText(/1 order wrong/);

    // No repair call until the box is ticked; the consent text states what is sent.
    const button = within(drawer).getByRole("button", { name: /Repair with Fireworks Nexus/ });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(within(drawer).getByText(/verbatim, including comments and literals/)).toBeTruthy();
    fireEvent.click(within(drawer).getByRole("checkbox", { name: /Send this SQL/ }));
    expect((button as HTMLButtonElement).disabled).toBe(false);
    expect(repairSql).not.toHaveBeenCalled();

    fireEvent.click(button);
    await waitFor(() =>
      expect(repairSql).toHaveBeenCalledWith("run-1", "SELECT 2 -- distinct", true),
    );
    // Receipt: chain 1 → 47 → 0, served model, latency, per-round outcome.
    expect(await within(drawer).findByText(/Repair verified in round 2/)).toBeTruthy();
    expect(within(drawer).getByText("1 → 47 → 0")).toBeTruthy();
    expect(within(drawer).getByText(/served-a · 1290 ms/)).toBeTruthy();
    expect(within(drawer).getByText(/47 wrong · amount_per_order/)).toBeTruthy();
    expect(within(drawer).getAllByText("pass · 0 mismatches").length).toBeGreaterThan(0);

    checkSql.mockResolvedValueOnce({
      ...result,
      passed: true,
      mismatch_total: 0,
      mismatches: [],
      totals: { source_cents: 70368, reported_cents: 70368, difference_cents: 0 },
    });
    // Apply verified SQL replaces the editor contents and rechecks it.
    fireEvent.click(within(drawer).getByRole("button", { name: /Apply verified SQL/ }));
    expect((within(drawer).getByLabelText("Custom SQL") as HTMLTextAreaElement).value).toBe(
      "SELECT fixed_sql FROM orders",
    );
    expect(
      await within(drawer).findByRole("button", { name: /Applied to editor/ }),
    ).toBeTruthy();
    expect(checkSql).toHaveBeenLastCalledWith("run-1", verified.final_sql);
    expect(within(drawer).getByText("1 → 0 mismatches")).toBeTruthy();
    const download = within(drawer).getByRole("link", { name: "Download Nexus SQL" });
    expect(decodeURIComponent(download.getAttribute("href")!.split(",")[1])).toBe(
      verified.final_sql,
    );
  });

  it("shows an honest degraded status and the recorded replay when no key is configured", async () => {
    repairSql.mockResolvedValue({
      status: "unavailable",
      note: "No Fireworks API key configured; the deterministic tester still works",
      final_sql: null,
      rounds: [],
      total_elapsed_ms: 0,
      model: null,
    });
    const drawer = await openDrawer();
    fireEvent.click(within(drawer).getByRole("button", { name: /SUM\(DISTINCT\)/ }));
    fireEvent.click(within(drawer).getByRole("button", { name: /Run check/ }));
    await within(drawer).findByText(/1 order wrong/);
    fireEvent.click(within(drawer).getByRole("checkbox", { name: /Send this SQL/ }));
    fireEvent.click(
      within(drawer).getByRole("button", { name: /Repair with Fireworks Nexus/ }),
    );

    expect(await within(drawer).findByText(/Repair advisor unavailable/)).toBeTruthy();
    expect(within(drawer).getByText(/No Fireworks API key configured/)).toBeTruthy();
    // Recorded receipt is clearly labelled as not a live call.
    expect(
      within(drawer).getByText(/Recorded replay — measured 2026-12-20T00:00:00Z/),
    ).toBeTruthy();
    expect(within(drawer).getByText(/recorded-model · 900 ms/)).toBeTruthy();
    fireEvent.click(
      within(drawer).getAllByRole("button", { name: /Load recorded SQL and recheck/ })[0],
    );
    expect((within(drawer).getByLabelText("Custom SQL") as HTMLTextAreaElement).value).toBe(
      "SELECT recorded_fix FROM orders",
    );
  });

  it("reports a refused repair request without crashing", async () => {
    repairSql.mockRejectedValueOnce(
      new api.ApiFailure(422, { error: "invalid_input", message: "consent is required" }),
    );
    const drawer = await openDrawer();
    fireEvent.click(within(drawer).getByRole("button", { name: /Run check/ }));
    await within(drawer).findByText(/1 order wrong/);
    fireEvent.click(within(drawer).getByRole("checkbox", { name: /Send this SQL/ }));
    fireEvent.click(
      within(drawer).getByRole("button", { name: /Repair with Fireworks Nexus/ }),
    );
    expect((await within(drawer).findByRole("alert")).textContent).toContain(
      "consent is required",
    );
  });
});

it("rechecks a recorded repair without consent or a live call and rejects a stale result", async () => {
  const drawer = await openDrawer();
  fireEvent.click(within(drawer).getByRole("button", { name: /SUM\(DISTINCT\)/ }));
  fireEvent.click(within(drawer).getByRole("button", { name: /Run check/ }));
  fireEvent.click(
    await within(drawer).findByRole("button", { name: /Replay recorded repair/ }),
  );
  expect(await within(drawer).findByText(/candidate failed on these orders/)).toBeTruthy();
  expect(checkSql).toHaveBeenLastCalledWith("run-1", "SELECT recorded_fix FROM orders");
  expect(within(drawer).queryByRole("link", { name: /Download/ })).toBeNull();
  expect(repairSql).not.toHaveBeenCalled();
});

it("limits initial evidence and pins by opaque key even with an empty ledger", async () => {
  const matches = Array.from({ length: 7 }, (_, i) => ({
    ...result.mismatches[0],
    order_id: "ID-" + i,
    order_key: "k-" + i,
  }));
  checkSql.mockResolvedValueOnce({ ...result, mismatch_total: 7, mismatches: matches });
  fetchTrace.mockRejectedValueOnce(new Error("fixture"));
  const drawer = await openDrawer();
  fireEvent.click(within(drawer).getByRole("button", { name: /Run check/ }));
  const more = await within(drawer).findByRole("button", { name: "Show 7 examples" });
  expect(within(drawer).getAllByRole("button", { name: /ID-/ })).toHaveLength(3);
  fireEvent.click(more);
  fireEvent.click(within(drawer).getByRole("button", { name: /ID-6/ }));
  await waitFor(() => expect(fetchTrace).toHaveBeenCalledWith("run-1", "k-6"));
});
