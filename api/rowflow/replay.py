"""Replay an exported bundle against your CSV files in a fresh DuckDB.

    uv run --locked python -m rowflow.replay <export.zip> <csv_dir> [--break-one]

Auto-detects the bundle kind from reconciliation_report.json:

- payment mode (orders / items / payments): executes the bundle's
  repaired.sql, the ACTUAL generated load statements against
  <csv_dir>/orders.csv, items.csv and payments.csv (override with
  --orders/--items/--payments), then assert_conservation.sql.
- general any-table mode (`kind = general_conservation`): loads each table
  from <csv_dir>/<table>.csv with the bundle's own generated INSERT ... FROM
  read_csv statements, then runs its assert_conservation.sql (which also
  checks metrics, NULL semantics and passthrough columns). --break-one adds
  one scaled unit to the first non-NULL metric value of the first grain key. Prints the loaded counts and totals and
either `PASS (0 failures)` (exit 0) or every failing (order_id, failure)
row (exit 1). Usage or input errors exit 2.

--break-one simulates a report regression: it freezes the correct report,
adds one cent to one order's total and re-runs the assertion, which must
name that order. (Changing an INPUT row would not do: the `reported` view
recomputes from the inputs, so both sides would move together.)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

import duckdb

from .exports import load_statements
from .money import DEFAULT_CURRENCY, format_cents

EXIT_PASS, EXIT_FAIL, EXIT_ERROR = 0, 1, 2
FAILURE_PRINT_LIMIT = 50


def _sql_path(path: Path) -> str:
    return "'" + str(path.resolve()).replace("\\", "/").replace("'", "''") + "'"


def _bind_files(statement: str, files: dict[str, Path]) -> str:
    for role, path in files.items():
        statement = statement.replace(f"read_csv('{role}.csv'", f"read_csv({_sql_path(path)}")
    return statement


def _general_load_statements(repaired: str) -> list[str]:
    """The generated commented INSERT ... FROM read_csv statements of a
    general-mode repaired.sql, uncommented and split into statements."""
    body = [
        line[len("--   ") :]
        for line in repaired.splitlines()
        if line.startswith("--   ")
    ]
    return [stmt.strip() for stmt in "\n".join(body).split(";") if stmt.strip()]


def _replay_general(
    bundle_path: Path,
    report: dict,
    repaired: str,
    assertion: str,
    csv_dir: Path,
    break_one: bool,
) -> tuple[int, dict]:
    statements = _general_load_statements(repaired)
    if not statements:
        raise ValueError("general bundle has no load statements in repaired.sql")
    contract = report.get("contract", {})
    grain_key = contract.get("grain_key")
    outputs = [m["output_col"] for m in contract.get("metrics", [])]
    tables: list[str] = []
    bound: list[str] = []
    for stmt in statements:
        table_match = re.search(r'INSERT INTO "([^"]+)"', stmt)
        file_match = re.search(r"read_csv\('([^']+)'", stmt)
        if not table_match or not file_match:
            raise ValueError("unrecognised load statement in general bundle")
        table = table_match.group(1)
        path = csv_dir / file_match.group(1)
        if not path.is_file():
            raise ValueError(f"table CSV not found: {path}")
        tables.append(table)
        bound.append(stmt.replace(file_match.group(0), f"read_csv({_sql_path(path)}", 1))

    db = duckdb.connect(":memory:")
    try:
        db.execute(repaired)
        for stmt in bound:
            db.execute(stmt)
        counts = {
            table: db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            for table in tables
        }
        broken = None
        if break_one:
            if not outputs or not grain_key:
                raise ValueError("general bundle report has no metric columns")
            out = outputs[0]
            target = db.execute(
                f'SELECT "{grain_key}", "{out}" FROM reported'
                f' WHERE "{out}" IS NOT NULL ORDER BY "{grain_key}" LIMIT 1'
            ).fetchone()
            if target is None:
                raise ValueError("--break-one needs at least one non-NULL metric value")
            db.execute("CREATE TEMP TABLE frozen_report AS SELECT * FROM reported")
            db.execute("DROP VIEW reported")
            literal = "'" + str(target[0]).replace("'", "''") + "'"
            db.execute(
                "CREATE VIEW reported AS SELECT * REPLACE ("
                f' CASE WHEN "{grain_key}" = {literal} THEN "{out}" + 1 ELSE "{out}" END'
                f' AS "{out}") FROM frozen_report'
            )
            broken = {"grain_key": target[0], "metric": out, "was": int(target[1])}
        reported = {
            out: (
                None
                if (value := db.execute(f'SELECT SUM("{out}") FROM reported').fetchone()[0])
                is None
                else int(value)
            )
            for out in outputs
        }
        failures = [(row[0], row[1]) for row in db.execute(assertion).fetchall()]
    except duckdb.Error as exc:
        raise ValueError(f"DuckDB: {str(exc).splitlines()[0]}") from None
    finally:
        db.close()

    summary = {
        "mode": "general",
        "bundle": str(bundle_path),
        "counts": counts,
        "reported": reported,
        "broken": broken,
        "failures": [{"key": k, "failure": f} for k, f in failures],
        "passed": not failures,
    }
    return (EXIT_PASS if not failures else EXIT_FAIL), summary


def replay(
    bundle_path: Path,
    files: dict[str, Path],
    break_one: bool = False,
    csv_dir: Path | None = None,
) -> tuple[int, dict]:
    """Returns (exit_code, summary). Raises ValueError for unusable input."""
    with zipfile.ZipFile(bundle_path) as bundle:
        names = set(bundle.namelist())
        for needed in ("repaired.sql", "assert_conservation.sql"):
            if needed not in names:
                raise ValueError(f"{bundle_path.name} has no {needed}")
        repaired = bundle.read("repaired.sql").decode("utf-8")
        assertion = bundle.read("assert_conservation.sql").decode("utf-8")
        currency = DEFAULT_CURRENCY
        report: dict = {}
        if "reconciliation_report.json" in names:
            report = json.loads(bundle.read("reconciliation_report.json"))
            currency = report.get("contract", {}).get("currency", DEFAULT_CURRENCY)
    if report.get("kind") == "general_conservation":
        if csv_dir is None:
            csv_dir = next(iter(files.values())).parent if files else Path(".")
        return _replay_general(bundle_path, report, repaired, assertion, csv_dir, break_one)
    for role, path in files.items():
        if not path.is_file():
            raise ValueError(f"{role} CSV not found: {path}")

    db = duckdb.connect(":memory:")
    try:
        db.execute(repaired)
        for statement in load_statements(repaired):
            db.execute(_bind_files(statement, files))
        counts = {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("orders", "items", "payments")
        }
        source = db.execute("SELECT SUM(cents) FROM payments").fetchone()[0]
        broken = None
        if break_one:
            target = db.execute(
                "SELECT order_id, paid_cents FROM reported"
                " WHERE paid_cents IS NOT NULL ORDER BY order_id LIMIT 1"
            ).fetchone()
            if target is None:
                raise ValueError("--break-one needs at least one paid order")
            db.execute("CREATE TEMP TABLE frozen_report AS SELECT * FROM reported")
            db.execute("DROP VIEW reported")
            literal = "'" + str(target[0]).replace("'", "''") + "'"
            db.execute(
                "CREATE VIEW reported AS SELECT * REPLACE ("
                f" CASE WHEN order_id = {literal} THEN paid_cents + 1 ELSE paid_cents END"
                " AS paid_cents) FROM frozen_report"
            )
            broken = {"order_id": target[0], "was_cents": int(target[1])}
        reported = db.execute("SELECT SUM(paid_cents) FROM reported").fetchone()[0]
        failures = [(row[0], row[1]) for row in db.execute(assertion).fetchall()]
    except duckdb.Error as exc:
        raise ValueError(f"DuckDB: {str(exc).splitlines()[0]}") from None
    finally:
        db.close()

    summary = {
        "bundle": str(bundle_path),
        "currency": currency,
        "counts": counts,
        "source_cents": source,
        "reported_cents": reported,
        "broken": broken,
        "failures": [{"order_id": o, "failure": f} for o, f in failures],
        "passed": not failures,
    }
    return (EXIT_PASS if not failures else EXIT_FAIL), summary


def _print(summary: dict) -> None:
    if summary.get("mode") == "general":
        print(f"bundle   {summary['bundle']}")
        print("loaded   " + " · ".join(f"{t} {n:,}" for t, n in summary["counts"].items()))
        print("reported " + " · ".join(f"{k}={v}" for k, v in summary["reported"].items()))
        if summary["broken"]:
            b = summary["broken"]
            print(
                f"--break-one: froze the report and changed {b['grain_key']} {b['metric']}"
                f" from {b['was']} to {b['was'] + 1}"
            )
        failures = summary["failures"]
        if not failures:
            print("PASS (0 failures)")
            return
        print(f"FAIL ({len(failures):,} failure{'s' if len(failures) != 1 else ''})")
        for row in failures[:FAILURE_PRINT_LIMIT]:
            print(f"  {row['key']}\t{row['failure']}")
        if len(failures) > FAILURE_PRINT_LIMIT:
            print(f"  … {len(failures) - FAILURE_PRINT_LIMIT:,} more")
        return
    cur = summary["currency"]
    c = summary["counts"]
    print(f"bundle   {summary['bundle']}")
    print(f"loaded   {c['orders']:,} orders · {c['items']:,} item rows · {c['payments']:,} payment records")
    print(f"source   {format_cents(summary['source_cents'], cur)}")
    print(f"reported {format_cents(summary['reported_cents'], cur)}")
    if summary["broken"]:
        b = summary["broken"]
        print(
            f"--break-one: froze the report and changed order {b['order_id']} from "
            f"{format_cents(b['was_cents'], cur)} to {format_cents(b['was_cents'] + 1, cur)}"
        )
    failures = summary["failures"]
    if not failures:
        print("PASS (0 failures)")
        return
    print(f"FAIL ({len(failures):,} failure{'s' if len(failures) != 1 else ''})")
    for row in failures[:FAILURE_PRINT_LIMIT]:
        print(f"  {row['order_id']}\t{row['failure']}")
    if len(failures) > FAILURE_PRINT_LIMIT:
        print(f"  … {len(failures) - FAILURE_PRINT_LIMIT:,} more")


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        prog="python -m rowflow.replay",
        description="Replay a RowFlow export against CSV files and run its conservation assertion.",
    )
    parser.add_argument("bundle", type=Path, help="rowflow_export.zip")
    parser.add_argument("csv_dir", type=Path, help="folder with the CSV files")
    parser.add_argument("--orders", default="orders.csv", help="orders file name in csv_dir")
    parser.add_argument("--items", default="items.csv", help="items file name in csv_dir")
    parser.add_argument("--payments", default="payments.csv", help="payments file name in csv_dir")
    parser.add_argument(
        "--break-one",
        action="store_true",
        help="add one cent to one order in a frozen copy of the report; the assertion must fail",
    )
    parser.add_argument("--json", action="store_true", help="print the summary as JSON")
    args = parser.parse_args(argv)

    files = {
        "orders": args.csv_dir / args.orders,
        "items": args.csv_dir / args.items,
        "payments": args.csv_dir / args.payments,
    }
    try:
        code, summary = replay(args.bundle, files, args.break_one, csv_dir=args.csv_dir)
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        _print(summary)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
