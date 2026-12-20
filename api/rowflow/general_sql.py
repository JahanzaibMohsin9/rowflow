"""Sandboxed verification of a user or model SQL query against a general
any-table run's independent pre-join oracle, plus the verified export.

Guardrails are the exact ones from custom_sql.py: validate_sql (size cap,
keyword/function denylist on comment- and literal-stripped SQL, DuckDB's own
parser must see exactly one SELECT) and _execute (run lock, always-rolled-
back transaction, 5 s interrupt, row cap). Tables hold raw VARCHAR text in a
DuckDB connection with external access and extensions disabled.

Checks per key: key_set, one_row_per_key, metric_per_key for every declared
metric (exact integer, NULL != 0), passthrough_columns and global_total.
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from . import __version__
from .custom_sql import _execute, validate_sql
from .errors import InvalidInput, RunBlocked
from .general_runs import GeneralRun
from .money import cents_json
from .verify import _check, _same

MISMATCH_LIST = 50


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _as_scaled(value: Any, output_col: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise InvalidInput(
            f"{output_col} must be whole integer scaled units", field="sql", column=output_col
        )
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal) and value.is_finite() and value == value.to_integral_value():
        return int(value)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    raise InvalidInput(
        f"{output_col} must be whole integer scaled units; wrap it in CAST(... AS BIGINT)",
        field="sql",
        column=output_col,
    )


def check_general_sql(run: GeneralRun, sql: str) -> dict[str, Any]:
    query = validate_sql(sql)
    columns, raw, elapsed_ms = _execute(run, query)  # type: ignore[arg-type]
    index = {name.lower(): i for i, name in enumerate(columns)}
    oracle = run.oracle
    contract = run.contract
    outputs = [m.output_col for m in contract.metrics]
    required = [contract.grain_key, *outputs, *contract.passthrough_cols]
    missing = [c for c in required if c not in index]
    if missing:
        raise InvalidInput(
            "the query must return columns named " + ", ".join(required),
            field="sql",
            fields=missing,
            columns=columns,
        )

    key_i = index[contract.grain_key]
    parsed: list[tuple[str | None, dict[str, int | None], dict[str, str | None]]] = []
    for r in raw:
        raw_key = r[key_i]
        key = None if raw_key is None else str(raw_key)
        metrics = {out: _as_scaled(r[index[out]], out) for out in outputs}
        passthrough = {
            col: (None if r[index[col]] is None else str(r[index[col]]))
            for col in contract.passthrough_cols
        }
        parsed.append((key, metrics, passthrough))

    by_key: dict[str | None, tuple[dict[str, int | None], dict[str, str | None]]] = {}
    split: dict[str | None, list[tuple]] = {}
    for row in parsed:
        key = row[0]
        if key in by_key:
            split.setdefault(key, [by_key[key]]).append((row[1], row[2]))
        else:
            by_key[key] = (row[1], row[2])
    duplicates = sorted(str(k) for k in split)
    for key, parts in split.items():
        merged: dict[str, int | None] = {}
        for out in outputs:
            values = [p[0][out] for p in parts if p[0][out] is not None]
            merged[out] = sum(values) if values else None
        by_key[key] = (merged, parts[0][1])

    checks = []
    extra = sorted(str(k) for k in set(by_key) - set(oracle.keys) if k is not None)
    absent = sorted(set(oracle.keys) - set(by_key))
    null_keys = ["NULL"] if None in by_key else []
    checks.append(
        _check(
            "key_set",
            f"Result contains exactly the {contract.grain_key} keys of {contract.grain_table}",
            absent + extra + null_keys,
        )
    )
    row_count_bad = (
        ["row count differs from key count"]
        if len(parsed) != len(oracle.keys) and not duplicates
        else []
    )
    checks.append(
        _check("one_row_per_key", "One result row per grain key", duplicates + row_count_bad)
    )

    reasons: dict[str, str] = {}
    for key in absent:
        reasons[key] = "grain key missing from the result"
    for key in extra + null_keys:
        reasons.setdefault(key, "row for a key that is not in the grain table")
    for key in duplicates:
        reasons.setdefault(key, "duplicate result rows for one key")

    metric_bad: dict[str, list[str]] = {}
    for spec in contract.metrics:
        out = spec.output_col
        bad: list[str] = []
        for key in oracle.keys:
            if key not in by_key:
                continue
            expected = oracle.metrics[out][key]
            got = by_key[key][0][out]
            if not _same(got, expected):
                bad.append(key)
                if expected is None:
                    reasons.setdefault(
                        key, f"{out}: no matching fact rows, total must be NULL, not a number"
                    )
                elif got is None:
                    reasons.setdefault(key, f"{out}: expected a total but the query returned NULL")
                else:
                    reasons.setdefault(key, f"{out} differs from the source records")
        metric_bad[out] = bad
        checks.append(
            _check(
                f"metric_per_key:{out}",
                f"{out} per {contract.grain_key} matches the independent total",
                bad,
            )
        )

    if contract.passthrough_cols:
        pass_bad: list[str] = []
        for key in oracle.keys:
            if key not in by_key:
                continue
            for col in contract.passthrough_cols:
                expected = oracle.passthrough[col][key]
                got = by_key[key][1][col]
                if got is None or got.strip() != expected.strip():
                    if key not in pass_bad:
                        pass_bad.append(key)
                    reasons.setdefault(
                        key, f"passthrough column {col} differs from the grain table"
                    )
        checks.append(
            _check(
                "passthrough_columns",
                "Passthrough columns match the grain table for every key",
                pass_bad,
            )
        )

    totals: dict[str, dict[str, Any]] = {}
    for spec in contract.metrics:
        out = spec.output_col
        reported = sum(v[0][out] for v in by_key.values() if v[0][out] is not None)
        expected = oracle.global_totals[out]
        checks.append(
            _check(
                f"global_total:{out}",
                f"Grand total of {out} matches the independent total",
                [] if reported == expected else ["global total"],
            )
        )
        totals[out] = {
            "expected": cents_json(expected),
            "reported": cents_json(reported),
            "difference": cents_json(reported - expected),
        }

    source_keys = set(oracle.keys)

    def drift(key: str) -> tuple[int, str]:
        row = by_key.get(key)
        total = 0
        if row is not None and key in source_keys:
            for out in outputs:
                total += abs((row[0][out] or 0) - (oracle.metrics[out][key] or 0))
        return (-total, key)

    mismatches = []
    for key in sorted(reasons, key=drift)[:MISMATCH_LIST]:
        row = by_key.get(key)
        metric_detail = {}
        for out in outputs:
            expected = oracle.metrics[out].get(key)
            got = row[0][out] if row else None
            metric_detail[out] = {
                "expected": cents_json(expected),
                "got": cents_json(got),
                "difference": (
                    None if got is None or expected is None else cents_json(got - expected)
                ),
            }
        pass_detail = {}
        for col in contract.passthrough_cols:
            pass_detail[col] = {
                "expected": oracle.passthrough[col].get(key),
                "got": row[1][col] if row else None,
            }
        mismatches.append(
            {
                "grain_key": key,
                "result_rows": len(split[key]) if key in split else int(row is not None),
                "reason": reasons[key],
                "metrics": metric_detail,
                "passthrough": pass_detail,
            }
        )

    check_dicts = [c.as_dict() for c in checks]
    passed = all(c["passed"] for c in check_dicts)
    return {
        "label": "General SQL",
        "grain_key": contract.grain_key,
        "columns": columns,
        "elapsed_ms": elapsed_ms,
        "rows_returned": len(parsed),
        "checks": check_dicts,
        "passed": passed,
        "mismatch_total": len(reasons),
        "mismatches": mismatches,
        "totals": totals,
    }


# ------------------------------------------------------------------ export


def _metric_cte(spec, alias: str) -> str:
    where = ""
    if spec.filter_col is not None:
        where = f"\n  WHERE {_quote(spec.filter_col)} = {_literal(spec.filter_value or '')}"
    return (
        f"{alias} AS (\n"
        f"  SELECT {_quote(spec.key_col)} AS k,\n"
        f"         SUM(CAST(CAST({_quote(spec.amount_col)} AS DECIMAL(32, 13)) * {spec.scale}"
        f" AS BIGINT)) AS v\n"
        f"  FROM {_quote(spec.table)}{where}\n"
        f"  GROUP BY {_quote(spec.key_col)}\n"
        f")"
    )


def assertion_sql(run: GeneralRun) -> str:
    """Standalone conservation assertion computed from the loaded input
    tables (never from the report). Returns zero rows when `reported` is
    correct; every other row is (key, failure)."""
    c = run.contract
    gk = _quote(c.grain_key)
    ctes = [_metric_cte(m, f"exp_m{i}") for i, m in enumerate(c.metrics)]
    parts: list[str] = []
    parts.append(
        f"SELECT g.{gk} AS k, 'grain key missing from the report' AS failure\n"
        f"  FROM {_quote(c.grain_table)} g\n"
        f"  WHERE NOT EXISTS (SELECT 1 FROM reported r WHERE CAST(r.{gk} AS VARCHAR) = g.{gk})"
    )
    parts.append(
        f"SELECT DISTINCT CAST(r.{gk} AS VARCHAR) AS k,"
        f" 'report row for a key that is not in the grain table' AS failure\n"
        f"  FROM reported r\n"
        f"  WHERE NOT EXISTS (SELECT 1 FROM {_quote(c.grain_table)} g"
        f" WHERE g.{gk} = CAST(r.{gk} AS VARCHAR))"
    )
    parts.append(
        f"SELECT CAST({gk} AS VARCHAR) AS k, 'duplicate report rows for one key' AS failure\n"
        f"  FROM reported GROUP BY {gk} HAVING COUNT(*) > 1"
    )
    for i, spec in enumerate(c.metrics):
        out = _quote(spec.output_col)
        parts.append(
            f"SELECT g.{gk} AS k,\n"
            f"       '{spec.output_col} differs from the source records' AS failure\n"
            f"  FROM {_quote(c.grain_table)} g\n"
            f"  LEFT JOIN exp_m{i} m ON m.k = g.{gk}\n"
            f"  WHERE EXISTS (SELECT 1 FROM reported r WHERE CAST(r.{gk} AS VARCHAR) = g.{gk})\n"
            f"    AND (SELECT SUM(r.{out}) FROM reported r"
            f" WHERE CAST(r.{gk} AS VARCHAR) = g.{gk}) IS DISTINCT FROM m.v"
        )
    for col in c.passthrough_cols:
        qc = _quote(col)
        parts.append(
            f"SELECT g.{gk} AS k, 'passthrough column {col} differs from the grain table'"
            f" AS failure\n"
            f"  FROM {_quote(c.grain_table)} g\n"
            f"  JOIN reported r ON CAST(r.{gk} AS VARCHAR) = g.{gk}\n"
            f"  WHERE CAST(r.{qc} AS VARCHAR) IS DISTINCT FROM g.{qc}"
        )
    parts.append(
        "SELECT 'replay' AS k, 'the reported view is empty; nothing was verified' AS failure\n"
        "  WHERE NOT EXISTS (SELECT 1 FROM reported)"
    )
    parts.append(
        f"SELECT 'input' AS k, 'the {c.grain_table} table is empty; nothing was verified'"
        f" AS failure\n  WHERE NOT EXISTS (SELECT 1 FROM {_quote(c.grain_table)})"
    )
    body = "\nUNION ALL\n".join(parts)
    return (
        "-- Returns ZERO rows when the `reported` view is correct for the loaded\n"
        "-- input: exactly one row per grain key, every metric equal to the sum\n"
        "-- of its source records (NULL when there are none, never 0), and every\n"
        "-- passthrough column identical to the grain table.\n"
        "WITH " + ",\n".join(ctes) + "\n" + body + ";\n"
    )


def load_example_sql(run: GeneralRun) -> str:
    lines = [
        "-- Example load into a fresh DuckDB from your CSV files (rename them",
        "-- <table>.csv as below; all columns stay text so leading zeros survive):",
    ]
    for name, table in run.tables.items():
        cols = ", ".join(_quote(c) for c in table.columns)
        select = ", ".join(_quote(o) for o in table.original_columns)
        lines.append(
            f"--   INSERT INTO {_quote(name)} ({cols})\n"
            f"--     SELECT {select} FROM read_csv('{name}.csv', header = true,"
            f" all_varchar = true);"
        )
    return "\n".join(lines) + "\n"


def build_general_export(run: GeneralRun, sql: str) -> tuple[str, bytes]:
    """Zip for a query that passes every oracle check."""
    result = check_general_sql(run, sql)
    if not result["passed"]:
        failed = [c["name"] for c in result["checks"] if not c["passed"]]
        raise RunBlocked(
            "Export requires a query that passes every conservation check",
            reason="checks_failed",
            failed_checks=failed,
        )
    run.last_verified_sql = sql
    generated_at = datetime.now(UTC).isoformat(timespec="seconds")
    ddl = ["-- Input tables (raw text columns, exactly as loaded from CSV):"]
    for name, table in run.tables.items():
        cols = ", ".join(f"{_quote(c)} VARCHAR" for c in table.columns)
        ddl.append(f"CREATE TABLE IF NOT EXISTS {_quote(name)} ({cols});")
    repaired = (
        f"-- repaired.sql — generated by RowFlow {__version__} at {generated_at}\n"
        f"-- General conservation run: grain {run.contract.grain_table}."
        f"{run.contract.grain_key}\n\n"
        + "\n".join(ddl)
        + "\n\n"
        + load_example_sql(run)
        + "\n-- The verified report query (one row per grain key):\n"
        + "CREATE VIEW reported AS\n"
        + sql.strip().rstrip(";")
        + ";\n"
    )
    assertion = (
        f"-- assert_conservation.sql — generated by RowFlow {__version__}\n"
        "-- Replay after loading data and creating the `reported` view from\n"
        "-- repaired.sql. Zero rows means every grain key reconciles.\n\n"
        + assertion_sql(run)
    )
    report = json.dumps(
        {
            "version": __version__,
            "generated_at": generated_at,
            "kind": "general_conservation",
            "contract": run.contract.as_dict(),
            "tables": [
                {"name": name, "rows": len(t.rows), "columns": list(t.columns)}
                for name, t in run.tables.items()
            ],
            "oracle": run.oracle.summary(),
            "sql": sql,
            "elapsed_ms": result["elapsed_ms"],
            "checks": result["checks"],
            "totals": result["totals"],
            "replay": {
                "tool": "duckdb",
                "steps": [
                    "duckdb replay.db",
                    ".read repaired.sql",
                    "load your CSVs into the tables",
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
        bundle.writestr("reconciliation_report.json", report)
    return "rowflow_general_export.zip", buffer.getvalue()
