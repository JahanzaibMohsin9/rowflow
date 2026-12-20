"""Re-run the saved SQL on fresh synthetic inputs, with no model requests."""

import json
from pathlib import Path

from . import eval_race, general_benchmarks, general_runs, general_sql

RECEIPT = Path(__file__).resolve().parents[2] / "docs" / "race-eval.json"
SEEDS = (613, 1709, 27011, 19123, 311299)


def replay(seed: int | None = None) -> tuple[int, int, int]:
    """Return failures detected, repairs verified, cases attempted."""
    cases = eval_race.all_queries()
    recorded = json.loads(RECEIPT.read_text(encoding="utf8"))["queries"]
    winners = {(q["domain"], q["key"]): q["final_sql"] for q in recorded}
    detected = verified = 0
    for domain in general_benchmarks.BENCHMARK_KEYS:
        bench = general_benchmarks.generate(domain, seed=seed)
        run = general_runs.build_general_run(bench.files, bench.contract)
        try:
            for case in cases:
                if case["domain"] != domain:
                    continue
                detected += not general_sql.check_general_sql(run, case["sql"])["passed"]
                sql = winners[domain, case["key"]]
                verified += general_sql.check_general_sql(run, sql)["passed"]
        finally:
            run.close()
    return detected, verified, len(cases)


def main() -> int:
    print("Three domains per seed. Reusing saved winners. No model calls.")
    success = True
    for seed in (None, *SEEDS):
        detected, verified, total = replay(seed)
        success &= detected == verified == total
        print(f"{seed or 'Original':>8}   faults detected {detected}/{total}   "
              f"repairs verified {verified}/{total}")
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
