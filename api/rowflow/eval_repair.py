"""Live repair benchmark for counterexample-guided SQL repair.

    uv run --locked python -m rowflow.eval_repair [--dry-run] [--out PATH]
        [--recorded PATH] [--rounds 3] [--call-budget N]

Runs 10 realistic broken analyst queries against the deterministic
2,000-order USD benchmark. Each query goes through the same repair loop the
API uses (up to --rounds model calls, 12 s each, every candidate judged by
the sandboxed independent oracle). "Round-1 pass" is whether the very first
candidate passed (single-shot); "guided pass" is whether any round passed.
Those are the same calls — round 1 of the guided loop IS the single-shot
attempt — so the comparison costs no extra requests.

--dry-run makes NO model calls: it only confirms every query is a valid
read-only SELECT that fails the oracle on the benchmark.

Writes the reproducible results JSON (default docs/repair-eval.json) and,
from the four built-in preset queries, the clearly labelled
`recorded_replay` receipts the UI can show when live repair is unavailable
(default web/src/recordedRepair.json).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from . import advisor, benchmark, custom_sql, pipeline, repair_sql

ROUNDS = 3

# Ten realistic broken analyst queries against orders / items / payments.
QUERIES: list[dict[str, str]] = [
    *[p for p in custom_sql.PRESETS],
    {
        "key": "inner_join_payments",
        "label": "INNER JOIN to payments drops unpaid orders",
        "sql": """SELECT o.order_id, SUM(p.cents) AS paid_cents
FROM orders o
JOIN payments p ON p.order_id = o.order_id
GROUP BY o.order_id""",
    },
    {
        "key": "group_by_payment_id",
        "label": "GROUP BY adds payment_id (one row per payment)",
        "sql": """SELECT o.order_id, SUM(p.cents) AS paid_cents
FROM orders o
LEFT JOIN payments p ON p.order_id = o.order_id
GROUP BY o.order_id, p.payment_id""",
    },
    {
        "key": "wrong_join_key",
        "label": "Join on the wrong payment key",
        "sql": """SELECT o.order_id, SUM(p.cents) AS paid_cents
FROM orders o
LEFT JOIN payments p
  ON p.order_id = o.order_id AND p.payment_id = o.order_id
GROUP BY o.order_id""",
    },
    {
        "key": "count_as_cents",
        "label": "COUNT(payments) reported as paid_cents",
        "sql": """SELECT o.order_id, COUNT(p.payment_id) AS paid_cents
FROM orders o
LEFT JOIN payments p ON p.order_id = o.order_id
GROUP BY o.order_id""",
    },
    {
        "key": "units_not_cents",
        "label": "Currency units reported instead of integer cents",
        "sql": """SELECT o.order_id, CAST(SUM(p.cents) / 100 AS BIGINT) AS paid_cents
FROM orders o
LEFT JOIN payments p ON p.order_id = o.order_id
GROUP BY o.order_id""",
    },
    {
        "key": "swapped_counts",
        "label": "item_count and payment_count swapped",
        "sql": """WITH pay AS (
  SELECT order_id, SUM(cents) AS paid_cents, COUNT(*) AS payment_count
  FROM payments GROUP BY order_id),
it AS (SELECT order_id, COUNT(*) AS item_count FROM items GROUP BY order_id)
SELECT o.order_id, pay.paid_cents,
       COALESCE(pay.payment_count, 0) AS item_count,
       COALESCE(it.item_count, 0) AS payment_count
