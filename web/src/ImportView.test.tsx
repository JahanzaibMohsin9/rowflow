// @vitest-environment jsdom
// Upgrade 1: adjustable column mapping, per-run currency and the one-click
// 2,000-order USD benchmark.

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import * as api from "./api";
import ImportView, { mappingProblem } from "./ImportView";
import type { MappingPreview, RunCreated } from "./types";

vi.mock("./api", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  previewMapping: vi.fn(),
  createRun: vi.fn(),
  createBenchmarkRun: vi.fn(),
}));

const { previewMapping, createRun, createBenchmarkRun } = vi.mocked(api);

const preview: MappingPreview = {
  headers: {
    orders: ["ref", "status"],
    items: ["ref", "line", "order_item_id", "item_id"],
    payments: ["ref", "seq", "total_usd"],
  },
  mapping: {
    orders: { order_id: null },
    items: { order_id: null, item_id: null },
    payments: { order_id: null, payment_id: null, amount: null },
  },
  issues: [
    { file: "orders", field: "order_id", problem: "missing", candidates: [] },
    {
      file: "items",
      field: "item_id",
      problem: "ambiguous",
      candidates: ["item_id", "order_item_id"],
    },
  ],
};

const fakeRun = { run_id: "r-1", currency: "USD" } as RunCreated;

function pickFiles() {
  for (const role of ["orders", "items", "payments"]) {
    const input = document.getElementById(`file-${role}`) as HTMLInputElement;
    fireEvent.change(input, {
      target: { files: [new File(["x"], `${role}.csv`, { type: "text/csv" })] },
    });
  }
}

function choose(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

beforeEach(() => {
  vi.clearAllMocks();
  previewMapping.mockResolvedValue(preview);
  createRun.mockResolvedValue(fakeRun);
  createBenchmarkRun.mockResolvedValue(fakeRun);
});

afterEach(cleanup);

it("lets the user choose unresolved columns and the currency before analysis", async () => {
  const onDone = vi.fn();
  render(<ImportView onBack={() => undefined} onDone={onDone} />);
  pickFiles();
  fireEvent.click(screen.getByRole("button", { name: /Check files/ }));

  // Unresolved fields are explained, and analysis cannot start yet.
  expect(await screen.findByText("No matching column detected")).toBeTruthy();
  expect(screen.getByText(/Several columns match: item_id, order_item_id/)).toBeTruthy();
  const startButton = screen.getByRole("button", { name: /Start analysis/ });
  expect((startButton as HTMLButtonElement).disabled).toBe(true);

  choose("Orders order_id column", "ref");
  choose("Items order_id column", "ref");
  choose("Items item_id column", "line");
  choose("Payments order_id column", "ref");
  choose("Payments payment_id column", "seq");
  choose("Payments amount column", "total_usd");
  choose("Report currency", "USD");

  expect(screen.getByText(/Sum of payment records · USD/)).toBeTruthy();
  expect((startButton as HTMLButtonElement).disabled).toBe(false);
  fireEvent.click(startButton);

  await waitFor(() => expect(onDone).toHaveBeenCalledWith(fakeRun));
  expect(createRun).toHaveBeenCalledWith(expect.any(File), expect.any(File), expect.any(File), {
    mapping: {
      orders: { order_id: "ref" },
      items: { order_id: "ref", item_id: "line" },
      payments: { order_id: "ref", payment_id: "seq", amount: "total_usd" },
    },
    currency: "USD",
  });
});

it("refuses one column mapped to two fields of the same file", () => {
  expect(
    mappingProblem({
      orders: { order_id: "ref" },
      items: { order_id: "ref", item_id: "ref" },
      payments: { order_id: "ref", payment_id: "seq", amount: "total_usd" },
    }),
  ).toBe("Two items fields use the same column.");
  expect(
    mappingProblem({
      orders: { order_id: "ref" },
      items: { order_id: "ref", item_id: "line" },
      payments: { order_id: "ref", payment_id: "seq", amount: "total_usd" },
    }),
  ).toBeNull();
});

it("keeps BRL as the default currency for a detected mapping", async () => {
  previewMapping.mockResolvedValue({
    headers: preview.headers,
    issues: [],
    mapping: {
      orders: { order_id: "ref" },
      items: { order_id: "ref", item_id: "line" },
      payments: { order_id: "ref", payment_id: "seq", amount: "total_usd" },
    },
  });
  render(<ImportView onBack={() => undefined} onDone={() => undefined} />);
  pickFiles();
  fireEvent.click(screen.getByRole("button", { name: /Check files/ }));
  expect(await screen.findByText(/Column mapping detected/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /Start analysis/ }));
  await waitFor(() => expect(createRun).toHaveBeenCalled());
  expect(createRun.mock.calls[0][3]?.currency).toBe("BRL");
});

it("starts the bundled 2,000-order USD benchmark in one click", async () => {
  const onDone = vi.fn();
  render(<ImportView onBack={() => undefined} onDone={onDone} />);
  fireEvent.click(screen.getByRole("button", { name: /Try 2,000-order USD dataset/ }));
  await waitFor(() => expect(onDone).toHaveBeenCalledWith(fakeRun));
  expect(createBenchmarkRun).toHaveBeenCalledTimes(1);
  expect(previewMapping).not.toHaveBeenCalled();
});

it("tells public-demo visitors the real limits and where files go", () => {
  const config = {
    public_demo: true,
    advisor_enabled: false,
    max_file_bytes: 2 * 1024 * 1024,
    max_rows_per_table: 20_000,
  };
  render(<ImportView config={config} onBack={() => undefined} onDone={() => undefined} />);
  expect(screen.getAllByText("Public demo").length).toBeGreaterThan(0);
  expect(screen.getByText(/up to 2 MiB and 20,000 rows each/)).toBeTruthy();
  expect(screen.getByText(/processed in server memory, never stored/)).toBeTruthy();
  expect(screen.queryByText(/Files never leave this machine/)).toBeNull();

  // A file over the public cap is refused before any upload.
  const input = document.getElementById("file-orders") as HTMLInputElement;
  const big = new File(["x"], "orders.csv", { type: "text/csv" });
  Object.defineProperty(big, "size", { value: 3 * 1024 * 1024 });
  fireEvent.change(input, { target: { files: [big] } });
  expect(screen.getByText("Choose a CSV file up to 2 MiB.")).toBeTruthy();
});
