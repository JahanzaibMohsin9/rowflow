// API contract types, hand-written against the FastAPI /openapi.json
// schema (rowflow/schemas.py). Cents are integer counts; a value that
// exceeds the JS safe-integer range arrives as a string.

export type Cents = number | string;
export type StrategyKey = "naive_join" | "distinct_amounts" | "group_children";
export type FilterName = "all" | "changed" | "missing" | "equal_payments";

export interface CheckResult {
  name: string;
  label: string;
  passed: boolean;
  mismatch_count: number;
  sample_ids: string[];
}

export interface StrategyTotals {
  reported_cents: Cents;
  difference_cents: Cents;
  orders_reported: number;
}

export interface StrategyReport {
  strategy: StrategyKey;
  label: string;
  provenance: string;
  sql: string;
  elapsed_ms: number;
  totals: StrategyTotals;
  checks: CheckResult[];
  passed: boolean;
}

export interface StrategySummary {
  key: StrategyKey;
  label: string;
  why: string;
}

export interface RunWarning {
  kind: string;
  count: number;
  sample: string[];
  item_count?: number | null;
  payment_count?: number | null;
}

export interface SourceSummary {
  payment_records: number;
  payment_cents: Cents;
  orders_without_items: number;
  orders_without_payments: number;
  orders_with_equal_payment_amounts: number;
}

export interface RunCreated {
  benchmark?: boolean;
  run_id: string;
  metric: string;
  currency: string;
  mapping: Record<string, Record<string, string>>;
  counts: {
    orders: number;
    items: number;
    payments: number;
    estimated_joined_rows: number;
  };
  source: SourceSummary;
  warnings: RunWarning[];
  blocked: string | null;
  baseline: StrategyReport;
  strategies: StrategySummary[];
}

export interface OrderSummary {
  key: string;
  order_id: string;
  items: number;
  payments: number;
  distinct_amounts: number;
  source_cents: Cents | null;
  reported_cents: Cents | null;
  difference_cents: Cents | null;
  equal_amounts: boolean;
  missing_payments: boolean;
  changed: boolean;
}

export interface OrdersPage {
  strategy: StrategyKey;
  filter: FilterName;
  search: string | null;
  total: number;
  mismatch_count: number;
  orders: OrderSummary[];
  next_cursor: string | null;
}

export interface TracePlan {
  strategy: StrategyKey;
  label: string;
  reported_cents: Cents | null;
  why: string;
  payment_copies: {
    payment_id: string;
    cents: Cents;
    copies: number;
  }[];
}

export interface OrderTrace {
  key: string;
  order_id: string;
  source: {
    orders_csv_row: number;
    item_csv_rows: number[];
    payment_csv_rows: number[];
    item_ids: string[];
    payments: { payment_id: string; cents: Cents }[];
    paid_cents: Cents | null;
  };
  join: {
    pair_count: number;
    pairs: { item_id: string | null; payment_id: string | null }[];
    truncated: boolean;
  };
  plans: TracePlan[];
}

export interface Advisory {
  status: "ok" | "unavailable" | "invalid" | "timeout" | "error" | "rate_limited";
  note: string;
  model: string | null;
  plan: string | null;
  reason: string | null;
  review: boolean;
  executed: boolean;
  needs_clarification: boolean;
  elapsed_ms: number;
}

export interface CompareResult {
  results: StrategyReport[];
  advisory: Advisory | null;
}

export interface MappingIssue {
  file: string;
  field: string;
  problem: "missing" | "ambiguous";
  candidates: string[];
}

export interface MappingPreview {
  // Partial previews leave unresolved fields null and list them in `issues`.
  mapping: Record<string, Record<string, string | null>>;
  headers: Record<string, string[]>;
  issues: MappingIssue[];
}

export interface ApiError {
  error: string;
  message: string;
  file?: string;
  row?: number;
  column?: string;
  field?: string;
  expected?: string[];
  fields?: string[];
  also_matched?: string[];
  first_seen_row?: number;
  limit_rows?: number;
  actual_rows?: number;
}

// Deployment mode and limits from GET /api/config.
export interface AppConfig {
  public_demo: boolean;
  advisor_enabled: boolean;
  max_file_bytes: number;
  max_rows_per_table: number;
}

export const LOCAL_CONFIG: AppConfig = {
  public_demo: false,
  advisor_enabled: true,
  max_file_bytes: 25 * 1024 * 1024,
  max_rows_per_table: 250_000,
};

export interface SqlPreset {
  key: string;
  label: string;
  why: string;
  sql: string;
}

export interface CustomSqlMismatch {
  order_key?: string | null;
  result_rows?: number;
  contributions?: (Cents | null)[];
  order_id: string;
  source_cents: Cents | null;
  reported_cents: Cents | null;
  difference_cents: Cents | null;
  reason: string;
}

export interface CustomSqlResult {
  label: string;
  columns: string[];
  elapsed_ms: number;
  rows_returned: number;
  totals: { source_cents: Cents | null; reported_cents: Cents; difference_cents: Cents };
  checks: CheckResult[];
  passed: boolean;
  mismatch_total: number;
  mismatches: CustomSqlMismatch[];
}

export interface RepairRound {
  round: number;
  model: string | null;
  elapsed_ms: number;
  passed: boolean;
  mismatch_count: number | null;
  failed_checks: string[];
  sql: string | null;
  error: string | null;
}

export interface RepairResult {
  status: string; // verified | failed | unavailable | rate_limited | timeout | error | invalid
  note: string;
  final_sql: string | null;
  rounds: RepairRound[];
  total_elapsed_ms: number;
  model: string | null;
}