FROM orders o
LEFT JOIN it ON it.order_id = o.order_id
LEFT JOIN pay ON pay.order_id = o.order_id""",
    },
]
PRESET_KEYS = [p["key"] for p in custom_sql.PRESETS]


def _benchmark_run():
    data = benchmark.generate()
    run = pipeline.build_run(
        {"orders": data.orders_csv, "items": data.items_csv, "payments": data.payments_csv},
        benchmark.CURRENCY,
    )
    return run, data


def dry_run() -> int:
    """No model calls: every query must be valid SQL that fails the oracle."""
    run, _ = _benchmark_run()
    ok = True
    try:
        for q in QUERIES:
            try:
                result = custom_sql.check_custom_sql(run, q["sql"])
                failed = result["passed"] is False
                print(
                    f"{'ok ' if failed else 'BAD'} {q['key']:<22} mismatches="
                    f"{result['mismatch_total']:<5} drift={result['totals']['difference_cents']}"
                )
                ok = ok and failed
            except Exception as exc:  # noqa: BLE001 - report and continue
                print(f"BAD {q['key']:<22} {type(exc).__name__}: {exc}")
                ok = False
    finally:
        run.db.close()
    print(f"{len(QUERIES)} queries; {'all valid and failing' if ok else 'PROBLEMS FOUND'}")
    return 0 if ok else 1


async def evaluate(
    rounds: int = ROUNDS,
    call_budget: int | None = None,
    client: Any = None,
) -> dict[str, Any]:
    run, _ = _benchmark_run()
    started = time.perf_counter()
    entries: list[dict[str, Any]] = []
    calls_used = 0
    try:
        for q in QUERIES:
            initial = custom_sql.check_custom_sql(run, q["sql"])
            remaining = None if call_budget is None else call_budget - calls_used
            if remaining is not None and remaining <= 0:
                entries.append(
                    {
                        "key": q["key"],
                        "label": q["label"],
                        "initial_mismatch_count": initial["mismatch_total"],
                        "status": "skipped_budget",
                        "round1_passed": False,
                        "guided_passed": False,
                        "rounds": [],
                        "final_sql": None,
                    }
                )
                continue
            allowed = rounds if remaining is None else min(rounds, remaining)
            out = await repair_sql.repair(run, q["sql"], client=client, max_rounds=allowed)
            calls_used += len(out.rounds)
            receipt_rounds = [r.model_dump() for r in out.rounds]
            entries.append(
                {
                    "key": q["key"],
                    "label": q["label"],
                    "initial_mismatch_count": initial["mismatch_total"],
                    "status": out.status,
                    "round1_passed": bool(receipt_rounds and receipt_rounds[0]["passed"]),
                    "guided_passed": out.status == "verified",
                    "rounds": receipt_rounds,
                    "final_sql": out.final_sql,
                }
            )
    finally:
        run.db.close()

    done = [e for e in entries if e["status"] != "skipped_budget"]
    round1 = sum(1 for e in done if e["round1_passed"])
    guided = sum(1 for e in done if e["guided_passed"])
    latencies = sorted(
        r["elapsed_ms"] for e in entries for r in e["rounds"] if r.get("error") not in ("timeout",)
    )
    served: dict[str, int] = {}
    for e in entries:
        for r in e["rounds"]:
            if r.get("model"):
                served[r["model"]] = served.get(r["model"], 0) + 1

    def median(values: list[int]) -> float | None:
        if not values:
            return None
        mid = len(values) // 2
        return (
            float(values[mid])
            if len(values) % 2
            else round((values[mid - 1] + values[mid]) / 2, 1)
        )

    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "live",
        "model_requested": repair_sql.MODEL,
        "rounds_allowed": rounds,
        "round_timeout_seconds": repair_sql.ROUND_TIMEOUT_S,
        "call_budget": call_budget,
        "benchmark": {
            "seed": benchmark.SEED,
            "currency": benchmark.CURRENCY,
            "orders": len(run.ingested.orders),
            "items": len(run.ingested.items),
            "payments": len(run.ingested.payments),
            "source_cents": run.reference.global_paid_cents,
        },
        "queries": entries,
        "summary": {
            "queries": len(entries),
            "completed": len(done),
            "round1_passed": round1,
            "round1_pass_rate": round(round1 / len(done), 3) if done else None,
            "guided_passed": guided,
            "guided_pass_rate": round(guided / len(done), 3) if done else None,
            "median_round_latency_ms": median(latencies),
            "total_model_calls": calls_used,
            "served_models": served,
            "total_elapsed_ms": round((time.perf_counter() - started) * 1000),
        },
    }


def recorded_from_eval(results: dict[str, Any]) -> dict[str, Any]:
    """Recorded replay receipts for the four built-in presets, taken from a
    completed live evaluation on the 2,000-order USD benchmark."""
    presets: dict[str, Any] = {}
    for entry in results["queries"]:
        if entry["key"] not in PRESET_KEYS:
            continue
        presets[entry["key"]] = {
            "initial_mismatch_count": entry["initial_mismatch_count"],
            "repair": {
                "status": entry["status"],
                "note": "Recorded replay from the measured repair benchmark",
                "final_sql": entry["final_sql"],
                "rounds": entry["rounds"],
                "total_elapsed_ms": sum(r["elapsed_ms"] for r in entry["rounds"]),
                "model": next(
                    (r["model"] for r in entry["rounds"] if r.get("model")), None
                ),
            },
        }
    return {
        "generated_at": results["generated_at"],
        "source": "recorded_replay",
        "note": (
            "Measured once with live Fireworks Nexus Auto calls on the 2,000-order USD "
            "benchmark; shown in the UI as a recorded replay, not a live call."
        ),
        "benchmark": results["benchmark"],
        "presets": presets,
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        prog="python -m rowflow.eval_repair",
        description="Measure round-1 vs counterexample-guided repair on the USD benchmark.",
    )
    parser.add_argument("--dry-run", action="store_true", help="no model calls; validate queries only")
    parser.add_argument("--out", type=Path, default=Path("../docs/repair-eval.json"))
    parser.add_argument(
        "--recorded", type=Path, default=Path("../web/src/recordedRepair.json")
    )
    parser.add_argument("--rounds", type=int, default=ROUNDS)
    parser.add_argument("--call-budget", type=int, default=None)
    args = parser.parse_args(argv)

    if args.dry_run:
        return dry_run()

    if advisor.load_api_key() is None:
        print("error: FIREWORKS_API_KEY is not configured; nothing was called", file=sys.stderr)
        return 2
    import asyncio

    results = asyncio.run(evaluate(rounds=args.rounds, call_budget=args.call_budget))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    recorded = recorded_from_eval(results)
    args.recorded.parent.mkdir(parents=True, exist_ok=True)
    args.recorded.write_text(json.dumps(recorded, indent=2) + "\n", encoding="utf-8")
    s = results["summary"]
    print(
        f"round-1 pass {s['round1_passed']}/{s['completed']} ({s['round1_pass_rate']}) · "
        f"guided pass {s['guided_passed']}/{s['completed']} ({s['guided_pass_rate']}) · "
        f"calls {s['total_model_calls']} · median round {s['median_round_latency_ms']} ms"
    )
    print(f"wrote {args.out} and {args.recorded}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
