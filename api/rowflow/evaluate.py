"""Reproducible measurement harness.

    uv run --locked python -m rowflow.evaluate [--data DIR] [--runs N] [--json]

--data points at a directory holding orders.csv, items.csv and
payments.csv (default: the bundled basic fixtures). Every number printed
is produced by this run of the shipping code on this machine. Model
latency is reported only when explicitly requested live, and never
fabricated.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import duckdb

from . import __version__, engine, reports
from .ingestion import ingest
from .reference import build_reference
from .runs import Run, new_run_id, new_run_secret
from .strategies import STRATEGIES

DEFAULT_DATA = Path(__file__).resolve().parent.parent / "fixtures"
FILENAMES = {
    "orders": "orders.csv",
    "items": "items.csv",
    "payments": "payments.csv",
}


def _read_inputs(data: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for role, name in FILENAMES.items():
        path = data / name
        if not path.exists():
            # The bundled fixtures are a directory of sets; the default
            # measurement uses the `basic` set.
            path = data / f"basic_{name}"
        if not path.exists():
            sys.exit(
                f"missing {role} file: expected {data / name} (or basic_{name})"
            )
        out[role] = path.read_bytes()
    return out


def measure(data: Path, warm_runs: int) -> dict[str, Any]:
    inputs = _read_inputs(data)

    t0 = time.perf_counter()
    ing = ingest(inputs["orders"], inputs["items"], inputs["payments"])
    ingest_ms = (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    ref = build_reference(ing)
    reference_ms = (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    db = engine.open_db()
    engine.load(db, ing)
    load_ms = (time.perf_counter() - t0) * 1000

    run = Run(
        id=new_run_id(),
        secret=new_run_secret(),
        db=db,
        ingested=ing,
        reference=ref,
        warnings=reports.warnings_for(ref),
        blocked=None,
    )
    strategies: dict[str, Any] = {}
    for key in STRATEGIES:
        report = reports.execute_strategy(run, key)
        failed = [
            {"check": c["name"], "mismatch_count": c["mismatch_count"]}
            for c in report["checks"]
            if not c["passed"]
        ]
        warm: list[float] = []
        for _ in range(warm_runs):
            t0 = time.perf_counter()
            engine.query(db, STRATEGIES[key].sql)
            if STRATEGIES[key].lineage_sql:
                engine.query(db, STRATEGIES[key].lineage_sql)
            warm.append((time.perf_counter() - t0) * 1000)
        strategies[key] = {
            "passed": report["passed"],
            "reported_cents": report["totals"]["reported_cents"],
            "difference_cents": report["totals"]["difference_cents"],
            "failed_checks": failed,
            "cold_ms": report["elapsed_ms"],
            "warm_median_ms": round(statistics.median(warm), 1) if warm else None,
        }
    run.close()

    return {
        "rowflow_version": __version__,
        "input": {
            "data_dir": str(data),
            "orders": ref.order_count,
            "items": ref.item_rows,
            "payments": ref.payment_rows,
            "estimated_joined_rows": sum(f.joined_rows for f in ref.orders.values()),
            "source_paid_cents": ref.global_paid_cents,
            "mapping": ing.mapping,
        },
        "hardware": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
        },
        "versions": {
            "python": platform.python_version(),
            "duckdb": duckdb.__version__,
        },
        "cold_run_ms": {
            "ingest": round(ingest_ms, 1),
            "reference": round(reference_ms, 1),
            "duckdb_load": round(load_ms, 1),
        },
        "warm_runs": warm_runs,
        "strategies": strategies,
        "model_latency_ms": "not measured (no live model calls in evaluation)",
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="rowflow.evaluate")
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    result = measure(args.data, args.runs)
    if args.json:
        print(json.dumps(result, indent=2))
        return
    print(f"RowFlow {result['rowflow_version']} evaluation")
    print(f"input: {result['input']['data_dir']}")
    print(
        f"  orders {result['input']['orders']} | items {result['input']['items']}"
        f" | payments {result['input']['payments']}"
        f" | joined rows {result['input']['estimated_joined_rows']}"
    )
    print(f"  source total {result['input']['source_paid_cents']} cents")
    print(
        f"hardware: {result['hardware']['platform']}"
        f" ({result['hardware']['cpu_count']} cpus)"
    )
    print(
        f"versions: python {result['versions']['python']},"
        f" duckdb {result['versions']['duckdb']}"
    )
    cold = result["cold_run_ms"]
    print(
        f"cold run: ingest {cold['ingest']} ms | reference {cold['reference']} ms"
        f" | load {cold['duckdb_load']} ms"
    )
    for key, s in result["strategies"].items():
        failed = ", ".join(f"{f['check']}={f['mismatch_count']}" for f in s["failed_checks"])
        print(
            f"  {key}: passed={s['passed']} diff={s['difference_cents']} cents"
            f" | cold {s['cold_ms']} ms | warm median {s['warm_median_ms']} ms"
            + (f" | failed: {failed}" if failed else "")
        )
    print(f"model latency: {result['model_latency_ms']}")


if __name__ == "__main__":
    main()
