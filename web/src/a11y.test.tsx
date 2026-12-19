// @vitest-environment jsdom
// Automated accessibility & keyboard audit across every workspace view:
// unique h1, named buttons/links/controls, valid aria-pressed, status/alert
// regions, native focusable controls.

import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "./api";
import AnyTablesView from "./AnyTablesView";
import CustomSql from "./CustomSql";
import ImportView from "./ImportView";
import RacePanel from "./RacePanel";
import RunView from "./RunView";
import SampleView, { type Sample } from "./SampleView";
import type {
  CustomSqlResult,
  GeneralDomain,
  GeneralRunSummary,
  OrderTrace,
  OrdersPage,
  RaceResult,
  RunCreated,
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
  previewMapping: vi.fn(),
  createRun: vi.fn(),
  createBenchmarkRun: vi.fn(),
  fetchGeneralPresets: vi.fn(),
  createGeneralPresetRun: vi.fn(),
  createGeneralRun: vi.fn(),
  checkGeneralSql: vi.fn(),
  raceGeneralRepair: vi.fn(),
}));

const mocked = vi.mocked(api);

function accessibleName(el: Element): string {
  return (
    el.getAttribute("aria-label") ||
    el.getAttribute("title") ||
    (el.textContent || "").replace(/\s+/g, " ").trim()
  );
}

/** Shared audit applied to each rendered view. */
function audit(root: HTMLElement, { requireH1 = true } = {}) {
  const h1s = root.querySelectorAll("h1");
  if (requireH1) expect(h1s.length, "exactly one h1").toBe(1);
  for (const heading of Array.from(root.querySelectorAll("h1, h2, h3, h4"))) {
    expect(heading.textContent?.trim(), "empty heading").toBeTruthy();
  }
  for (const button of Array.from(root.querySelectorAll("button"))) {
    expect(accessibleName(button), `unlabelled button: ${button.outerHTML.slice(0, 100)}`).toBeTruthy();
    const tabindex = button.getAttribute("tabindex");
    if (tabindex !== null) expect(Number(tabindex)).toBeLessThanOrEqual(0);
    // native buttons are keyboard focusable unless disabled
    if (!(button as HTMLButtonElement).disabled) expect((button as HTMLButtonElement).tabIndex).toBeGreaterThanOrEqual(0);
  }
  for (const link of Array.from(root.querySelectorAll("a"))) {
    expect(accessibleName(link), `unlabelled link: ${link.outerHTML.slice(0, 100)}`).toBeTruthy();
  }
  for (const control of Array.from(root.querySelectorAll("input, select, textarea"))) {
    if (control.getAttribute("type") === "hidden") continue;
    const id = control.getAttribute("id");
    const labelled =
      control.getAttribute("aria-label") ||
      control.getAttribute("aria-labelledby") ||
      control.closest("label") ||
      (id ? root.querySelector(`label[for="${id}"]`) : null);
    expect(labelled, `unlabelled control: ${control.outerHTML.slice(0, 100)}`).toBeTruthy();
  }
  for (const pressed of Array.from(root.querySelectorAll("[aria-pressed]"))) {
    expect(["true", "false"]).toContain(pressed.getAttribute("aria-pressed"));
  }
  // interactive controls are native elements, not clickable divs/spans
  expect(root.querySelectorAll("[role='button']").length).toBe(0);
}

const sample: Sample = {
  currency: "BRL",
  queries: { joined: "join", grouped: "group", distinct: "distinct" },
  orders: [
    {
      id: "RF-1042", items: 2, payments: [23939, 23939], expected: 47878,
      results: { joined: 95756, distinct: 23939, grouped: 47878 },
    },
    {
      id: "RF-1046", items: 1, payments: [], expected: null,
      results: { joined: null, distinct: null, grouped: null },
    },
  ],
};

const check = (name: string, passed = true) => ({
  name, label: name, passed, mismatch_count: passed ? 0 : 2, sample_ids: passed ? [] : ["00042"],
});

