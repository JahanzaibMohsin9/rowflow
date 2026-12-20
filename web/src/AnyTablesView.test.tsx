// @vitest-environment jsdom
// Stage 2: the "Any tables & SQL race" workspace.

import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "./api";
import AnyTablesView, { headerColumns, starterSql } from "./AnyTablesView";
import RacePanel, { prettySql } from "./RacePanel";
import type {
  GeneralCheckResult,
  GeneralDomain,
  GeneralRunSummary,
  RaceResult,
} from "./types";

vi.mock("./api", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  fetchGeneralPresets: vi.fn(),
  createGeneralPresetRun: vi.fn(),
  createGeneralRun: vi.fn(),
  checkGeneralSql: vi.fn(),
  raceGeneralRepair: vi.fn(),
  downloadGeneralExport: vi.fn(),
}));

vi.mock("./recordedRace.json", () => ({
  default: {
    generated_at: "2026-12-19T21:00:00Z",
    source: "recorded_replay",
    presets: {
      saas_arr: {
        saas_where_on_left_join: {
          initial_mismatch_count: 409,
          race: {
            status: "verified",
            note: "Recorded replay from the measured 4-lane race benchmark",
            final_sql: "SELECT recorded_fix FROM accounts",
            winning_lane: 4,
            winning_round: 1,
            rounds: [
              {
                round: 1, lane: 4, strategy: "Derived-Table / Correlated Subquery Specialist",
                model: "recorded-model", requested_model: "auto", served_model: "recorded-model",
                elapsed_ms: 1655, verify_ms: 12, passed: true, mismatch_count: 0,
                failed_checks: [], sql: "SELECT recorded_fix FROM accounts", error: null,
              },
            ],
            wall_ms: 1902,
            sum_lane_ms: 5900,
            first_pass_ms: 1655,
            model: "recorded-model",
          },
        },
      },
    },
  },
}));

const { fetchGeneralPresets, createGeneralPresetRun, createGeneralRun, checkGeneralSql, raceGeneralRepair } =
  vi.mocked(api);

const contract = {
  grain_table: "accounts",
  grain_key: "account_id",
  metrics: [
    {
      table: "invoices", key_col: "account_id", amount_col: "amount_usd",
      output_col: "paid_invoice_cents", filter_col: "status", filter_value: "paid", scale: 100,
    },
  ],
  passthrough_cols: ["tier"],
  detail_tables: ["seats"],
};

const presetSql = "SELECT a.account_id, a.tier, i.total AS paid_invoice_cents FROM accounts a LEFT JOIN invoices i ON 1=0";

const domains: GeneralDomain[] = [
  {
    key: "saas_arr", label: "SaaS B2B billing", description: "accounts + seats + invoices + credits",
    tables: [{ name: "accounts", rows: 600 }, { name: "seats", rows: 1931 }, { name: "invoices", rows: 1466 }, { name: "credits", rows: 720 }],
    contract,
    presets: [{ key: "saas_where_on_left_join", label: "WHERE on the LEFT JOINed invoices drops unpaid accounts", why: "outer WHERE drops unpaid accounts", sql: presetSql }],
  },
  {
    key: "ad_roas", label: "Marketing attribution", description: "campaigns + creatives + ad_spend + conversions",
    tables: [], contract: { ...contract, grain_table: "campaigns" }, presets: [],
  },
  {
    key: "health_claims", label: "Healthcare claims", description: "patients + encounters + procedures + claims",
    tables: [], contract: { ...contract, grain_table: "patients" }, presets: [],
  },
];

const runSummary: GeneralRunSummary = {
  run_id: "grun-1",
  contract,
  tables: [
    { name: "accounts", rows: 600, columns: ["account_id", "tier", "region"] },
    { name: "invoices", rows: 1466, columns: ["account_id", "invoice_id", "amount_usd", "status"] },
  ],
  oracle: {
    grain_key: "account_id", keys: 600,
    tables: { accounts: 600, seats: 1931, invoices: 1466, credits: 720 },
    global_totals: { paid_invoice_cents: 84460601 },
    null_keys: { paid_invoice_cents: 134 }, fanout_rows: 6916, max_fanout: 48, orphan_rows: {},
  },
  preset: "saas_arr",
  presets: domains[0].presets,
};

