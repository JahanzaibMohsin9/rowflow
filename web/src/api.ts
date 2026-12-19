// Fetch wrapper for the local RowFlow API. Same-origin only (Vite proxy).

import type {
  ApiError,
  CompareResult,
  MappingPreview,
  OrderTrace,
  OrdersPage,
  RunCreated,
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

export async function previewMapping(
  orders: File,
  items: File,
  payments: File
): Promise<MappingPreview> {
  return unwrap<MappingPreview>(
    await fetch("/api/runs/preview", { method: "POST", body: files(orders, items, payments) })
  );
}

export async function createRun(
  orders: File,
  items: File,
  payments: File
): Promise<RunCreated> {
  return unwrap<RunCreated>(
    await fetch("/api/runs", { method: "POST", body: files(orders, items, payments) })
  );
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
