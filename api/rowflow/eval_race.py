"""Hard 18-query multi-domain benchmark for the 4-lane parallel repair race.

    uv run --locked python -m rowflow.eval_race --dry-run
    uv run --locked python -m rowflow.eval_race --call-budget N

18 genuinely tricky broken analyst queries (6 per domain: saas_arr, ad_roas,
health_claims) run against the deterministic benchmarks. Each query goes
through the real 4-lane race (Lane 1..4 concurrently, 14 s each, up to 2
rounds, every candidate judged by the sandboxed oracle).

Single-shot baseline = Lane 1's Round-1 candidate from the same race call
(the exact prompt and model a one-shot repair would use), so the comparison
costs no extra requests.

--dry-run makes NO model calls: it confirms all 18 queries are valid
read-only SELECTs that fail the oracle.

Writes docs/race-eval.json (live mode) and recorded replay receipts for the
built-in presets to web/src/recordedRace.json.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

from . import advisor, general_benchmarks, general_runs, general_sql, repair_race

ROUNDS = 2
QUERY_PAUSE_S = 0.5  # brief pause between benchmark queries

EXTRA_QUERIES: dict[str, list[dict[str, str]]] = {
    "saas_arr": [
        {
            "key": "saas_swapped_passthrough",
            "label": "tier and region swapped in the output",
            "sql": """WITH inv AS (
  SELECT account_id,
         SUM(CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS paid_cents
  FROM invoices WHERE status = 'paid' GROUP BY account_id
),
cr AS (
  SELECT account_id,
         SUM(CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS credit_cents
  FROM credits GROUP BY account_id
)
SELECT a.account_id, a.region AS tier, a.tier AS region,
       inv.paid_cents AS paid_invoice_cents, cr.credit_cents AS credit_cents
FROM accounts a
LEFT JOIN inv ON inv.account_id = a.account_id
LEFT JOIN cr ON cr.account_id = a.account_id""",
        },
        {
            "key": "saas_missing_paid_filter",
            "label": "status = 'paid' filter omitted on invoices",
            "sql": """WITH inv AS (
  SELECT account_id,
         SUM(CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS paid_cents
  FROM invoices GROUP BY account_id
),
cr AS (
  SELECT account_id,
         SUM(CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS credit_cents
  FROM credits GROUP BY account_id
)
SELECT a.account_id, a.tier, a.region,
       inv.paid_cents AS paid_invoice_cents, cr.credit_cents AS credit_cents
FROM accounts a
LEFT JOIN inv ON inv.account_id = a.account_id
LEFT JOIN cr ON cr.account_id = a.account_id""",
        },
        {
            "key": "saas_window_over_no_dedup",
            "label": "Window SUM() OVER without pre-dedup, outer DISTINCT",
            "sql": """SELECT DISTINCT a.account_id, a.tier, a.region,
       SUM(CASE WHEN i.status = 'paid'
                THEN CAST(i.amount_usd AS DECIMAL(18, 2)) * 100 ELSE 0 END)
         OVER (PARTITION BY a.account_id) AS paid_invoice_cents,
       SUM(CAST(c.amount_usd AS DECIMAL(18, 2)) * 100)
         OVER (PARTITION BY a.account_id) AS credit_cents
FROM accounts a
LEFT JOIN invoices i ON i.account_id = a.account_id
LEFT JOIN credits c ON c.account_id = a.account_id""",
        },
    ],
    "ad_roas": [
        {
            "key": "roas_channel_upper_passthrough",
            "label": "channel passthrough corrupted (UPPER)",
            "sql": """WITH sp AS (
  SELECT campaign_id,
         SUM(CAST(spend_usd AS DECIMAL(18, 2)) * 100) AS spend_cents
  FROM ad_spend GROUP BY campaign_id
),
cv AS (
  SELECT campaign_id,
         SUM(CAST(revenue_usd AS DECIMAL(18, 2)) * 100) AS revenue_cents
  FROM conversions GROUP BY campaign_id
)
SELECT c.campaign_id, UPPER(c.channel) AS channel, sp.spend_cents, cv.revenue_cents
FROM campaigns c
LEFT JOIN sp ON sp.campaign_id = c.campaign_id
LEFT JOIN cv ON cv.campaign_id = c.campaign_id""",
        },
        {
            "key": "roas_window_over_no_dedup",
            "label": "Window SUM() OVER across a double fan-out with outer DISTINCT",
            "sql": """SELECT DISTINCT c.campaign_id, c.channel,
       SUM(CAST(s.spend_usd AS DECIMAL(18, 2)) * 100)
         OVER (PARTITION BY c.campaign_id) AS spend_cents,
       SUM(CAST(v.revenue_usd AS DECIMAL(18, 2)) * 100)
         OVER (PARTITION BY c.campaign_id) AS revenue_cents
FROM campaigns c
LEFT JOIN creatives cr ON cr.campaign_id = c.campaign_id
LEFT JOIN ad_spend s ON s.campaign_id = c.campaign_id
LEFT JOIN conversions v ON v.campaign_id = c.campaign_id""",
        },
        {
            "key": "roas_sum_distinct_revenue",
            "label": "SUM(DISTINCT) on conversions drops equal revenue rows",
            "sql": """WITH sp AS (
  SELECT campaign_id,
         SUM(CAST(spend_usd AS DECIMAL(18, 2)) * 100) AS spend_cents
  FROM ad_spend GROUP BY campaign_id
),
cv AS (
  SELECT campaign_id,
         SUM(DISTINCT CAST(revenue_usd AS DECIMAL(18, 2)) * 100) AS revenue_cents
  FROM conversions GROUP BY campaign_id
)
SELECT c.campaign_id, c.channel, sp.spend_cents, cv.revenue_cents
FROM campaigns c
LEFT JOIN sp ON sp.campaign_id = c.campaign_id
LEFT JOIN cv ON cv.campaign_id = c.campaign_id""",
        },
    ],
    "health_claims": [
        {
            "key": "claims_plan_upper_passthrough",
            "label": "plan_code passthrough corrupted (UPPER)",
            "sql": """WITH cl AS (
  SELECT patient_id,
         SUM(CAST(paid_usd AS DECIMAL(18, 2)) * 100) AS approved_claim_cents
  FROM claims WHERE status = 'approved' GROUP BY patient_id
)
SELECT p.patient_id, UPPER(p.plan_code) AS plan_code, cl.approved_claim_cents
FROM patients p
LEFT JOIN cl ON cl.patient_id = p.patient_id""",
        },
        {
            "key": "claims_sum_distinct_approved",
            "label": "SUM(DISTINCT) on approved claims drops equal claim amounts",
            "sql": """WITH cl AS (
  SELECT patient_id,
         SUM(DISTINCT CAST(paid_usd AS DECIMAL(18, 2)) * 100) AS approved_claim_cents
  FROM claims WHERE status = 'approved' GROUP BY patient_id
)
SELECT p.patient_id, p.plan_code, cl.approved_claim_cents
FROM patients p
LEFT JOIN cl ON cl.patient_id = p.patient_id""",
        },
        {
            "key": "claims_no_group_by",
            "label": "No GROUP BY: one row per claim, not per patient",
            "sql": """SELECT p.patient_id, p.plan_code,
       CAST(c.paid_usd AS DECIMAL(18, 2)) * 100 AS approved_claim_cents
FROM patients p
LEFT JOIN claims c
  ON c.patient_id = p.patient_id AND c.status = 'approved'""",
        },
    ],
}


def all_queries() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for domain in general_benchmarks.BENCHMARK_KEYS:
        bench = general_benchmarks.generate(domain)
        for preset in bench.presets:
            out.append({"domain": domain, **preset})
        for extra in EXTRA_QUERIES[domain]:
            out.append({"domain": domain, **extra})
    return out


def _runs():
    runs = {}
    for domain in general_benchmarks.BENCHMARK_KEYS:
        bench = general_benchmarks.generate(domain)
        runs[domain] = general_runs.build_general_run(bench.files, bench.contract)
    return runs


def dry_run() -> int:
    runs = _runs()
    queries = all_queries()
    ok = len(queries) == 18
    try:
        for q in queries:
            run = runs[q["domain"]]
            try:
                result = general_sql.check_general_sql(run, q["sql"])
                failed = result["passed"] is False
                drift = ", ".join(
                    f"{k}={v['difference']}" for k, v in result["totals"].items()
                )
                print(
                    f"{'ok ' if failed else 'BAD'} {q['domain']:<13} {q['key']:<32}"
                    f" mismatches={result['mismatch_total']:<5} drift={drift}"
                )
                ok = ok and failed
            except Exception as exc:  # noqa: BLE001 - report and continue
                print(f"BAD {q['domain']:<13} {q['key']:<32} {type(exc).__name__}: {exc}")
                ok = False
    finally:
        for run in runs.values():
            run.close()
    print(f"{len(queries)} queries; {'all valid and failing' if ok else 'PROBLEMS FOUND'}")
    return 0 if ok else 1


def _median(values: list[int]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    return (
        float(ordered[mid])
        if len(ordered) % 2
        else round((ordered[mid - 1] + ordered[mid]) / 2, 1)
    )


def _p90(values: list[int]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, round(0.9 * (len(ordered) - 1)))
    return float(ordered[idx])


async def evaluate(
    rounds: int = ROUNDS,
    call_budget: int | None = None,
    client: Any = None,
    timeout: float | None = None,
    pause: float = QUERY_PAUSE_S,
) -> dict[str, Any]:
    runs = _runs()
    queries = all_queries()
    started = time.perf_counter()
    entries: list[dict[str, Any]] = []
    calls_used = 0
    lane_timeout = repair_race.LANE_TIMEOUT_S if timeout is None else timeout
    own_client = client is None
    if own_client:
        # One pooled client for the whole benchmark, shared by all lanes.
        client = repair_race.shared_client(lane_timeout)
    try:
        for index, q in enumerate(queries):
            if index and pause > 0:
                await asyncio.sleep(pause)
            run = runs[q["domain"]]
            initial = general_sql.check_general_sql(run, q["sql"])
            remaining = None if call_budget is None else call_budget - calls_used
            if remaining is not None and remaining < len(repair_race.LANES):
                entries.append(
                    {
                        "domain": q["domain"], "key": q["key"], "label": q["label"],
                        "initial_mismatch_count": initial["mismatch_total"],
                        "status": "skipped_budget", "baseline_passed": False,
                        "race_passed": False, "rounds": [],
                    }
                )
                continue
            # Up to 4 lanes x `rounds`; with a budget smaller than that, cap rounds.
            allowed = rounds if remaining is None else min(rounds, remaining // len(repair_race.LANES))
            out = await repair_race.race(
                run, q["sql"], client=client, max_rounds=allowed, timeout=lane_timeout
            )
            calls_used += len(out.rounds)
            lane1 = next(
                (r for r in out.rounds if r.round == 1 and r.lane == 1), None
            )
            baseline_passed = bool(lane1 and lane1.passed)
            # Independent re-verification of the final SQL: false-pass guard.
            recheck = False
            if out.status == "verified" and out.final_sql:
                try:
                    recheck = bool(general_sql.check_general_sql(run, out.final_sql)["passed"])
                except Exception:  # noqa: BLE001
                    recheck = False
            entries.append(
                {
                    "domain": q["domain"],
                    "key": q["key"],
                    "label": q["label"],
                    "initial_mismatch_count": initial["mismatch_total"],
                    "status": out.status,
                    "baseline_passed": baseline_passed,
                    "race_passed": out.status == "verified",
                    "false_pass": out.status == "verified" and not recheck,
                    "winning_lane": out.winning_lane,
                    "winning_round": out.winning_round,
                    "wall_ms": out.wall_ms,
                    "sum_lane_ms": out.sum_lane_ms,
                    "first_pass_ms": out.first_pass_ms,
                    "round1_passed_lanes": out.round1_passed_lanes,
                    "rounds": [r.model_dump() for r in out.rounds],
                    "final_sql": out.final_sql,
                }
            )
    finally:
        if own_client:
            await client.aclose()
        for run in runs.values():
            run.close()

    done = [e for e in entries if e["status"] != "skipped_budget"]
    baseline = sum(1 for e in done if e["baseline_passed"])
    raced = sum(1 for e in done if e["race_passed"])
    round2 = sum(1 for e in done if e["race_passed"] and e["winning_round"] == 2)
    round1 = sum(1 for e in done if e["race_passed"] and e["winning_round"] == 1)
    walls = [e["wall_ms"] for e in done]
    seqs = [e["sum_lane_ms"] for e in done]
    served: dict[str, int] = {}
    for e in entries:
        for r in e["rounds"]:
            if r.get("served_model"):
                served[r["served_model"]] = served.get(r["served_model"], 0) + 1
    lanes_won: dict[str, int] = {}
    for e in done:
        if e["race_passed"] and e.get("winning_lane"):
            key = f"lane{e['winning_lane']}"
            lanes_won[key] = lanes_won.get(key, 0) + 1
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "live",
        "rounds_allowed": rounds,
        "lane_timeout_seconds": lane_timeout,
        "query_pause_seconds": pause,
        "call_budget": call_budget,
        "lanes": [
            {"lane": lane["lane"], "strategy": lane["strategy"], "model": lane["model"]}
            for lane in repair_race.LANES
        ],
        "queries": entries,
        "summary": {
            "queries": len(entries),
            "completed": len(done),
            "single_shot_passed": baseline,
            "single_shot_pass_rate": round(baseline / len(done), 3) if done else None,
            "race_passed": raced,
            "race_pass_rate": round(raced / len(done), 3) if done else None,
            "round1_wins": round1,
            "round2_recoveries": round2,
            "false_passes": sum(1 for e in done if e["false_pass"]),
            "median_first_pass_ms": _median(
                [e["first_pass_ms"] for e in done if e.get("first_pass_ms") is not None]
            ),
            "median_wall_ms": _median(walls),
            "p90_wall_ms": _p90(walls),
            "median_sequential_ms": _median(seqs),
            "p90_sequential_ms": _p90(seqs),
            "total_model_calls": calls_used,
            "served_models": served,
            "lanes_won": lanes_won,
            "total_elapsed_ms": round((time.perf_counter() - started) * 1000),
        },
    }


def recorded_from_eval(results: dict[str, Any]) -> dict[str, Any]:
    """Recorded replay receipts for the built-in presets (3 per domain),
    clearly labelled as a recorded replay."""
    presets: dict[str, dict[str, Any]] = {}
    for domain in general_benchmarks.BENCHMARK_KEYS:
        bench = general_benchmarks.generate(domain)
        keys = [p["key"] for p in bench.presets]
        for entry in results["queries"]:
            if entry["domain"] != domain or entry["key"] not in keys:
                continue
            if entry["status"] == "skipped_budget":
                continue
            presets.setdefault(domain, {})[entry["key"]] = {
                "initial_mismatch_count": entry["initial_mismatch_count"],
                "race": {
                    "status": entry["status"],
                    "note": "Recorded replay from the measured 4-lane race benchmark",
                    "final_sql": entry["final_sql"],
                    "winning_lane": entry.get("winning_lane"),
                    "winning_round": entry.get("winning_round"),
                    "rounds": entry["rounds"],
                    "wall_ms": entry.get("wall_ms"),
                    "sum_lane_ms": entry.get("sum_lane_ms"),
                    "first_pass_ms": entry.get("first_pass_ms"),
                    "round1_passed_lanes": entry.get("round1_passed_lanes"),
                    # The winner is the fastest passing lane of the winning round.
                    "model": next(
                        (
                            r.get("model")
                            for r in entry["rounds"]
                            if r.get("passed")
                            and r.get("round") == entry.get("winning_round")
                            and r.get("lane") == entry.get("winning_lane")
                        ),
                        None,
                    ),
                },
            }
    return {
        "generated_at": results["generated_at"],
        "source": "recorded_replay",
        "note": (
            "Measured once with live Fireworks lanes on the bundled multi-domain "
            "benchmarks; shown in the UI as a recorded replay, not a live call."
        ),
        "presets": presets,
        "benchmark": {
            "cases": len(results["queries"]),
            "calls": sum(len(q["rounds"]) for q in results["queries"]),
            "verified": sum(q["status"] == "verified" for q in results["queries"]),
            "median_ms": results.get("summary", {}).get("median_wall_ms"),
            "lane_passes": [
                sum(
                    r["passed"]
                    for q in results["queries"]
                    for r in q["rounds"]
                    if r["round"] == 1 and r["lane"] == lane
                )
                for lane in range(1, len(repair_race.LANES) + 1)
            ],
        } if all(q["status"] != "skipped_budget" for q in results["queries"]) else None,
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        prog="python -m rowflow.eval_race",
        description="Measure single-shot vs 4-lane parallel repair on 18 multi-domain queries.",
    )
    parser.add_argument("--dry-run", action="store_true", help="no model calls; validate queries only")
    parser.add_argument("--out", type=Path, default=Path("../docs/race-eval.json"))
    parser.add_argument("--recorded", type=Path, default=Path("../web/src/recordedRace.json"))
    parser.add_argument("--rounds", type=int, default=ROUNDS)
    parser.add_argument("--call-budget", type=int, default=None)
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help=f"per-lane timeout in seconds (default {repair_race.LANE_TIMEOUT_S:g})",
    )
    parser.add_argument(
        "--pause", type=float, default=QUERY_PAUSE_S, help="pause between queries in seconds"
    )
    args = parser.parse_args(argv)

    if args.dry_run:
        return dry_run()
    if advisor.load_api_key() is None:
        print("error: FIREWORKS_API_KEY is not configured; nothing was called", file=sys.stderr)
        return 2
    results = asyncio.run(
        evaluate(rounds=args.rounds, call_budget=args.call_budget, timeout=args.timeout, pause=args.pause)
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    recorded = recorded_from_eval(results)
    args.recorded.parent.mkdir(parents=True, exist_ok=True)
    args.recorded.write_text(json.dumps(recorded, indent=2) + "\n", encoding="utf-8")
    s = results["summary"]
    print(
        f"single-shot {s['single_shot_passed']}/{s['completed']} ({s['single_shot_pass_rate']}) · "
        f"4-lane race {s['race_passed']}/{s['completed']} ({s['race_pass_rate']}) · "
        f"round-2 recoveries {s['round2_recoveries']} · false passes {s['false_passes']} · "
        f"calls {s['total_model_calls']} · median wall {s['median_wall_ms']} ms vs "
        f"sequential {s['median_sequential_ms']} ms"
    )
    print(f"wrote {args.out} and {args.recorded}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
