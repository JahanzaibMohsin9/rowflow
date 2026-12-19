// @vitest-environment jsdom
// Regression tests for the pre-push review findings:
// 1. selecting an uncomputed strategy must keep the controls mounted and
//    compute the plan locally on demand (no paid request);
// 3. a pinned order trace must survive strategy switches and reordering.

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "./api";
import RunView from "./RunView";
import type { OrderTrace, OrdersPage, RunCreated, StrategyReport } from "./types";

vi.mock("./api", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  fetchOrders: vi.fn(),
  fetchTrace: vi.fn(),
  compareRun: vi.fn(),
  deleteRun: vi.fn(),
}));

const { fetchOrders, fetchTrace, compareRun } = vi.mocked(api);

const check = (name: string, passed = true) => ({
  name,
  label: name,
  passed,
  mismatch_count: passed ? 0 : 2,
  sample_ids: passed ? [] : ["00042", "A-103"],
});

const LABELS: Record<string, string> = {
  naive_join: "Original join",
  distinct_amounts: "Distinct amounts",
  group_children: "Group by order",
};

const report = (key: string, passed = true, diff = 0): StrategyReport => ({
  strategy: key as StrategyReport["strategy"],
  label: LABELS[key],
  provenance: "built_in",
  sql: `-- ${key}`,
  elapsed_ms: 5,
  totals: {
    reported_cents: 70368 + diff,
    difference_cents: diff,
    orders_reported: 5,
  },
  checks: [check("amount_per_order", passed)],
  passed,
});

const run: RunCreated = {
  run_id: "run-1",
  metric: "payments_per_order",
  currency: "BRL",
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
  baseline: report("naive_join", false, 65678),
  strategies: [
    { key: "naive_join", label: LABELS.naive_join, why: "why" },
    { key: "distinct_amounts", label: LABELS.distinct_amounts, why: "why" },
    { key: "group_children", label: LABELS.group_children, why: "why" },
  ],
};

const page: OrdersPage = {
  strategy: "naive_join",
  filter: "changed",
  search: null,
  total: 1,
  mismatch_count: 1,
  next_cursor: null,
  orders: [
    {
      key: "k-00042",
      order_id: "00042",
      items: 2,
      payments: 2,
      distinct_amounts: 1,
      source_cents: 47878,
      reported_cents: 95756,
      difference_cents: 47878,
      equal_amounts: true,
      missing_payments: false,
      changed: true,
    },
  ],
};

const trace: OrderTrace = {
  key: "k-00042",
  order_id: "00042",
  source: {
    orders_csv_row: 1,
    item_csv_rows: [1, 2],
    payment_csv_rows: [1, 2],
    item_ids: ["1", "2"],
    payments: [
      { payment_id: "1", cents: 23939 },
      { payment_id: "2", cents: 23939 },
    ],
    paid_cents: 47878,
  },
  join: {
    pair_count: 4,
    pairs: [
      { item_id: "1", payment_id: "1" },
      { item_id: "1", payment_id: "2" },
      { item_id: "2", payment_id: "1" },
      { item_id: "2", payment_id: "2" },
    ],
    truncated: false,
  },
  plans: [
    {
      strategy: "naive_join",
      label: "Original join",
      reported_cents: 95756,
      why: "Each payment repeats for each item.",
      payment_copies: [
        { payment_id: "1", cents: 23939, copies: 2 },
        { payment_id: "2", cents: 23939, copies: 2 },
      ],
    },
    {
      strategy: "distinct_amounts",
      label: "Distinct amounts",
      reported_cents: 23939,
      why: "Equal amounts collapse.",
      payment_copies: [
        { payment_id: "1", cents: 23939, copies: 1 },
        { payment_id: "2", cents: 23939, copies: 0 },
      ],
    },
    {
      strategy: "group_children",
      label: "Group by order",
      reported_cents: 47878,
      why: "Each child summarized by order.",
      payment_copies: [
        { payment_id: "1", cents: 23939, copies: 1 },
        { payment_id: "2", cents: 23939, copies: 1 },
      ],
    },
  ],
};

beforeEach(() => {
  vi.clearAllMocks();
  fetchOrders.mockResolvedValue(page);
  fetchTrace.mockResolvedValue(trace);
});

