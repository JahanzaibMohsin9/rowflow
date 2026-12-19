"""Recheck ten saved repairs without calling a model.

python -m rowflow.eval_replay [--csv-dir PATH] [--json]
The optional directory contains local orders.csv, items.csv and payments.csv.
Only counts and verdicts appear in the report.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import benchmark, custom_sql, pipeline
from .eval_repair import QUERIES
from .runs import Run

SEEDS = (613, 1709, 27011, 19123, 311299)
RECEIPTS = Path(__file__).resolve().parents[2] / "docs" / "repair-eval.json"


def compare(run: Run, fixes: dict[str, str]) -> dict:
    """Evaluate the same queries under both detectors, then rerun each saved SQL."""
    if run.blocked:
        raise ValueError("Input has missing parent orders")
    cases = []
    for case in QUERIES:
        key = case["key"]
        original = custom_sql.check_custom_sql(run, case["sql"])
        checked = custom_sql.check_custom_sql(run, fixes[key])
        cases.append(
            {
                "query": key,
                "total_detected": int(original["totals"]["difference_cents"]) != 0,
                "rowflow_detected": not original["passed"],
                "wrong_orders": original["mismatch_total"],
                "repair_passed": checked["passed"],
            }
        )
    return {
        "orders": run.reference.order_count,
        "queries": len(cases),
        "total_detected": sum(c["total_detected"] for c in cases),
        "rowflow_detected": sum(c["rowflow_detected"] for c in cases),
        "repair_passed": sum(c["repair_passed"] for c in cases),
        "cases": cases,
    }


def replay(folder: Path | None = None) -> list[dict]:
    receipts = json.loads(RECEIPTS.read_text(encoding="utf-8"))
    fixes = {q["key"]: q["final_sql"] for q in receipts["queries"] if q["guided_passed"]}
    if not all(fixes.get(case["key"]) for case in QUERIES):
        raise ValueError("Expected one verified saved query for each of the ten cases")
    datasets = []
    for seed in (benchmark.SEED, *SEEDS):
        data = benchmark.generate(seed=seed)
        run = pipeline.build_run(
            {
                "orders": data.orders_csv,
                "items": data.items_csv,
                "payments": data.payments_csv,
            },
            benchmark.CURRENCY,
        )
        try:
            datasets.append({"dataset": str(seed), **compare(run, fixes)})
        finally:
            run.close()
    if folder:
        files = {
            name: (folder / f"{name}.csv").read_bytes()
            for name in ("orders", "items", "payments")
        }
        run = pipeline.build_run(files, "BRL")
        try:
            datasets.append({"dataset": "local CSVs", **compare(run, fixes)})
        finally:
            run.close()
    return datasets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv-dir", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    rows = replay(args.csv_dir)
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print("No model calls. First row is the original benchmark.")
        print(
            "Dataset       Orders    Total-only catches    RowFlow catches    Saved fixes passing"
        )
        for row in rows:
            n = row["queries"]
            print(
                f"{row['dataset']:<12} {row['orders']:>7,}    "
                f"{row['total_detected']:>3}/{n}                "
                f"{row['rowflow_detected']:>3}/{n}             "
                f"{row['repair_passed']:>3}/{n}"
            )
    return 0 if all(r["repair_passed"] == r["queries"] for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
