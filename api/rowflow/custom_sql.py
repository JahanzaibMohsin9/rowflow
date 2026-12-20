"""Sandboxed "Test custom SQL": check a user-written report query against
the independent Python reference, with no model call and no export.

The query runs in the run's own DuckDB connection, which already has
external access and extension loading disabled. On top of that, layered
guards apply before and during execution:

1. size cap, then a denylist of statement keywords and table/system
   functions checked on the SQL with comments and string literals removed;
2. DuckDB's own parser must see exactly ONE statement of type SELECT;
3. execution happens inside a transaction that is ALWAYS rolled back, under
   the run lock, with an interrupt timer and a result row cap.

The result is verified per order against `run.reference`: order set, one
row per order, amount per order (NULL is never zero), optional item and
payment counts, and the grand total. Every failure names order IDs and the
exact cent drift.
"""

from __future__ import annotations

import re
import threading
import time
from decimal import Decimal
from typing import Any

import duckdb

from .errors import InvalidInput
from .money import cents_json
from .runs import Run
from .verify import Check, _check, _same

MAX_SQL_CHARS = 20_000
TIMEOUT_S = 5.0
ROW_CAP = 300_000  # above the 250k-orders ingestion limit
MISMATCH_LIST = 50

FORBIDDEN_KEYWORDS = frozenset(
    ["insert", "update", "delete", "drop", "create", "alter", "copy", "attach", "detach", "pragma", "call", "install", "load", "set", "reset", "export", "import", "checkpoint", "vacuum", "truncate", "merge", "grant", "revoke", "begin", "commit", "rollback", "abort", "use", "transaction", "prepare", "execute", "deallocate", "summarize", "describe", "show"]
)
FORBIDDEN_FUNCTIONS = frozenset(
    ["query", "query_table", "read_csv", "read_csv_auto", "read_parquet", "parquet_scan", "read_json", "read_json_auto", "read_json_objects", "read_ndjson", "read_text", "read_blob", "glob", "sniff_csv", "getenv", "set_variable", "getvariable"]
)

_COMMENTS = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
_LITERALS = re.compile(r"'(?:[^']|'')*'")
_QUOTED_IDENT = re.compile(r'"(?:[^"]|"")*"')
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

REQUIRED = ("order_id", "paid_cents")
OPTIONAL = ("item_count", "payment_count")


def _code_only(sql: str) -> str:
    """The SQL with comments, string literals and quoted identifiers
    blanked, so keywords are only matched in actual code."""
    stripped = _COMMENTS.sub(" ", sql)
    stripped = _LITERALS.sub("''", stripped)
    return _QUOTED_IDENT.sub('""', stripped)


def validate_sql(sql: str) -> str:
    """Return the query to execute, or raise InvalidInput with a reason."""
    if not isinstance(sql, str) or not sql.strip():
        raise InvalidInput("enter a SELECT query", field="sql")
    if len(sql) > MAX_SQL_CHARS:
        raise InvalidInput(
            f"query is longer than {MAX_SQL_CHARS:,} characters", field="sql"
        )
    if "\x00" in sql:
        raise InvalidInput("query contains a NUL character", field="sql")

    code = _code_only(sql)
    words = [w.lower() for w in _WORD.findall(code)]
    if not words or words[0] not in ("select", "with"):
        raise InvalidInput("only a read-only SELECT (or WITH … SELECT) query is allowed", field="sql")
    bad = sorted(set(words) & FORBIDDEN_KEYWORDS)
    if bad:
        raise InvalidInput(
            "keyword not allowed in a read-only check: " + ", ".join(w.upper() for w in bad),
            field="sql",
        )
    for name in FORBIDDEN_FUNCTIONS:
        if re.search(rf"\b{name}\s*\(", code, re.IGNORECASE):
            raise InvalidInput(f"function not allowed: {name}()", field="sql")
    body = sql.strip()
    if ";" in _code_only(body).rstrip().rstrip(";"):
        raise InvalidInput("only one statement is allowed", field="sql")
    body = body.rstrip().rstrip(";").rstrip()

    try:
        statements = duckdb.extract_statements(body)
    except duckdb.Error as exc:
        raise InvalidInput(_short(exc), field="sql") from None
    if len(statements) != 1:
        raise InvalidInput("only one statement is allowed", field="sql")
    if statements[0].type != duckdb.StatementType.SELECT:
        raise InvalidInput("only a read-only SELECT query is allowed", field="sql")
    return body


def _short(exc: Exception) -> str:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return text[:300]


