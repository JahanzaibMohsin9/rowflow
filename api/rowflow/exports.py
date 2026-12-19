"""Export bundle: exact SQL, a conservation assertion, a reconciliation
report and the affected orders. The assertion's expectation is computed
from orders LEFT JOIN payments — the same reference model the app verifies
against — so a broken, duplicated or truncated report cannot certify
itself. Untrusted text is CSV-quoted and formula-escaped for spreadsheets.
"""

from __future__ import annotations

import csv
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


def _ident(name: str) -> str:
    """Quote a detected source column name for the replay example."""
    return '"' + name.replace('"', '""') + '"'


LOAD_EXAMPLE_PREFIX = "--   "


def _load_example(mapping: dict[str, dict[str, str]]) -> str:
    """A runnable load example using THIS import's detected column names.
    Every column is read as text and the mapped ones are projected by name,
    so extra or reordered columns are fine and leading zeros survive. The
    validated amount converts exactly via DECIMAL(18, 2) to integer cents.
    Each statement line starts with LOAD_EXAMPLE_PREFIX so it can be
    uncommented (and is executed verbatim by the replay test)."""
    orders = mapping["orders"]
    items = mapping["items"]
    payments = mapping["payments"]
    p = LOAD_EXAMPLE_PREFIX
    amount = _ident(payments["amount"])
    return (
        "-- Example load into a fresh DuckDB using the column names detected in\n"
        "-- THIS import (yours may differ). Run from the folder holding your\n"
        "-- CSVs, renamed orders.csv / items.csv / payments.csv. All columns are\n"
        "-- read as text and only the mapped ones are used, so extra or\n"
        "-- reordered columns are fine and leading zeros survive; amounts must\n"
        "-- have at most two decimals and convert exactly to cents:\n"
        f"{p}INSERT INTO orders (order_id)\n"
        f"{p}  SELECT {_ident(orders['order_id'])}\n"
        f"{p}  FROM read_csv('orders.csv', header = true, all_varchar = true);\n"
        f"{p}INSERT INTO items (order_id, item_id)\n"
        f"{p}  SELECT {_ident(items['order_id'])}, {_ident(items['item_id'])}\n"
        f"{p}  FROM read_csv('items.csv', header = true, all_varchar = true);\n"
        f"{p}INSERT INTO payments (order_id, payment_id, cents)\n"
        f"{p}  SELECT {_ident(payments['order_id'])}, {_ident(payments['payment_id'])},\n"
        f"{p}    CAST(CAST({amount} AS DECIMAL(18, 2)) * 100 AS BIGINT)\n"
        f"{p}  FROM read_csv('payments.csv', header = true, all_varchar = true);\n"
    )


INPUT_SCHEMA = """-- Input tables (load your own CSVs; column order does not matter,
-- only these names do):
--   orders   (order_id)                       one row per order
--   items    (order_id, item_id)              one row per item line
--   payments (order_id, payment_id, cents)    cents = integer minor units (cents)

CREATE TABLE IF NOT EXISTS orders (order_id VARCHAR PRIMARY KEY);
CREATE TABLE IF NOT EXISTS items (order_id VARCHAR, item_id VARCHAR);
CREATE TABLE IF NOT EXISTS payments (
  order_id VARCHAR, payment_id VARCHAR, cents BIGINT
);
"""

ASSERTION = """-- Returns ZERO rows when the `reported` view is correct for the loaded
-- input: exactly one row per source order, each order's payment total
-- equal to the sum of its raw payment records (an order with no payment
-- records is NULL, never zero), and payment counts equal to the record
-- count. The expectation is computed from orders LEFT JOIN payments, so a
-- broken, duplicated or truncated report cannot certify itself. Each
-- failing row names the order (from whichever side) and the reason.
WITH expected AS (
  SELECT o.order_id, TRUE AS has_expected,
         SUM(p.cents) AS paid_cents,
         COUNT(p.payment_id) AS payment_count
  FROM orders o
  LEFT JOIN payments p ON p.order_id = o.order_id
  GROUP BY o.order_id
),
report_rows AS (
  SELECT order_id, TRUE AS has_report, paid_cents, payment_count,
         COUNT(*) OVER (PARTITION BY order_id) AS row_copies
  FROM reported
),
compared AS (
  SELECT
    COALESCE(r.order_id, e.order_id) AS order_id,
    CASE
      WHEN COALESCE(e.has_expected, FALSE) AND NOT COALESCE(r.has_report, FALSE)
        THEN 'order missing from the report'
      WHEN COALESCE(r.has_report, FALSE) AND NOT COALESCE(e.has_expected, FALSE)
        THEN 'report row for an order that is not in the orders table'
      WHEN r.row_copies > 1
        THEN 'duplicate report rows for one order'
      WHEN r.paid_cents IS DISTINCT FROM e.paid_cents
        THEN 'payment total differs from the source records'
      WHEN r.payment_count IS DISTINCT FROM e.payment_count
        THEN 'payment record count differs from the source'
    END AS failure
  FROM expected e
  FULL OUTER JOIN report_rows r ON r.order_id = e.order_id
)
SELECT DISTINCT order_id, failure FROM compared WHERE failure IS NOT NULL
UNION ALL
SELECT 'replay', 'the reported view is empty; nothing was verified'
  WHERE NOT EXISTS (SELECT 1 FROM reported)
UNION ALL
SELECT 'input', 'the orders table is empty; nothing was verified'
  WHERE NOT EXISTS (SELECT 1 FROM orders);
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
    """RFC-4180 CSV via csv.writer, so commas, quotes and newlines inside
    order IDs cannot break column boundaries. Text cells are formula
    escaped before quoting."""
    header = [
        "order_id",
        "items",
        "payments",
        "source_cents",
        "original_report_cents",
        "repaired_report_cents",
    ]
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)  # QUOTE_MINIMAL, \r\n line endings
    writer.writerow(header)
    for row in affected:
        writer.writerow(
            [
                ""
                if row[key] is None
                else row[key]
                if isinstance(row[key], int)
                else escape_cell(row[key])
                for key in header
            ]
        )
    return buffer.getvalue().encode("utf-8")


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
        "-- independent Python total on this input before export.\n"
        f"-- Currency: {run.currency} (amounts stored as integer cents).\n\n"
        + INPUT_SCHEMA
        + "\n"
        + _load_example(run.ingested.mapping)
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
                "currency": run.currency,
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


def load_statements(repaired_sql: str) -> list[str]:
    """The commented load example from an exported repaired.sql, uncommented
    and split into its three INSERT statements (orders, items, payments)."""
    lines = repaired_sql.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.startswith("-- Example load"))
    except StopIteration:
        raise ValueError("repaired.sql has no example load block") from None
    body: list[str] = []
    for line in lines[start + 1 :]:
        if not line.startswith("--"):
            break
        if line.startswith(LOAD_EXAMPLE_PREFIX):
            body.append(line[len(LOAD_EXAMPLE_PREFIX) :])
    statements = [s.strip() for s in "\n".join(body).split(";") if s.strip()]
    if [s.split()[2] for s in statements] != ["orders", "items", "payments"]:
        raise ValueError("unexpected load example in repaired.sql")
    return statements