const failingCheck: GeneralCheckResult = {
  label: "General SQL", grain_key: "account_id", columns: ["account_id", "tier", "paid_invoice_cents"],
  elapsed_ms: 21.4, rows_returned: 411,
  checks: [
    { name: "key_set", label: "Result contains exactly the account_id keys of accounts", passed: false, mismatch_count: 189, sample_ids: ["000017"] },
    { name: "metric_per_key:paid_invoice_cents", label: "paid_invoice_cents per account_id matches the independent total", passed: false, mismatch_count: 409, sample_ids: ["000001"] },
    { name: "passthrough_columns", label: "Passthrough columns match the grain table for every key", passed: true, mismatch_count: 0, sample_ids: [] },
  ],
  passed: false,
  mismatch_total: 409,
  mismatches: [
    {
      grain_key: "000017", result_rows: 0, reason: "grain key missing from the result",
      metrics: { paid_invoice_cents: { expected: 47878, got: null, difference: null } },
      passthrough: { tier: { expected: "growth", got: null } },
    },
  ],
  totals: {
    paid_invoice_cents: { expected: 84460601, reported: 123405009, difference: 38944408 },
  },
};

const raceVerified: RaceResult = {
  status: "verified",
  note: "Lane 4 (Derived-Table / Correlated Subquery Specialist) verified by the oracle in round 1",
  final_sql: "SELECT a.account_id, a.tier, inv.v AS paid_invoice_cents FROM accounts a LEFT JOIN inv ON inv.account_id = a.account_id",
  winning_lane: 4, winning_round: 1,
  rounds: [
    { round: 1, lane: 1, strategy: "CTE Pre-Aggregation Specialist", model: "deepseek-v4p1-flash-1214-ultrafast", requested_model: "deepseek-v4p1-flash-1214-ultrafast", served_model: "deepseek-v4p1-flash-1214-ultrafast", elapsed_ms: 1687, verify_ms: 0, passed: false, mismatch_count: null, failed_checks: [], sql: null, error: "invalid" },
    { round: 1, lane: 2, strategy: "Filter & NULL-Preservation Specialist", model: "glm-5p3", requested_model: "glm-5p3", served_model: "glm-5p3", elapsed_ms: 1444, verify_ms: 18, passed: false, mismatch_count: 235, failed_checks: ["metric_per_key:paid_invoice_cents"], sql: "SELECT broken FROM accounts", error: null },
    { round: 1, lane: 3, strategy: "Minimal-Diff Surgical Rewrite", model: "deepseek-v4p1-flash-1214-ultrafast", requested_model: "deepseek-v4p1-flash-1214-ultrafast", served_model: "deepseek-v4p1-flash-1214-ultrafast", elapsed_ms: 1702, verify_ms: 15, passed: false, mismatch_count: 12, failed_checks: ["passthrough_columns"], sql: "DROP TABLE accounts", error: null },
    { round: 1, lane: 4, strategy: "Derived-Table / Correlated Subquery Specialist", model: "served-auto", requested_model: "auto", served_model: "served-auto", elapsed_ms: 1591, verify_ms: 20, passed: true, mismatch_count: 0, failed_checks: [], sql: "SELECT a.account_id, a.tier, inv.v AS paid_invoice_cents FROM accounts a LEFT JOIN inv ON inv.account_id = a.account_id", error: null },
  ],
  wall_ms: 1902, sum_lane_ms: 6424, first_pass_ms: 1591, round1_passed_lanes: 1, model: "served-auto",
};

beforeEach(() => {
  vi.clearAllMocks();
  fetchGeneralPresets.mockResolvedValue(domains);
  createGeneralPresetRun.mockResolvedValue(runSummary);
  checkGeneralSql.mockResolvedValue(failingCheck);
  raceGeneralRepair.mockResolvedValue(raceVerified);
});

afterEach(cleanup);

async function openSaas() {
  render(<AnyTablesView />);
  fireEvent.click(await screen.findByRole("button", { name: /SaaS B2B ARR/ }));
  await waitFor(() => expect(createGeneralPresetRun).toHaveBeenCalledWith("saas_arr"));
  await screen.findByLabelText("General SQL");
}

