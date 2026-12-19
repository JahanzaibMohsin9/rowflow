// Fetch wrapper for the local RowFlow API. Same-origin only (Vite proxy).

import type {
  ApiError,
  AppConfig,
  CompareResult,
  CustomSqlResult,
  MappingPreview,
  OrderTrace,
  OrdersPage,
  RepairResult,
  RunCreated,
  SqlPreset,
  StrategyKey,
} from "./types";

export class ApiFailure extends Error {
  status: number;
  body: ApiError;

  constructor(status: number, body: ApiError) {
    super(body.message || `Request failed (${status})`);
    this.status = status;
    this.body = body;
  }
}

async function unwrap<T>(response: Response): Promise<T> {
  if (!response.ok) {
    let body: ApiError = { error: "unknown", message: "" };
    try {
      const detail = (await response.json())?.detail;
      if (detail && typeof detail === "object") body = detail as ApiError;
    } catch {
      // non-JSON error body
    }
    throw new ApiFailure(response.status, body);
  }
  return (await response.json()) as T;
}

function files(orders: File, items: File, payments: File): FormData {
  const form = new FormData();
  form.append("orders", orders);
  form.append("items", items);
  form.append("payments", payments);
  return form;
}

export async function fetchSample<T>(): Promise<T> {
  return unwrap<T>(await fetch("/api/sample"));
}

// Partial preview: unresolved columns come back null with the headers, so
// the importer can let the user pick instead of failing.
export async function previewMapping(
  orders: File,
  items: File,
  payments: File
): Promise<MappingPreview> {
  const form = files(orders, items, payments);
  form.append("partial", "true");
  return unwrap<MappingPreview>(await fetch("/api/runs/preview", { method: "POST", body: form }));
}

export async function createRun(
  orders: File,
  items: File,
  payments: File,
  options: { mapping?: Record<string, Record<string, string>>; currency?: string } = {}
): Promise<RunCreated> {
  const form = files(orders, items, payments);
  if (options.mapping) form.append("mapping", JSON.stringify(options.mapping));
  if (options.currency) form.append("currency", options.currency);
  return unwrap<RunCreated>(await fetch("/api/runs", { method: "POST", body: form }));
}

// The bundled, deterministic 2,000-order USD benchmark — no files needed.
export async function createBenchmarkRun(): Promise<RunCreated> {
  return unwrap<RunCreated>(await fetch("/api/runs/demo-benchmark", { method: "POST" }));
}

export async function fetchOrders(
  runId: string,
  strategy: StrategyKey,
  filter: string,
  cursor: string | null,
  search: string | null
): Promise<OrdersPage> {
  const params = new URLSearchParams({ strategy, filter, limit: "50" });
  if (cursor) params.set("cursor", cursor);
  if (search) params.set("search", search);
  return unwrap<OrdersPage>(
    await fetch(`/api/runs/${runId}/orders?${params.toString()}`)
  );
}

export async function fetchTrace(runId: string, key: string): Promise<OrderTrace> {
  return unwrap<OrderTrace>(await fetch(`/api/runs/${runId}/orders/${key}`));
}

export async function compareRun(
  runId: string,
  strategies: StrategyKey[],
  advice: boolean
): Promise<CompareResult> {
  return unwrap<CompareResult>(
    await fetch(`/api/runs/${runId}/compare`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ strategies, advice }),
    })
  );
}

export async function deleteRun(runId: string): Promise<void> {
  const response = await fetch(`/api/runs/${runId}`, { method: "DELETE" });
  if (!response.ok && response.status !== 404 && response.status !== 410) {
    throw new ApiFailure(response.status, { error: "unknown", message: "Discard failed" });
  }
}

export const exportUrl = (runId: string, strategy: StrategyKey): string =>
  `/api/runs/${runId}/export?strategy=${strategy}`;

export async function fetchConfig(): Promise<AppConfig> {
  return unwrap<AppConfig>(await fetch("/api/config"));
}

export async function fetchSqlPresets(): Promise<SqlPreset[]> {
  return unwrap<SqlPreset[]>(await fetch("/api/sql-presets"));
}

// Deterministic local check of a user-written SELECT; never a model call.
export async function checkSql(runId: string, sql: string): Promise<CustomSqlResult> {
  return unwrap<CustomSqlResult>(
    await fetch(`/api/runs/${runId}/check-sql`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sql }),
    })
  );
}

// Opt-in, consent-gated counterexample-guided repair via Fireworks Nexus Auto.
// The server judges every candidate with the same deterministic oracle.
export async function repairSql(
  runId: string,
  sql: string,
  consent: boolean
): Promise<RepairResult> {
  return unwrap<RepairResult>(
    await fetch(`/api/runs/${runId}/repair-sql`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sql, consent }),
    })
  );
}
