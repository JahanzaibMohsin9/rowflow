"""API contract models. Cents are ints, or strings when a total exceeds
the JavaScript safe-integer range (see money.cents_json)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Cents = int | str

StrategyKey = Literal["naive_join", "distinct_amounts", "group_children"]
FilterName = Literal["all", "changed", "missing", "equal_payments"]


class CheckOut(BaseModel):
    name: str
    label: str
    passed: bool
    mismatch_count: int
    sample_ids: list[str]


class StrategyTotals(BaseModel):
    reported_cents: Cents
    difference_cents: Cents
    orders_reported: int


class StrategyReport(BaseModel):
    strategy: StrategyKey
    label: str
    provenance: str
    sql: str
    elapsed_ms: float
    totals: StrategyTotals
    checks: list[CheckOut]
    passed: bool


class StrategySummary(BaseModel):
    key: StrategyKey
    label: str
    why: str


class WarningOut(BaseModel):
    kind: str
    count: int
    sample: list[str] = Field(default_factory=list)
    item_count: int | None = None
    payment_count: int | None = None


class SourceSummary(BaseModel):
    payment_records: int
    payment_cents: Cents
    orders_without_items: int
    orders_without_payments: int
    orders_with_equal_payment_amounts: int


class Counts(BaseModel):
    orders: int
    items: int
    payments: int
    estimated_joined_rows: int


class MappingIssue(BaseModel):
    file: str
    field: str
    problem: Literal["missing", "ambiguous"]
    candidates: list[str] = []


class MappingPreview(BaseModel):
    # In partial mode an unresolved field maps to null and is listed in
    # `issues`, so the user can pick the column instead of failing.
    mapping: dict[str, dict[str, str | None]]
    headers: dict[str, list[str]] = {}
    issues: list[MappingIssue] = []


class RunCreated(BaseModel):
    benchmark: bool = False
    run_id: str
    metric: str
    currency: str
    mapping: dict[str, dict[str, str]]
    counts: Counts
    source: SourceSummary
    warnings: list[WarningOut]
    blocked: str | None
    baseline: StrategyReport
    strategies: list[StrategySummary]


class OrderSummary(BaseModel):
    key: str
    order_id: str
    items: int
    payments: int
    distinct_amounts: int
    source_cents: Cents | None
    reported_cents: Cents | None
    difference_cents: Cents | None
    equal_amounts: bool
    missing_payments: bool
    changed: bool


class OrdersPage(BaseModel):
    strategy: StrategyKey
    filter: FilterName
    search: str | None = None
    total: int  # orders matching filter + search (what is listed)
    mismatch_count: int  # changed orders across ALL filters for this strategy
    orders: list[OrderSummary]
    next_cursor: str | None


class TraceSource(BaseModel):
    orders_csv_row: int
    item_csv_rows: list[int]
    payment_csv_rows: list[int]
    item_ids: list[str]
    payments: list[dict[str, Cents | str]]
    paid_cents: Cents | None


class TraceJoin(BaseModel):
    pair_count: int
    pairs: list[dict[str, str | None]]
    truncated: bool


class TracePlan(BaseModel):
    strategy: StrategyKey
    label: str
    reported_cents: Cents | None
    why: str
    payment_copies: list[dict[str, Cents | str | int]]


class TraceOut(BaseModel):
    key: str
    order_id: str
    source: TraceSource
    join: TraceJoin
    plans: list[TracePlan]


class CompareRequest(BaseModel):
    strategies: list[StrategyKey]
    advice: bool = False


class CompareOut(BaseModel):
    results: list[StrategyReport]
    advisory: Any = None


class CustomSqlRequest(BaseModel):
    sql: str = Field(max_length=40_000)


class CustomSqlTotals(BaseModel):
    source_cents: Cents | None
    reported_cents: Cents
    difference_cents: Cents


class CustomSqlMismatch(BaseModel):
    order_key: str | None
    result_rows: int
    contributions: list[Cents | None]
    order_id: str
    source_cents: Cents | None
    reported_cents: Cents | None
    difference_cents: Cents | None
    reason: str


class CustomSqlOut(BaseModel):
    label: str
    columns: list[str]
    elapsed_ms: float
    rows_returned: int
    totals: CustomSqlTotals
    checks: list[CheckOut]
    passed: bool
    mismatch_total: int
    mismatches: list[CustomSqlMismatch]


class SqlPreset(BaseModel):
    key: str
    label: str
    why: str
    sql: str


class RepairSqlRequest(BaseModel):
    sql: str = Field(max_length=40_000)
    consent: bool = False