def _execute(run: Run, sql: str) -> tuple[list[str], list[tuple], float]:
    with run.lock:
        db = run.db
        timer = threading.Timer(TIMEOUT_S, db.interrupt)
        started = time.perf_counter()
        db.execute("BEGIN TRANSACTION")
        try:
            timer.start()
            cursor = db.execute(sql)
            columns = [d[0] for d in cursor.description or []]
            if len({name.lower() for name in columns}) != len(columns):
                raise InvalidInput(
                    "Duplicate output column names. Give each column a unique alias.", field="sql"
                )
            rows = cursor.fetchmany(ROW_CAP + 1)
        except duckdb.InterruptException:
            raise InvalidInput(
                f"query exceeded the {TIMEOUT_S:g} s time limit", field="sql"
            ) from None
        except duckdb.Error as exc:
            raise InvalidInput(_short(exc), field="sql") from None
        finally:
            timer.cancel()
            elapsed = (time.perf_counter() - started) * 1000
            # Always roll back: even if something slipped past every guard,
            # the run's tables are left exactly as loaded.
            try:
                db.execute("ROLLBACK")
            except duckdb.Error:
                pass
    if len(rows) > ROW_CAP:
        raise InvalidInput(
            f"query returned more than {ROW_CAP:,} rows", field="sql"
        )
    return columns, rows, round(elapsed, 2)


def _as_cents(value: Any, order_id: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise InvalidInput("paid_cents must be integer cents", field="sql", order_id=order_id)
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal) and value == value.to_integral_value():
        return int(value)
    raise InvalidInput(
        "paid_cents must be whole integer cents; wrap it in CAST(... AS BIGINT)",
        field="sql",
    )


def _as_count(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, Decimal) and value == value.to_integral_value():
        return int(value)
    return None


def check_custom_sql(run: Run, sql: str) -> dict[str, Any]:
    query = validate_sql(sql)
    columns, raw, elapsed_ms = _execute(run, query)

    index = {name.lower(): i for i, name in enumerate(columns)}
    missing = [c for c in REQUIRED if c not in index]
    if missing:
        raise InvalidInput(
            "the query must return columns named order_id and paid_cents",
            field="sql",
            fields=missing,
            columns=columns,
        )

    ref = run.reference
    rows: list[tuple[str | None, int | None, int | None, int | None]] = []
    for r in raw:
        oid = r[index["order_id"]]
        order_id = None if oid is None else str(oid)
        rows.append(
            (
                order_id,
                _as_cents(r[index["paid_cents"]], order_id or ""),
                _as_count(r[index["item_count"]]) if "item_count" in index else None,
                _as_count(r[index["payment_count"]]) if "payment_count" in index else None,
            )
        )

    by_id: dict[str | None, tuple] = {}
    # Retain every contribution for split results. Compare their SQL-style
    # sum (including all-NULL groups) without excusing duplicate order rows.
    split: dict[str | None, list[tuple]] = {}
    for row in rows:
        oid = row[0]
        if oid in by_id:
            split.setdefault(oid, [by_id[oid]]).append(row)
        else:
            by_id[oid] = row
    duplicates = sorted(str(oid) for oid in split)
    for oid, parts in split.items():
        amounts = [r[1] for r in parts if r[1] is not None]
        # An optional count is ambiguous when the rows disagree.
        counts = [parts[0][i] if all(r[i] == parts[0][i] for r in parts) else None
                  for i in (2, 3)]
        by_id[oid] = (oid, sum(amounts) if amounts else None, *counts)

    checks: list[Check] = []
    extra = sorted(str(k) for k in set(by_id) - set(ref.orders))
    absent = sorted(set(ref.orders) - set(by_id))
    checks.append(
        _check("order_set", "Result contains exactly the source orders", absent + extra)
    )
    checks.append(
        _check(
            "one_row_per_order",
            "One result row per order",
            duplicates,
        )
    )
    reasons: dict[str, str] = {}
    for oid in absent:
        reasons[oid] = "order missing from the result"
    for oid in extra:
        reasons.setdefault(oid, "row for an order that is not in the orders table")
    for oid in duplicates:
        reasons.setdefault(oid, "duplicate result rows for one order")

    amount_bad: list[str] = []
    for f in ref.orders.values():
        if f.order_id not in by_id:
            continue
        got = by_id[f.order_id][1]
        if not _same(got, f.paid_cents):
            amount_bad.append(f.order_id)
            if f.paid_cents is None:
                reasons.setdefault(f.order_id, "no payment records: total must be NULL, not a number")
            elif got is None:
                reasons.setdefault(f.order_id, "paid order reported as NULL")
            else:
                reasons.setdefault(f.order_id, "payment total differs from the source records")
    checks.append(
        _check(
            "amount_per_order",
            "Payment amount per order matches the independent total",
            amount_bad,
        )
    )
    if "item_count" in index:
        bad = [
            f.order_id
            for f in ref.orders.values()
            if f.order_id in by_id and by_id[f.order_id][2] != f.item_count
        ]
        for oid in bad:
            reasons.setdefault(oid, "item count differs from the source")
        checks.append(_check("item_count", "Item count per order matches the source", bad))
    if "payment_count" in index:
        bad = [
            f.order_id
            for f in ref.orders.values()
            if f.order_id in by_id and by_id[f.order_id][3] != f.payment_count
        ]
        for oid in bad:
            reasons.setdefault(oid, "payment record count differs from the source")
        checks.append(
            _check(
                "payment_count",
                "Payment record count per order matches the source",
                bad,
            )
        )

    reported = sum(r[1] for r in rows if r[1] is not None)
    checks.append(
        _check(
            "global_cents",
            "Grand total matches the source payment total in cents",
            [] if reported == ref.global_paid_cents else ["global total"],
        )
    )

    def drift(oid: str) -> tuple[int, str]:
        f = ref.orders.get(oid)
        got = by_id.get(oid, (None, None))[1]
        source = f.paid_cents if f else None
        diff = (got or 0) - (source or 0)
        return (-abs(diff), oid)

    ordered = sorted(reasons, key=drift)
    mismatches = []
    for oid in ordered[:MISMATCH_LIST]:
        f = ref.orders.get(oid)
        source = f.paid_cents if f else None
        row = by_id.get(oid)
        got = row[1] if row else None
        mismatches.append(
            {
                "order_id": oid,
                "order_key": run.order_key(oid) if f else None,
                "result_rows": len(split[oid]) if oid in split else int(row is not None),
                "contributions": [
                    cents_json(value)
                    for value in sorted(
                        (part[1] for part in split.get(oid, [])),
                        key=lambda v: (v is None, v or 0),
                    )[:4]
                ],
                "source_cents": cents_json(source),
                "reported_cents": cents_json(got),
                "difference_cents": (
                    None if got is None or source is None else cents_json(got - source)
                ),
                "reason": reasons[oid],
            }
        )

    check_dicts = [c.as_dict() for c in checks]
    return {
        "label": "Custom SQL",
        "columns": columns,
        "elapsed_ms": elapsed_ms,
        "rows_returned": len(rows),
        "totals": {
            "source_cents": cents_json(ref.global_paid_cents),
            "reported_cents": cents_json(reported),
            "difference_cents": cents_json(reported - ref.global_paid_cents),
        },
        "checks": check_dicts,
        "passed": all(c["passed"] for c in check_dicts),
        "mismatch_total": len(reasons),
        "mismatches": mismatches,
    }


