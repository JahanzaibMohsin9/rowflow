"""Export bundle: exact SQL, a conservation assertion, a reconciliation
report and the affected orders. The assertion is written against the input
tables directly, not against the repaired query, so a broken repair cannot
certify itself. Untrusted text is formula-escaped for spreadsheets.
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime
from typing import Any

from . import __version__
from .errors import RunBlocked
from .money import cents_json
from .reference import Reference
from .reports import strategy_rows
from .runs import Run
from .strategies import BASELINE, Strategy, get_strategy

# Columns a spreadsheet could interpret as a formula.
_FORMULA_CHARS = ("=", "+", "-", "@", "\t", "\r")


def escape_cell(value: str) -> str:
    """Neutralize spreadsheet formula injection in untrusted text."""
    stripped = value.lstrip()
    if stripped.startswith(_FORMULA_CHARS) and stripped != "":
        return "'" + value
    return value


INPUT_SCHEMA = """-- Input tables (load your own CSVs; column order does not matter,
-- only these names do):
--   orders   (order_id)                       one row per order
--   items    (order_id, item_id)              one row per item line
--   payments (order_id, payment_id, cents)    cents = integer BRL cents

CREATE TABLE IF NOT EXISTS orders (order_id VARCHAR PRIMARY KEY);
CREATE TABLE IF NOT EXISTS items (order_id VARCHAR, item_id VARCHAR);
CREATE TABLE IF NOT EXISTS payments (
  order_id VARCHAR, payment_id VARCHAR, cents BIGINT
);

-- Example load into a fresh DuckDB (adjust file names):
-- INSERT INTO orders   SELECT order_id FROM read_csv_auto('orders.csv');
-- INSERT INTO items    SELECT order_id, order_item_id FROM read_csv_auto('items.csv');
-- INSERT INTO payments SELECT order_id, payment_sequential,
--   CAST(round(payment_value * 100) AS BIGINT) FROM read_csv_auto('payments.csv');
"""

ASSERTION = """-- Returns ZERO rows when every order's reported payment total equals the
-- sum of its raw payment records (missing payments stay NULL, never zero).
-- This assertion is computed from the payments table directly, so it also
-- fails when the repaired query above is wrong.
WITH expected AS (
  SELECT order_id, SUM(cents) AS paid_cents, COUNT(*) AS payment_count
  FROM payments GROUP BY order_id
)
SELECT r.order_id, r.paid_cents, e.paid_cents AS expected_cents,
       e.payment_count AS expected_payments
FROM reported r
FULL OUTER JOIN expected e ON e.order_id = r.order_id
-- IS DISTINCT FROM covers: wrong amount, NULL vs value (missing payment
-- turned into zero, or a payment recorded for an order the report drops).
WHERE r.paid_cents IS DISTINCT FROM e.paid_cents;
"""


def _require_exportable(run: Run, strategy_key: str) -> Strategy:
    if run.blocked:
        raise RunBlocked(
            "Export is blocked for this run's data",
            reason=run.blocked,
        )
    strategy = get_strategy(strategy_key)
    report = run.results.get(strategy_key)
    if report is None:
        raise RunBlocked(
            f"Strategy {strategy_key} has not been compared on this run yet",
            reason="not_executed",
            strategy=strategy_key,
        )
    if not report["passed"]:
        failed = [c["name"] for c in report["checks"] if not c["passed"]]
        raise RunBlocked(
            "Export requires a strategy that passes every check on this input",
            reason="checks_failed",
            strategy=strategy_key,
            failed_checks=failed,
        )
    return strategy


def _affected_orders(run: Run, strategy_key: str) -> list[dict[str, Any]]:
    """Orders whose total was wrong in the original (naive) report, with
    the repaired strategy's total for each."""
    baseline = strategy_rows(run, BASELINE)
    repaired = strategy_rows(run, strategy_key)
    affected: list[dict[str, Any]] = []
    for facts in run.reference.orders.values():
        naive = baseline.get(facts.order_id)
        reported = naive[1] if naive else None
        if reported == facts.paid_cents:
            continue
        fixed = repaired.get(facts.order_id)
        affected.append(
            {
                "order_id": facts.order_id,
                "items": facts.item_count,
                "payments": facts.payment_count,
                "source_cents": facts.paid_cents,
                "original_report_cents": reported,
                "repaired_report_cents": fixed[1] if fixed else None,
            }
        )
    return affected


