"""CI-ready conservation check from the terminal.

    uv run --locked python -m rowflow.check \\
        --orders orders.csv --items items.csv --payments payments.csv \\
        [--query report.sql] [--strategy group_children] [--currency USD] \\
        [--mapping '{"payments": {...}}'] [--export rowflow_export.zip] [--json]

Runs the same ingestion, independent Python reference and per-order
verification as the app. Without --query it verifies a built-in strategy
(default group_children); with --query it verifies YOUR read-only SELECT in
the same sandbox as the app's custom SQL tester. Exit 0 when every check
passes; exit 1 when conservation fails, printing the offending order IDs and
exact cent differences; exit 2 for unusable input.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import custom_sql, exports, pipeline, reports
from .errors import RowFlowError
from .money import CURRENCIES, DEFAULT_CURRENCY, format_cents
from .runs import Run
from .strategies import BASELINE, STRATEGIES

EXIT_PASS, EXIT_FAIL, EXIT_ERROR = 0, 1, 2
NOTES = {
    "orders_without_items": "order(s) without item rows",
    "orders_without_payments": "order(s) without payment records (total stays NULL)",
    "equal_payment_amounts": "order(s) with equal payment amounts",
    "orphan_children": "child row(s) without a matching order",
}


def _strategy_mismatches(run: Run, key: str) -> list[dict[str, Any]]:
    rows = reports.strategy_rows(run, key)
    out = []
    for facts in run.reference.orders.values():
        row = rows.get(facts.order_id)
        got = row[1] if row else None
        if got == facts.paid_cents and row is not None:
            continue
        out.append(
            {
                "order_id": facts.order_id,
                "source_cents": facts.paid_cents,
                "reported_cents": got,
                "difference_cents": (
                    None if got is None or facts.paid_cents is None else got - facts.paid_cents
                ),
                "reason": (
                    "order missing from the result"
                    if row is None
                    else "no payment records: total must be NULL, not a number"
                    if facts.paid_cents is None
                    else "paid order reported as NULL"
                    if got is None
                    else "payment total differs from the source records"
                ),
            }
        )
    out.sort(key=lambda m: (-abs(m["difference_cents"] or 0), m["order_id"]))
    return out


def run_check(
    files: dict[str, Path],
    currency: str = DEFAULT_CURRENCY,
    mapping: str | None = None,
    strategy: str = "group_children",
    query: str | None = None,
    export: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    uploaded = {role: path.read_bytes() for role, path in files.items()}
    run = pipeline.build_run(uploaded, currency, mapping)
    try:
        ref = run.reference
        baseline = reports.execute_strategy(run, BASELINE)
        summary: dict[str, Any] = {
            "currency": currency,
            "counts": {
                "orders": ref.order_count,
                "items": ref.item_rows,
                "payments": ref.payment_rows,
            },
            "source_cents": ref.global_paid_cents,
            "warnings": [{"kind": w["kind"], "count": w["count"]} for w in run.warnings if w["count"]],
            "original_join": {
                "difference_cents": int(baseline["totals"]["difference_cents"]),
                "orders_wrong": next(
                    c["mismatch_count"] for c in baseline["checks"] if c["name"] == "amount_per_order"
                ),
            },
        }
        if run.blocked:
            orphans = [w for w in run.warnings if w["kind"] == "orphan_children"]
            summary.update(
                target="input",
                passed=False,
                blocked=run.blocked,
                failed_checks=["orphan_children"],
                mismatches=[{"order_id": oid, "reason": "child row without a matching order"} for o in orphans for oid in o["sample"]],
                mismatch_total=sum(o["count"] for o in orphans),
            )
            return EXIT_FAIL, summary

        if query is not None:
            result = custom_sql.check_custom_sql(run, query)
            summary.update(
                target="query",
                passed=result["passed"],
                reported_cents=int(result["totals"]["reported_cents"]),
                difference_cents=int(result["totals"]["difference_cents"]),
                failed_checks=[c["name"] for c in result["checks"] if not c["passed"]],
                mismatch_total=result["mismatch_total"],
                mismatches=[
                    {
                        k: (int(v) if isinstance(v, str) and k.endswith("_cents") else v)
                        for k, v in m.items()
                    }
                    for m in result["mismatches"]
                ],
            )
        else:
            report = reports.execute_strategy(run, strategy)
            mismatches = _strategy_mismatches(run, strategy)
            summary.update(
                target=strategy,
                passed=report["passed"],
                reported_cents=int(report["totals"]["reported_cents"]),
                difference_cents=int(report["totals"]["difference_cents"]),
                failed_checks=[c["name"] for c in report["checks"] if not c["passed"]],
                mismatch_total=len(mismatches),
                mismatches=mismatches[: custom_sql.MISMATCH_LIST],
            )
            if export is not None and report["passed"]:
                _, blob = exports.build_export(run, strategy)
                export.parent.mkdir(parents=True, exist_ok=True)
                export.write_bytes(blob)
                summary["export"] = str(export)
        return (EXIT_PASS if summary["passed"] else EXIT_FAIL), summary
    finally:
        run.db.close()


def _print(summary: dict[str, Any], limit: int) -> None:
    cur = summary["currency"]
    c = summary["counts"]
    print(f"input    {c['orders']:,} orders · {c['items']:,} item rows · {c['payments']:,} payment records")
    print(f"source   {format_cents(summary['source_cents'], cur)}")
    for w in summary["warnings"]:
        print(f"note     {w['count']:,} {NOTES.get(w['kind'], w['kind'].replace('_', ' '))}")
    oj = summary["original_join"]
    print(
        f"baseline original join {'+' if oj['difference_cents'] > 0 else ''}"
        f"{format_cents(oj['difference_cents'], cur)} · {oj['orders_wrong']:,} orders wrong"
    )
    target = summary["target"]
    label = "your query" if target == "query" else target
    if target == "input":
        print("FAIL     child rows reference orders that are not in the orders file")
    else:
        diff = summary["difference_cents"]
        print(
            f"checked  {label}: reported {format_cents(summary['reported_cents'], cur)}"
            f" · drift {'+' if diff > 0 else ''}{format_cents(diff, cur)}"
        )
    if summary["passed"]:
        print("PASS     every order reconciles with the independent reference")
        if summary.get("export"):
            print(f"export   {summary['export']}")
        return
    print(
        f"FAIL     {summary['mismatch_total']:,} offending order(s); failed checks: "
        + ", ".join(summary["failed_checks"])
    )
    for m in summary["mismatches"][:limit]:
        if "source_cents" in m:
            d = m["difference_cents"]
            drift = "—" if d is None else ("+" if d > 0 else "") + format_cents(d, cur)
            print(
                f"  {m['order_id']}\tsource {format_cents(m['source_cents'], cur)}"
                f"\treported {format_cents(m['reported_cents'], cur)}\tdiff {drift}"
                f"\t{m['reason']}"
            )
        else:
            print(f"  {m['order_id']}\t{m['reason']}")
    shown = min(limit, len(summary["mismatches"]))
    if summary["mismatch_total"] > shown:
        print(f"  … {summary['mismatch_total'] - shown:,} more")


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        prog="python -m rowflow.check",
        description="Verify payment totals per order against an independent reference (CI-ready).",
    )
    parser.add_argument("--orders", type=Path, required=True)
    parser.add_argument("--items", type=Path, required=True)
    parser.add_argument("--payments", type=Path, required=True)
    parser.add_argument("--query", type=Path, help="SQL file with a read-only SELECT to verify")
    parser.add_argument(
        "--strategy", choices=list(STRATEGIES), default="group_children",
        help="built-in strategy to verify when --query is not given",
    )
    parser.add_argument("--currency", choices=list(CURRENCIES), default=DEFAULT_CURRENCY)
    parser.add_argument("--mapping", help="JSON column mapping, as in the API")
    parser.add_argument("--export", type=Path, help="write the export zip when the strategy passes")
    parser.add_argument("--limit", type=int, default=20, help="offending orders to print")
    parser.add_argument("--json", action="store_true", help="print the summary as JSON")
    args = parser.parse_args(argv)
    if args.export and args.query:
        parser.error("--export verifies a built-in strategy; it cannot be combined with --query")

    try:
        query = args.query.read_text(encoding="utf-8") if args.query else None
        code, summary = run_check(
            {"orders": args.orders, "items": args.items, "payments": args.payments},
            currency=args.currency,
            mapping=args.mapping,
            strategy=args.strategy,
            query=query,
            export=args.export,
        )
    except RowFlowError as exc:
        detail = exc.detail()
        context = ", ".join(f"{k}={v}" for k, v in detail.items() if k not in ("error", "message"))
        print(f"error: {detail['message']}" + (f" ({context})" if context else ""), file=sys.stderr)
        return EXIT_ERROR
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        _print(summary, max(0, args.limit))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