# Realistic analyst mistakes, written against the run's loaded tables:
# orders(order_id), items(order_id, item_id), payments(order_id, payment_id, cents).
_GROUPED = """WITH pay AS (
  SELECT order_id, SUM(cents) AS paid_cents, COUNT(*) AS payment_count
  FROM payments GROUP BY order_id
),
it AS (
  SELECT order_id, COUNT(*) AS item_count FROM items GROUP BY order_id
)"""

PRESETS: list[dict[str, str]] = [
    {
        "key": "inner_join",
        "label": "INNER JOIN drops orders without items",
        "why": "An inner join to items silently removes orders that have payments but no item rows.",
        "sql": _GROUPED
        + """
SELECT o.order_id, pay.paid_cents, it.item_count,
       COALESCE(pay.payment_count, 0) AS payment_count
FROM orders o
JOIN it ON it.order_id = o.order_id  -- INNER JOIN
LEFT JOIN pay ON pay.order_id = o.order_id""",
    },
    {
        "key": "coalesce_zero",
        "label": "COALESCE(SUM, 0) turns missing payments into 0",
        "why": "An unpaid order has no payment total; reporting 0 hides that the money was never recorded.",
        "sql": _GROUPED
        + """
SELECT o.order_id, COALESCE(pay.paid_cents, 0) AS paid_cents,
       COALESCE(it.item_count, 0) AS item_count,
       COALESCE(pay.payment_count, 0) AS payment_count
FROM orders o
LEFT JOIN it ON it.order_id = o.order_id
LEFT JOIN pay ON pay.order_id = o.order_id""",
    },
    {
        "key": "sum_distinct",
        "label": "SUM(DISTINCT) drops equal payments",
        "why": "Two separate payments of the same amount collapse into one.",
        "sql": """SELECT o.order_id, SUM(DISTINCT p.cents) AS paid_cents,
       COUNT(p.payment_id) AS payment_count
FROM orders o
LEFT JOIN payments p ON p.order_id = o.order_id
GROUP BY o.order_id""",
    },
    {
        "key": "ungrouped_cte",
        "label": "Ungrouped CTE join repeats payments per item",
        "why": "Counts use DISTINCT and look right, but each payment is summed once per item line.",
        "sql": """WITH line_items AS (
  SELECT order_id, item_id FROM items  -- not grouped by order
)
SELECT o.order_id, SUM(p.cents) AS paid_cents,
       COUNT(DISTINCT i.item_id) AS item_count,
       COUNT(DISTINCT p.payment_id) AS payment_count
FROM orders o
LEFT JOIN line_items i ON i.order_id = o.order_id
LEFT JOIN payments p ON p.order_id = o.order_id
GROUP BY o.order_id""",
    },
    {
        "key": "group_by_payment_id",
        "label": "GROUP BY adds payment_id (one row per payment)",
        "why": "Grouping by payment ID splits one order into multiple rows. The total still balances.",
        "sql": """SELECT o.order_id, SUM(p.cents) AS paid_cents
FROM orders o
LEFT JOIN payments p ON p.order_id = o.order_id
GROUP BY o.order_id, p.payment_id""",
    },
]
