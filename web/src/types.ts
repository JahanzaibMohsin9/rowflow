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

// ------------------------------------------------ any-table vertical (Stage 2)

export interface GeneralMetricSpec {
  table: string;
  key_col: string;
  amount_col: string;
  output_col: string;
  filter_col: string | null;
  filter_value: string | null;
  scale: number;
}

export interface GeneralContract {
  grain_table: string;
  grain_key: string;
  metrics: GeneralMetricSpec[];
  passthrough_cols: string[];
  detail_tables: string[];
}

export interface GeneralPreset {
  key: string;
  label: string;
  why: string;
  sql: string;
}

export interface GeneralDomain {
  key: string;
  label: string;
  description: string;
  tables: { name: string; rows: number }[];
  contract: GeneralContract;
  presets: GeneralPreset[];
}

export interface GeneralOracleSummary {
  grain_key: string;
  keys: number;
  tables: Record<string, number>;
  global_totals: Record<string, number | string>;
  null_keys: Record<string, number>;
  fanout_rows: number;
  max_fanout: number;
  orphan_rows: Record<string, number>;
}

export interface GeneralRunSummary {
  run_id: string;
  contract: GeneralContract;
  tables: { name: string; rows: number; columns: string[] }[];
  oracle: GeneralOracleSummary;
  preset?: string;
  presets?: GeneralPreset[];
}

export interface GeneralMetricValue {
  expected: number | string | null;
  got: number | string | null;
  difference: number | string | null;
}

export interface GeneralMismatch {
  grain_key: string | null;
  result_rows: number;
  reason: string;
  metrics: Record<string, GeneralMetricValue>;
  passthrough: Record<string, { expected: string | null; got: string | null }>;
}

export interface GeneralCheckResult {
  label: string;
  grain_key: string;
  columns: string[];
  elapsed_ms: number;
  rows_returned: number;
  checks: CheckResult[];
  passed: boolean;
  mismatch_total: number;
  mismatches: GeneralMismatch[];
  totals: Record<
    string,
    { expected: number | string | null; reported: number | string; difference: number | string }
  >;
}

export interface LaneReceipt {
  round: number;
  lane: number;
  strategy: string;
  model: string | null;
  requested_model: string;
  served_model: string | null;
  elapsed_ms: number;
  verify_ms: number;
  passed: boolean;
  mismatch_count: number | null;
  failed_checks: string[];
  sql: string | null;
  error: string | null;
}

export interface RaceResult {
  status: string; // verified | failed | unavailable | rate_limited | timeout | error | invalid
  note: string;
  final_sql: string | null;
  winning_lane: number | null;
  winning_round: number | null;
  rounds: LaneReceipt[];
  wall_ms: number;
  sum_lane_ms: number;
  first_pass_ms?: number | null;
  round1_passed_lanes?: number;
  model: string | null;
}

export interface RecordedRaceFile {
  benchmark?: {
    cases: number;
    verified: number;
    calls: number;
    median_ms: number | null;
    lane_passes: number[];
  } | null;
  generated_at: string | null;
  source: string;
  note?: string;
  presets: Record<string, Record<string, { initial_mismatch_count: number; race: RaceResult }>>;
}