const baseline: StrategyReport = {
  strategy: "naive_join", label: "Original join", provenance: "built_in", sql: "-- naive",
  elapsed_ms: 5,
  totals: { reported_cents: 136046, difference_cents: 65678, orders_reported: 5 },
  checks: [check("amount_per_order", false)],
  passed: false,
};

const run: RunCreated = {
  run_id: "run-1", metric: "payments_per_order", currency: "USD", mapping: {},
  counts: { orders: 5, items: 7, payments: 6, estimated_joined_rows: 11 },
  source: {
    payment_records: 6, payment_cents: 70368, orders_without_items: 1,
    orders_without_payments: 1, orders_with_equal_payment_amounts: 1,
  },
  warnings: [], blocked: null, baseline,
  strategies: [
    { key: "naive_join", label: "Original join", why: "why" },
    { key: "distinct_amounts", label: "Distinct amounts", why: "why" },
    { key: "group_children", label: "Group by order", why: "why" },
  ],
};

const page: OrdersPage = {
  strategy: "naive_join", filter: "changed", search: null, total: 1, mismatch_count: 1,
  next_cursor: null,
  orders: [{
    key: "k-1", order_id: "00042", items: 2, payments: 2, distinct_amounts: 1,
    source_cents: 47878, reported_cents: 95756, difference_cents: 47878,
    equal_amounts: true, missing_payments: false, changed: true,
  }],
};

const trace: OrderTrace = {
  key: "k-1", order_id: "00042",
  source: {
    orders_csv_row: 1, item_csv_rows: [1, 2], payment_csv_rows: [1, 2],
    item_ids: ["1", "2"],
    payments: [{ payment_id: "1", cents: 23939 }, { payment_id: "2", cents: 23939 }],
    paid_cents: 47878,
  },
  join: { pair_count: 4, pairs: [{ item_id: "1", payment_id: "1" }], truncated: false },
  plans: [
    {
      strategy: "naive_join", label: "Original join", reported_cents: 95756, why: "why",
      payment_copies: [
        { payment_id: "1", cents: 23939, copies: 2 },
        { payment_id: "2", cents: 23939, copies: 2 },
      ],
    },
  ],
};

const customResult: CustomSqlResult = {
  label: "Custom SQL", columns: ["order_id", "paid_cents"], elapsed_ms: 3, rows_returned: 5,
  checks: [check("amount_per_order", false)],
  passed: false, mismatch_total: 1,
  mismatches: [{
    order_id: "00042", source_cents: 47878, reported_cents: 23939,
    difference_cents: -23939, reason: "payment total differs",
  }],
  totals: { source_cents: 70368, reported_cents: 46429, difference_cents: -23939 },
};

const contract = {
  grain_table: "accounts", grain_key: "account_id",
  metrics: [{
    table: "invoices", key_col: "account_id", amount_col: "amount_usd",
    output_col: "paid_invoice_cents", filter_col: "status", filter_value: "paid", scale: 100,
  }],
  passthrough_cols: ["tier"], detail_tables: [],
};
const presetSql = "SELECT a.account_id FROM accounts a";
const domains: GeneralDomain[] = [{
  key: "saas_arr", label: "SaaS B2B billing", description: "accounts + invoices",
  tables: [{ name: "accounts", rows: 600 }], contract,
  presets: [{ key: "p1", label: "Broken preset", why: "why", sql: presetSql }],
}];
const generalRun: GeneralRunSummary = {
  run_id: "grun-1", contract,
  tables: [{ name: "accounts", rows: 600, columns: ["account_id", "tier"] }],
  oracle: {
    grain_key: "account_id", keys: 600, tables: { accounts: 600 },
    global_totals: { paid_invoice_cents: 100 }, null_keys: {}, fanout_rows: 600,
    max_fanout: 1, orphan_rows: {},
  },
  preset: "saas_arr", presets: domains[0].presets,
};