describe("any-table workspace", () => {
  it("loads the three domains and a preset run in one click", async () => {
    await openSaas();
    expect(screen.getByRole("button", { name: /Marketing ROAS/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Healthcare Claims/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Upload any 2–4 CSVs/ })).toBeTruthy();
    expect((screen.getByLabelText("General SQL") as HTMLTextAreaElement).value).toBe(presetSql);
    expect(screen.getByText("600 grain keys")).toBeTruthy();
    expect(screen.getByText(/Independent pre-join oracle/)).toBeTruthy();
  });

  it("runs the deterministic oracle check and lists the worst broken keys", async () => {
    await openSaas();
    fireEvent.click(screen.getByRole("button", { name: /Run oracle check/ }));
    await waitFor(() => expect(checkGeneralSql).toHaveBeenCalledWith("grun-1", presetSql));
    expect(await screen.findByText(/409 keys wrong/)).toBeTruthy();
    expect(screen.getByText(/000017/)).toBeTruthy();
    expect(screen.getByText(/grain key missing from the result/)).toBeTruthy();
    expect(screen.getByText(/drift \+389,444.08/)).toBeTruthy();
    expect(raceGeneralRepair).not.toHaveBeenCalled(); // check is local and free
  });

  it("renders all four lanes side by side, the winner, speedup, apply and export", async () => {
    await openSaos();
  });

  async function openSaos() {
    await openSaas();
    const button = screen.getByRole("button", { name: /Launch 4-lane Fireworks Ultra-Fast race/ });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("checkbox", { name: /Send this SQL/ }));
    expect((button as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(button);
    await waitFor(() =>
      expect(raceGeneralRepair).toHaveBeenCalledWith("grun-1", presetSql, true)
    );
    expect(await screen.findByText(/Lane 4 wins · oracle-verified in round 1/)).toBeTruthy();
    const panel = screen.getByRole("region", { name: "4-lane repair race" });
    // four lane cards, each with its own strategy and status
    expect(within(panel).getByText("Lane 1")).toBeTruthy();
    expect(within(panel).getByText("Lane 4")).toBeTruthy();
    expect(within(panel).getByText("WINNER")).toBeTruthy();
    expect(within(panel).getAllByText("REJECTED BY ORACLE").length).toBe(2);
    expect(within(panel).getByText("NO USABLE SQL")).toBeTruthy();
    expect(within(panel).getByText("CTE Pre-Aggregation Specialist")).toBeTruthy();
    expect(within(panel).getAllByText("served-auto").length).toBeGreaterThan(0);
    expect(within(panel).getByText(/lane time \/ wall time/)).toBeTruthy();
    expect(within(panel).getAllByText(/1,591 ms/).length).toBeGreaterThan(0);
    // winning SQL diff marks the removed original line and the added fix
    const diff = within(panel).getByLabelText("Winning SQL diff");
    expect(diff.textContent).toContain("- ");
    expect(diff.textContent).toContain("+ ");

    const download = within(panel).getByRole("button", { name: /Export verified bundle/ });
    fireEvent.click(download);
    await waitFor(() => expect(api.downloadGeneralExport).toHaveBeenCalledWith("grun-1", raceVerified.final_sql));
    await waitFor(() => expect((download as HTMLButtonElement).disabled).toBe(false));

    // Apply verified SQL replaces the editor contents
    fireEvent.click(within(panel).getByRole("button", { name: /Apply verified SQL/ }));
    expect((screen.getByLabelText("General SQL") as HTMLTextAreaElement).value).toBe(
      raceVerified.final_sql
    );
    expect(within(panel).getByRole("button", { name: /Applied to editor/ })).toBeTruthy();
    expect(diff.textContent).toContain("- SELECT a.account_id");
    expect(diff.textContent).toContain("+ SELECT a.account_id");
  }

  it("falls back to a clearly labelled recorded replay when the race is unavailable", async () => {
    raceGeneralRepair.mockResolvedValue({
      status: "unavailable",
      note: "No Fireworks API key configured; the deterministic oracle still works",
      final_sql: null, winning_lane: null, winning_round: null, rounds: [],
      wall_ms: 0, sum_lane_ms: 0, model: null,
    });
    await openSaas();
    fireEvent.click(screen.getByRole("checkbox", { name: /Send this SQL/ }));
    fireEvent.click(screen.getByRole("button", { name: /Launch 4-lane Fireworks Ultra-Fast race/ }));
    expect(await screen.findByText(/Live race advisor unavailable/)).toBeTruthy();
    expect(
      screen.getByText(/Recorded replay — measured 2026-12-19T21:00:00Z/)
    ).toBeTruthy();
    const panels = screen.getAllByRole("region", { name: "4-lane repair race" });
    const recorded = panels[panels.length - 1];
    expect(within(recorded).getByText("WINNER")).toBeTruthy();
    expect(within(recorded).getAllByText("recorded-model").length).toBeGreaterThan(0);
    fireEvent.click(within(recorded).getByRole("button", { name: /Apply verified SQL/ }));
    expect((screen.getByLabelText("General SQL") as HTMLTextAreaElement).value).toBe(
      "SELECT recorded_fix FROM accounts"
    );
  });

  it("builds a run from any 2–4 uploaded CSVs using client-side headers", async () => {
    const fileA = { name: "accounts.csv", text: async () => "account_id,tier\n001,gold\n" } as unknown as File;
    const fileB = { name: "invoices.csv", text: async () => "account_id,amount_usd,status\n001,10.00,paid\n" } as unknown as File;
    createGeneralRun.mockResolvedValue({ ...runSummary, run_id: "grun-up", preset: undefined, presets: [] });
    render(<AnyTablesView />);
    await screen.findByRole?.("button", { name: /Upload any 2–4 CSVs/ });
    fireEvent.click(screen.getByRole("button", { name: /Upload any 2–4 CSVs/ }));
    const input = screen.getByLabelText("Upload CSV files");
    fireEvent.change(input, { target: { files: [fileA, fileB] } });
    expect(await screen.findByLabelText("Grain table")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Filter column"), { target: { value: "status" } });
    fireEvent.change(screen.getByLabelText("Filter value"), { target: { value: "paid" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "tier" }));
    fireEvent.click(screen.getByRole("button", { name: /Create run/ }));
    await waitFor(() => expect(createGeneralRun).toHaveBeenCalled());
    const [files, sent] = createGeneralRun.mock.calls[0];
    expect(files).toHaveLength(2);
    expect(sent).toMatchObject({
      grain_table: "accounts",
      grain_key: "account_id",
      metrics: [
        {
          table: "invoices", key_col: "account_id", amount_col: "amount_usd",
          output_col: "metric_cents", filter_col: "status", filter_value: "paid", scale: 100,
        },
      ],
      passthrough_cols: ["tier"],
    });
  });
});


describe("polish sweep", () => {
  const passingCheck: GeneralCheckResult = {
    ...failingCheck,
    passed: true,
    mismatch_total: 0,
    mismatches: [],
    checks: failingCheck.checks.map((c) => ({ ...c, passed: true, mismatch_count: 0 })),
    totals: { paid_invoice_cents: { expected: 84460601, reported: 84460601, difference: 0 } },
  };

  it("offers a zero-call recorded replay without consent and never calls the live race", async () => {
    await openSaas();
    const replay = screen.getByRole("button", { name: /Replay recorded race \(0 calls\)/ });
    expect((replay as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(replay);
    expect(raceGeneralRepair).not.toHaveBeenCalled();
    const panel = screen.getByRole("region", { name: "4-lane repair race" });
    expect(within(panel).getByText(/Recorded replay — measured 2026-12-19T21:00:00Z/)).toBeTruthy();
    expect(within(panel).getByText("WINNER")).toBeTruthy();
    expect(within(panel).getAllByText("recorded-model").length).toBeGreaterThan(0);
  });

  it("re-runs the oracle check when verified SQL is applied", async () => {
    checkGeneralSql.mockResolvedValueOnce(failingCheck).mockResolvedValueOnce(passingCheck);
    await openSaas();
    fireEvent.click(screen.getByRole("button", { name: /Run oracle check/ }));
    expect(await screen.findByText(/409 keys wrong/)).toBeTruthy();
    fireEvent.click(screen.getByRole("checkbox", { name: /Send this SQL/ }));
    fireEvent.click(screen.getByRole("button", { name: /Launch 4-lane Fireworks Ultra-Fast race/ }));
    const panel = await screen.findByRole("region", { name: "4-lane repair race" });
    fireEvent.click(within(panel).getByRole("button", { name: /Apply verified SQL/ }));
    await waitFor(() =>
      expect(checkGeneralSql).toHaveBeenLastCalledWith("grun-1", raceVerified.final_sql)
    );
    expect(
      await screen.findByText("Every grain key reconciles with the independent pre-join oracle.")
    ).toBeTruthy();
    expect((screen.getByLabelText("General SQL") as HTMLTextAreaElement).value).toBe(
      raceVerified.final_sql
    );
  });

  it("prints the unavailable note once and still shows the recorded fallback", async () => {
    raceGeneralRepair.mockResolvedValue({
      status: "unavailable",
      note: "No Fireworks API key configured; the deterministic oracle still works",
      final_sql: null, winning_lane: null, winning_round: null, rounds: [],
      wall_ms: 0, sum_lane_ms: 0, model: null,
    });
    await openSaas();
    fireEvent.click(screen.getByRole("checkbox", { name: /Send this SQL/ }));
    fireEvent.click(screen.getByRole("button", { name: /Launch 4-lane Fireworks Ultra-Fast race/ }));
    const note = await screen.findByText(/Live race advisor unavailable/);
    expect(note.textContent).toBe(
      "Live race advisor unavailable — No Fireworks API key configured; the deterministic oracle still works."
    );
    expect(note.textContent?.match(/still works/g)).toHaveLength(1);
    expect(screen.getByText(/Recorded replay — measured/)).toBeTruthy();
  });

  it("cascades upload state when the grain table changes and supports two metrics", async () => {
    const mk = (name: string, text: string) =>
      ({ name, text: async () => text }) as unknown as File;
    const files = [
      mk("accounts.csv", "account_id,tier\n001,gold\n"),
      mk("invoices.csv", "account_id,amount_usd,status\n001,10.00,paid\n"),
      mk("credits.csv", "account_id,credit_usd\n001,1.00\n"),
    ];
    createGeneralRun.mockResolvedValue({ ...runSummary, run_id: "grun-up", preset: undefined, presets: [] });
    render(<AnyTablesView />);
    fireEvent.click(await screen.findByRole("button", { name: /Upload any 2–4 CSVs/ }));
    fireEvent.change(screen.getByLabelText("Upload CSV files"), { target: { files } });
    expect(await screen.findByLabelText("Grain table")).toBeTruthy();
    // initial: grain=accounts, metric=invoices; pick a passthrough column
    fireEvent.click(screen.getByRole("checkbox", { name: "tier" }));
    expect((screen.getByLabelText("Grain key") as HTMLSelectElement).value).toBe("account_id");

    // change grain table to invoices: grain key resets to its first column,
    // passthrough (accounts.tier) is cleared, metric moves off the grain table
    fireEvent.change(screen.getByLabelText("Grain table"), { target: { value: "invoices" } });
    expect((screen.getByLabelText("Grain key") as HTMLSelectElement).value).toBe("account_id");
    expect(screen.queryByRole("checkbox", { name: "tier" })).toBeNull();
    const metricTable = screen.getByLabelText("Metric table") as HTMLSelectElement;
    expect(metricTable.value).not.toBe("invoices");
    expect(Array.from(metricTable.options).map((o) => o.value)).not.toContain("invoices");

    // configure metric 1 on credits and add a second metric on accounts
    fireEvent.change(metricTable, { target: { value: "credits" } });
    fireEvent.change(screen.getByLabelText("Amount column"), { target: { value: "credit_usd" } });
    fireEvent.click(screen.getByRole("button", { name: /Add second conserved metric/ }));
    expect(screen.getByLabelText("Metric table (metric 2)")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Output column name (metric 2)"), {
      target: { value: "refund_cents" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Create run/ }));
    await waitFor(() => expect(createGeneralRun).toHaveBeenCalled());
    const [, sent] = createGeneralRun.mock.calls[0];
    expect(sent.metrics).toHaveLength(2);
    expect(sent.metrics?.[0]).toMatchObject({
      table: "credits", amount_col: "credit_usd", output_col: "metric_cents",
    });
    expect(sent.metrics?.[1]).toMatchObject({ output_col: "refund_cents" });
    expect(sent.passthrough_cols).toEqual([]);
  });

  it("pretty-prints single-line SQL for the diff only and leaves raw SQL alone", () => {
    const oneLine =
      "SELECT a.account_id, a.tier, SUM(CAST(i.amount_usd AS DECIMAL(18, 2)) * 100) AS paid FROM accounts a LEFT JOIN invoices i ON i.account_id = a.account_id WHERE i.status = 'paid' GROUP BY a.account_id, a.tier";
    const pretty = prettySql(oneLine);
    expect(pretty.split("\n")).toEqual([
      "SELECT a.account_id, a.tier, SUM(CAST(i.amount_usd AS DECIMAL(18, 2)) * 100) AS paid",
      "FROM accounts a",
      "LEFT JOIN invoices i ON i.account_id = a.account_id",
      "WHERE i.status = 'paid'",
      "GROUP BY a.account_id, a.tier",
    ]);
    expect(prettySql("WITH x AS (\n  SELECT 1\n)\nSELECT * FROM x")).toContain("\n  SELECT 1\n");
    // Render: the diff shows pretty lines while Apply still uses the raw SQL.
    const raw = oneLine;
    const applied: string[] = [];
    render(
      <RacePanel
        result={{ ...raceVerified, final_sql: raw }}
        originalSql="SELECT a.account_id FROM accounts a"
        onApply={(q) => applied.push(q)}
        applied={false}
        onExport={() => undefined}
      />
    );
    const diff = screen.getByLabelText("Winning SQL diff");
    expect(diff.textContent).toContain("+ GROUP BY a.account_id, a.tier");
    expect(diff.textContent).toContain("+ LEFT JOIN invoices i ON i.account_id = a.account_id");
    fireEvent.click(screen.getByRole("button", { name: /Apply verified SQL/ }));
    expect(applied).toEqual([raw]);
  });
});

it("handles quoted CSV headers and rejects ambiguous blanks", () => {
  expect(headerColumns('\uFEFF"id","amount, net","a ""quote"""\r\n001,2,x')).toEqual(
    ["id", "amount, net", 'a "quote"']
  );
  expect(headerColumns("key,,amount\n")).toEqual([]);
});

it("aggregates both metrics independently and escapes filters in starter SQL", () => {
  const sql = starterSql({
    ...contract,
    metrics: [
      { ...contract.metrics[0], filter_value: "I'm paid" },
      { ...contract.metrics[0], table: "credits", output_col: "credit_cents" },
    ],
  });
  expect(sql).toContain('m1.total AS "credit_cents"');
  expect(sql).toContain('FROM "credits"');
  expect(sql).toContain("I''m paid");
  expect(sql.match(/LEFT JOIN/g)).toHaveLength(2);
});

it("revokes consent after editing and blocks changes during a live request", async () => {
  await openSaas();
  const consent = screen.getByRole("checkbox", { name: /Send this SQL/ }) as HTMLInputElement;
  const editor = screen.getByLabelText("General SQL") as HTMLTextAreaElement;
  fireEvent.click(consent);
  fireEvent.change(editor, { target: { value: "SELECT 1" } });
  expect(consent.checked).toBe(false);
  fireEvent.click(consent);
  fireEvent.click(screen.getByRole("button", { name: /Launch 4-lane/ }));
  expect(editor.readOnly).toBe(true);
  expect(consent.checked).toBe(false);
  await screen.findByText(/Lane 4 wins/);
  expect(editor.readOnly).toBe(false);
});

it("reports a bad file selection before a run exists", async () => {
  render(<AnyTablesView />);
  fireEvent.click(await screen.findByRole("button", { name: /Upload any/ }));
  fireEvent.change(screen.getByLabelText("Upload CSV files"), {
    target: { files: Array.from({ length: 5 }, (_, i) => new File(["id"], i + ".csv")) },
  });
  expect((await screen.findByRole("alert")).textContent).toContain("2 to 4");
  expect(createGeneralRun).not.toHaveBeenCalled();
});

it("never announces a fictitious winner for an already valid query", () => {
  render(<RacePanel
    result={{ ...raceVerified, winning_lane: null, winning_round: null, rounds: [] }}
    originalSql={presetSql}
    applied={false}
    onApply={() => undefined}
    onExport={() => undefined}
  />);
  expect(screen.getByRole("status").textContent).toContain("No model calls");
  expect(screen.queryByText(/Lane null/)).toBeNull();
  expect(screen.getByRole("button", { name: /Export verified bundle/ })).toBeTruthy();
});