def _csv_bytes(affected: list[dict[str, Any]]) -> bytes:
    header = [
        "order_id",
        "items",
        "payments",
        "source_cents",
        "original_report_cents",
        "repaired_report_cents",
    ]
    lines = [",".join(header)]
    for row in affected:
        cells = []
        for key in header:
            value = row[key]
            if value is None:
                cells.append("")
            elif isinstance(value, int):
                cells.append(str(value))
            else:
                cells.append(escape_cell(value))
        lines.append(",".join(cells))
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def build_export(run: Run, strategy_key: str) -> tuple[str, bytes]:
    """Build the zip for one strategy. Returns (filename, zip bytes)."""
    strategy = _require_exportable(run, strategy_key)
    report = run.results[strategy_key]
    ref: Reference = run.reference
    affected = _affected_orders(run, strategy_key)

    generated_at = datetime.now(UTC).isoformat(timespec="seconds")

    repaired = (
        f"-- repaired.sql — generated by RowFlow {__version__} at {generated_at}\n"
        f"-- Strategy: {strategy.label} ({strategy.key}) — verified against an\n"
        "-- independent Python total on this input before export.\n\n"
        + INPUT_SCHEMA
        + "\n-- The repaired report query (one row per order):\n"
        + "CREATE VIEW reported AS\n"
        + strategy.sql
        + ";\n"
    )
    assertion = (
        f"-- assert_conservation.sql — generated by RowFlow {__version__}\n"
        "-- Replay after loading data and creating the `reported` view from\n"
        "-- repaired.sql. Zero rows means every order reconciles.\n\n"
        + ASSERTION
    )

    report_json = json.dumps(
        {
            "version": __version__,
            "generated_at": generated_at,
            "contract": {
                "metric": "payments_per_order",
                "grain": "one row per order",
                "currency": "BRL",
                "definition": (
                    "sum of recorded payment records per order; an order with no "
                    "payment records reports NULL, never zero"
                ),
            },
            "input": {
                "counts": {
                    "orders": ref.order_count,
                    "items": ref.item_rows,
                    "payments": ref.payment_rows,
                    "estimated_joined_rows": sum(
                        f.joined_rows for f in ref.orders.values()
                    ),
                },
                "mapping": run.ingested.mapping,
            },
            "strategy": {
                "key": strategy.key,
                "label": strategy.label,
                "provenance": report["provenance"],
                "elapsed_ms": report["elapsed_ms"],
            },
            "totals": {
                "source_cents": cents_json(ref.global_paid_cents),
                "reported_cents": report["totals"]["reported_cents"],
                "difference_cents": report["totals"]["difference_cents"],
            },
            "checks": report["checks"],
            "warnings": run.warnings,
            "affected_orders": {
                "definition": (
                    "orders whose total was wrong in the original naive report"
                ),
                "count": len(affected),
            },
            "replay": {
                "tool": "duckdb",
                "steps": [
                    "duckdb replay.db",
                    ".read repaired.sql",
                    "load your CSVs into orders / items / payments",
                    ".read assert_conservation.sql  -- must return zero rows",
                ],
            },
        },
        indent=2,
    ).encode("utf-8")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("repaired.sql", repaired)
        bundle.writestr("assert_conservation.sql", assertion)
        bundle.writestr("reconciliation_report.json", report_json)
        bundle.writestr("affected_orders.csv", _csv_bytes(affected))
    return "rowflow_export.zip", buffer.getvalue()