afterEach(cleanup);

describe("strategy selection before comparison (review finding 1)", () => {
  it("keeps controls mounted and computes the plan locally on demand", async () => {
    compareRun.mockResolvedValue({
      results: [report("group_children", true, 0)],
      advisory: null,
    });
    render(<RunView run={run} onReset={() => undefined} />);

    // Before comparing, the baseline is visible and the tabs are mounted.
    expect(screen.getByRole("group", { name: "SQL strategy" })).toBeTruthy();
    expect(screen.getAllByText("not compared").length).toBe(2);

    // Click an uncomputed strategy directly after import.
    fireEvent.click(screen.getByRole("button", { name: /Group by order/ }));

    // Controls never unmount; the on-demand compute is a local call.
    expect(screen.getByRole("group", { name: "SQL strategy" })).toBeTruthy();
    await waitFor(() =>
      expect(compareRun).toHaveBeenCalledWith("run-1", ["group_children"], false)
    );

    // Once it resolves, the reconciled result appears.
    await waitFor(() =>
      expect(screen.getByText("Reconciled on this input")).toBeTruthy()
    );
  });

  it("keeps a retry path and the previous result when the compute fails", async () => {
    compareRun.mockRejectedValueOnce(new Error("boom"));
    compareRun.mockResolvedValue({
      results: [report("distinct_amounts", false, -23939)],
      advisory: null,
    });
    render(<RunView run={run} onReset={() => undefined} />);

    fireEvent.click(screen.getByRole("button", { name: /Distinct amounts/ }));
    await waitFor(() => expect(screen.getByText(/Retry/)).toBeTruthy());
    // The strategy bar is still mounted with its tabs.
    expect(screen.getByRole("group", { name: "SQL strategy" })).toBeTruthy();

    fireEvent.click(screen.getByText(/Retry/));
    await waitFor(() =>
      expect(screen.getAllByText("-R$ 239.39").length).toBeGreaterThan(0)
    );
    expect(compareRun).toHaveBeenCalledTimes(2);
  });
});

describe("pinned trace survives strategy changes (review finding 3)", () => {
  it("keeps the selected order and its totals visible on every strategy", async () => {
    compareRun.mockResolvedValue({
      results: [report("group_children", true, 0)],
      advisory: null,
    });
    render(<RunView run={run} onReset={() => undefined} />);

    // Pin the equal-payment order from the evidence list.
    fireEvent.click(await screen.findByRole("button", { name: /00042/ }));
    await waitFor(() =>
      expect(screen.getByText(/Order trace/).textContent).toContain("00042")
    );
    expect(screen.getAllByText("R$ 478.78").length).toBeGreaterThan(0);

    // Switch to the winning strategy: the pin must survive reordering.
    fireEvent.click(screen.getByRole("button", { name: /Group by order/ }));
    await waitFor(() =>
      expect(screen.getByText("Reconciled on this input")).toBeTruthy()
    );
    expect(screen.getByText(/Order trace/).textContent).toContain("00042");
    expect(screen.getAllByText("R$ 478.78").length).toBeGreaterThan(0);
  });

  it("shows a retry state when the trace request fails", async () => {
    fetchTrace.mockRejectedValueOnce(new Error("boom"));
    render(<RunView run={run} onReset={() => undefined} />);

    fireEvent.click(await screen.findByRole("button", { name: /00042/ }));
    await waitFor(() =>
      expect(screen.getByText(/Could not load the trace/)).toBeTruthy()
    );
    expect(screen.getByRole("button", { name: /Retry/ })).toBeTruthy();

    // Retrying re-requests the trace and recovers.
    fireEvent.click(screen.getByRole("button", { name: /Retry/ }));
    await waitFor(() =>
      expect(screen.getByText(/Order trace/).textContent).toContain("00042")
    );
  });

  it("searches server-side and resets the listing on change", async () => {
    render(<RunView run={run} onReset={() => undefined} />);
    const input = await screen.findByLabelText("Search order ids");
    fireEvent.change(input, { target: { value: "0004" } });

    await waitFor(() =>
      expect(fetchOrders).toHaveBeenLastCalledWith(
        "run-1",
        "naive_join",
        "changed",
        null,
        "0004"
      )
    );
  });
});
