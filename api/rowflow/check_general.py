"""CI-ready conservation check for the any-table vertical.

    uv run --locked python -m rowflow.check_general \\
        --contract contract.json --table accounts=accounts.csv --table invoices=invoices.csv \\
        --query report.sql [--export out.zip] [--json]
    uv run --locked python -m rowflow.check_general --preset saas_arr \\
        [--query report.sql] [--export out.zip] [--json]

Verifies a read-only SELECT key-by-key against the independent pre-join
Python oracle in the sandboxed DuckDB rollback transaction (exactly the
in-app general SQL checker). With --preset and no --query, all three broken
presets of that domain are checked (they are expected to fail, so the exit
code is 1 unless every one unexpectedly passed). Exit 0 every check passes,
1 conservation fails (worst keys and drift per metric are printed), 2 for
unusable input.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import general_benchmarks, general_runs, general_sql
from .errors import RowFlowError

EXIT_PASS, EXIT_FAIL, EXIT_ERROR = 0, 1, 2


def _fmt_units(value: int | str | None) -> str:
    if value is None:
        return "NULL"
    return f"{int(value):,}"


def run_check_general(
    files: dict[str, Path],
    contract: str | dict[str, Any] | None = None,
    query: str | None = None,
    preset: str | None = None,
    export: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    if preset:
        if preset not in general_benchmarks.BENCHMARK_KEYS:
            raise ValueError(
                f"unknown preset {preset!r}; expected one of {list(general_benchmarks.BENCHMARK_KEYS)}"
            )
        bench = general_benchmarks.generate(preset)
        run = general_runs.build_general_run(bench.files, bench.contract)
    else:
        if not files or contract is None:
            raise ValueError("provide --preset, or both --contract and at least one --table")
        payload = {f"{name}.csv": path.read_bytes() for name, path in files.items()}
        run = general_runs.build_general_run(payload, contract)
    try:
        oracle = run.oracle
        summary: dict[str, Any] = {
            "mode": "general",
            "contract": run.contract.as_dict(),
            "counts": dict(oracle.counts),
            "grain_keys": len(oracle.keys),
            "oracle_totals": dict(oracle.global_totals),
        }
        if query is None:
            if not preset:
                raise ValueError("--query is required unless --preset is given")
            # One-command smoke: check every built-in broken preset of the domain.
            checks = []
            for p in general_benchmarks.generate(preset).presets:
                result = general_sql.check_general_sql(run, p["sql"])
                checks.append(
                    {
                        "preset": p["key"],
                        "label": p["label"],
                        "passed": result["passed"],
                        "mismatch_total": result["mismatch_total"],
                        "failed_checks": [c["name"] for c in result["checks"] if not c["passed"]],
                        "totals": result["totals"],
                        "worst": [
                            {"grain_key": m["grain_key"], "reason": m["reason"]}
                            for m in result["mismatches"][:3]
                        ],
                    }
                )
            summary["presets"] = checks
            # Presets are broken by design: success means every one was caught.
            caught = all(not c["passed"] for c in checks)
            summary["passed"] = caught
            summary["target"] = "presets"
            return (EXIT_PASS if caught else EXIT_FAIL), summary

        result = general_sql.check_general_sql(run, query)
        summary.update(
            target="query",
            passed=result["passed"],
            mismatch_total=result["mismatch_total"],
            rows_returned=result["rows_returned"],
            elapsed_ms=result["elapsed_ms"],
            failed_checks=[c["name"] for c in result["checks"] if not c["passed"]],
            totals=result["totals"],
            mismatches=result["mismatches"],
        )
        if export is not None and result["passed"]:
            _, blob = general_sql.build_general_export(run, query)
            export.parent.mkdir(parents=True, exist_ok=True)
            export.write_bytes(blob)
            summary["export"] = str(export)
        return (EXIT_PASS if result["passed"] else EXIT_FAIL), summary
    finally:
        run.db.close()


def _print(summary: dict[str, Any], limit: int) -> None:
    c = summary["counts"]
    print(f"grain    {summary['contract']['grain_table']}.{summary['contract']['grain_key']}"
          f" · {summary['grain_keys']:,} keys")
    print("tables   " + " · ".join(f"{name} {rows:,}" for name, rows in c.items()))
    print("oracle   " + " · ".join(
        f"{k}={_fmt_units(v)}" for k, v in summary["oracle_totals"].items()
    ))
    if summary["target"] == "presets":
        for p in summary["presets"]:
            status = "UNEXPECTED PASS" if p["passed"] else "caught"
            drift = " · ".join(
                f"{k} drift {_fmt_units(v['difference'])}" for k, v in p["totals"].items()
            )
            print(f"{status:<16} {p['preset']:<32} {p['mismatch_total']:>5} keys · {drift}")
            print(f"                 failed: {', '.join(p['failed_checks'])}")
        print("PASS     every broken preset was caught" if summary["passed"] else
              "FAIL     a broken preset unexpectedly passed")
        return
    for name, t in summary["totals"].items():
        print(f"metric   {name}: reported {_fmt_units(t['reported'])} · oracle "
              f"{_fmt_units(t['expected'])} · drift {_fmt_units(t['difference'])}")
    if summary["passed"]:
        print("PASS     every grain key reconciles with the independent pre-join oracle")
        if summary.get("export"):
            print(f"export   {summary['export']}")
        return
    print(f"FAIL     {summary['mismatch_total']:,} offending key(s); failed checks: "
          + ", ".join(summary["failed_checks"]))
    for m in summary["mismatches"][:limit]:
        metric_bits = " ".join(
            f"{name}: oracle {_fmt_units(v['expected'])} got {_fmt_units(v['got'])}"
            f" drift {_fmt_units(v['difference'])}"
            for name, v in m["metrics"].items()
        )
        print(f"  {m['grain_key']}\t{m['reason']}\t{metric_bits}")
    shown = min(limit, len(summary["mismatches"]))
    if summary["mismatch_total"] > shown:
        print(f"  … {summary['mismatch_total'] - shown:,} more")


def _parse_tables(values: list[str]) -> dict[str, Path]:
    tables: dict[str, Path] = {}
    for raw in values:
        if "=" not in raw:
            raise ValueError(f"--table must be name=path.csv, got {raw!r}")
        name, path = raw.split("=", 1)
        name = name.strip()
        if not name or not path.strip():
            raise ValueError(f"--table must be name=path.csv, got {raw!r}")
        tables[name] = Path(path.strip())
    return tables


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        prog="python -m rowflow.check_general",
        description="Verify an any-table SQL report key-by-key against the pre-join oracle.",
    )
    parser.add_argument("--preset", choices=list(general_benchmarks.BENCHMARK_KEYS))
    parser.add_argument("--contract", type=Path, help="contract JSON file")
    parser.add_argument(
        "--table", action="append", default=[], metavar="NAME=PATH",
        help="table CSV (repeat for each table; 2 to 4 tables)",
    )
    parser.add_argument("--query", type=Path, help="SQL file with a read-only SELECT")
    parser.add_argument("--export", type=Path, help="write the verified export zip when it passes")
    parser.add_argument("--limit", type=int, default=20, help="offending keys to print")
    parser.add_argument("--json", action="store_true", help="print the summary as JSON")
    args = parser.parse_args(argv)

    try:
        if args.preset and (args.contract or args.table):
            raise ValueError("use either --preset or --contract/--table, not both")
        files = _parse_tables(args.table) if args.table else {}
        for name, path in files.items():
            if not path.is_file():
                raise ValueError(f"table CSV not found: {name} -> {path}")
        contract = None
        if args.contract:
            contract = args.contract.read_text(encoding="utf-8")
        query = args.query.read_text(encoding="utf-8") if args.query else None
        code, summary = run_check_general(
            files, contract=contract, query=query, preset=args.preset, export=args.export
        )
    except RowFlowError as exc:
        detail = exc.detail()
        context = ", ".join(f"{k}={v}" for k, v in detail.items() if k not in ("error", "message"))
        print(f"error: {detail['message']}" + (f" ({context})" if context else ""), file=sys.stderr)
        return EXIT_ERROR
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    if args.json:
        print(json.dumps(summary, indent=2, default=str))
    else:
        _print(summary, max(0, args.limit))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