const race: RaceResult = {
  status: "verified", note: "Lane 2 verified by the oracle in round 1",
  final_sql: "SELECT a.account_id, inv.v AS paid_invoice_cents FROM accounts a LEFT JOIN inv ON inv.account_id = a.account_id",
  winning_lane: 2, winning_round: 1, wall_ms: 1200, sum_lane_ms: 4200, first_pass_ms: 900,
  round1_passed_lanes: 1, model: "served-glm",
  rounds: [
    {
      round: 1, lane: 1, strategy: "CTE Pre-Aggregation Specialist",
      model: "served-deepseek", requested_model: "deepseek-v4p1-flash-1214-ultrafast",
      served_model: "served-deepseek", elapsed_ms: 1500, verify_ms: 4, passed: false,
      mismatch_count: 12, failed_checks: ["metric_per_key:paid_invoice_cents"],
      sql: "SELECT broken FROM accounts", error: null,
    },
    {
      round: 1, lane: 2, strategy: "Filter & NULL-Preservation Specialist",
      model: "served-glm", requested_model: "glm-5p3", served_model: "served-glm",
      elapsed_ms: 900, verify_ms: 3, passed: true, mismatch_count: 0, failed_checks: [],
      sql: "SELECT a.account_id, inv.v AS paid_invoice_cents FROM accounts a LEFT JOIN inv ON inv.account_id = a.account_id",
      error: null,
    },
  ],
};

beforeEach(() => {
  vi.clearAllMocks();
  mocked.fetchOrders.mockResolvedValue(page);
  mocked.fetchTrace.mockResolvedValue(trace);
  mocked.fetchSqlPresets.mockResolvedValue([
    { key: "p1", label: "Broken preset", why: "why", sql: "SELECT o.order_id, 0 AS paid_cents FROM orders o" },
  ]);
  mocked.checkSql.mockResolvedValue(customResult);
  mocked.repairSql.mockResolvedValue({
    status: "unavailable", note: "no key", final_sql: null, rounds: [],
    total_elapsed_ms: 0, model: null,
  });
  mocked.previewMapping.mockResolvedValue({ headers: {}, issues: [], mapping: {} });
  mocked.createBenchmarkRun.mockResolvedValue(run);
  mocked.fetchGeneralPresets.mockResolvedValue(domains);
  mocked.createGeneralPresetRun.mockResolvedValue(generalRun);
  mocked.checkGeneralSql.mockResolvedValue({
    label: "General SQL", grain_key: "account_id", columns: ["account_id"],
    elapsed_ms: 5, rows_returned: 600,
    checks: [{ ...check("key_set", true), label: "Result contains exactly the keys" }],
    passed: true, mismatch_total: 0, mismatches: [],
    totals: { paid_invoice_cents: { expected: 100, reported: 100, difference: 0 } },
  });
  mocked.raceGeneralRepair.mockResolvedValue(race);
});

afterEach(cleanup);

describe("accessibility audit", () => {
  it("SampleView: one h1, named controls, focusable strategy tabs with aria-pressed", () => {
    const { container } = render(<SampleView data={sample} />);
    audit(container);
    const tabs = within(screen.getByRole("group", { name: "SQL strategy" })).getAllByRole("button");
    expect(tabs.length).toBe(3);
    expect(tabs[0].getAttribute("aria-pressed")).toBe("true");
    tabs[1].focus();
    expect(document.activeElement).toBe(tabs[1]);
    fireEvent.click(tabs[1]);
    expect(tabs[1].getAttribute("aria-pressed")).toBe("true");
    expect(tabs[0].getAttribute("aria-pressed")).toBe("false");
    expect(screen.getByRole("region", { name: "Report totals" })).toBeTruthy();
  });

  it("RunView: labelled tools, strategy tabs, status and alert regions", async () => {
    const { container } = render(<RunView run={run} onReset={() => undefined} />);
    await screen.findByRole("button", { name: /00042/ });
    audit(container);
    const tabs = within(screen.getByRole("group", { name: "SQL strategy" })).getAllByRole("button");
    expect(tabs.every((t) => (t as HTMLButtonElement).tabIndex >= 0)).toBe(true);
    expect(tabs[0].getAttribute("aria-pressed")).toBe("true");
    // the trace loading state is announced
    expect(screen.getAllByRole("status").length).toBeGreaterThan(0);
    // consent checkbox is labelled through its wrapping label
    expect(screen.getByRole("checkbox")).toBeTruthy();
  });

  it("CustomSql: preset buttons, labelled editor, status result, unlabeled icons absent", async () => {
    const { container } = render(
      <CustomSql
        runId="run-1"
        orderCount={5}
        sourceCents={70368}
        onClose={() => undefined}
        onFind={() => undefined}
      />
    );
    await screen.findByLabelText("Custom SQL");
    audit(container, { requireH1: false });
    const preset = await screen.findByRole("button", { name: "Broken preset" });
    expect(preset.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: /Run check/ }));
    const status = await screen.findByText(/1 order wrong/);
    expect(status.closest("[role='status']")).toBeTruthy();
  });

  it("ImportView: labelled file inputs and named actions", () => {
    const { container } = render(<ImportView onBack={() => undefined} onDone={() => undefined} />);
    audit(container);
    for (const role of ["orders", "items", "payments"]) {
      expect(screen.getByLabelText(new RegExp(`Drop or choose ${role} CSV`, "i"))).toBeTruthy();
    }
    const back = screen.getByRole("button", { name: /Back to sample/ });
    back.focus();
    expect(document.activeElement).toBe(back);
  });

  it("AnyTablesView: domain cards, editor, consent checkbox, status and race panel", async () => {
    const { container } = render(<AnyTablesView />);
    fireEvent.click(await screen.findByRole("button", { name: /SaaS B2B ARR/ }));
    await screen.findByLabelText("General SQL");
    audit(container);
    const preset = screen.getByRole("button", { name: "Broken preset" });
    expect(preset.getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByRole("button", { name: /Run oracle check/ })).toBeTruthy();
    const consent = screen.getByRole("checkbox", { name: /Send this SQL/ });
    expect((consent as HTMLInputElement).checked).toBe(false);
    // run oracle check → status verdict
    fireEvent.click(screen.getByRole("button", { name: /Run oracle check/ }));
    const verdict = await screen.findByText(/Every grain key reconciles/);
    expect(verdict.closest("[role='status']")).toBeTruthy();
    // race → race panel audited too
    fireEvent.click(consent);
    fireEvent.click(screen.getByRole("button", { name: /Launch 4-lane Fireworks Ultra-Fast race/ }));
    const panel = await screen.findByRole("region", { name: "4-lane repair race" });
    audit(container);
    expect(within(panel).getByRole("button", { name: /Apply verified SQL/ })).toBeTruthy();
  });

  it("RacePanel: lanes are labelled articles, winner announced, actions named", () => {
    const { container } = render(
      <RacePanel
        result={race}
        originalSql={presetSql}
        onApply={() => undefined}
        applied={false}
        exportHref="/api/general/runs/grun-1/export?sql=x"
      />
    );
    audit(container, { requireH1: false });
    const panel = screen.getByRole("region", { name: "4-lane repair race" });
    expect(within(panel).getByRole("status").textContent).toContain("Lane 2 wins");
    expect(within(panel).getAllByRole("article").length).toBe(2);
    const apply = within(panel).getByRole("button", { name: /Apply verified SQL/ });
    apply.focus();
    expect(document.activeElement).toBe(apply);
    expect(within(panel).getByRole("link", { name: /Export verified bundle/ })).toBeTruthy();
  });

  it("race error is announced as an alert", async () => {
    mocked.raceGeneralRepair.mockRejectedValueOnce(
      new api.ApiFailure(429, { error: "rate_limited", message: "Too many repair-race requests" })
    );
    render(<AnyTablesView />);
    fireEvent.click(await screen.findByRole("button", { name: /SaaS B2B ARR/ }));
    await screen.findByLabelText("General SQL");
    fireEvent.click(screen.getByRole("checkbox", { name: /Send this SQL/ }));
    fireEvent.click(screen.getByRole("button", { name: /Launch 4-lane Fireworks Ultra-Fast race/ }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Too many repair-race requests");
  });
});
