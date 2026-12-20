# Judge RowFlow in 2 minutes

**Live demo:** [https://rowflow.duckdns.org](https://rowflow.duckdns.org) — or run the single container below.

**Track:** Indie · **Model category:** Open + closed (Nexus Auto) · **400+ automated tests**

A report can balance to the cent and still put the wrong amount on 1,952 orders. RowFlow checks each key against the raw records before a report is published. It can also race four Fireworks repairs on reports from other domains. The walkthrough uses recorded model outputs and fresh local checks. No API key or model credits are needed.

## Start it

**One container** (UI and API on one port, public-demo limits on):

```sh
docker build -t rowflow .
docker run --rm -p 8000:8000 rowflow
# open http://127.0.0.1:8000
```

**Or locally** (two terminals, from the repository root): `cd api && uv sync --locked && uv run --locked uvicorn rowflow.main:app --port 8000`, then `cd web && npm ci && npm run dev` and open http://127.0.0.1:5173.

## The walkthrough

| Time | Do this | You should see |
|---|---|---|
| 0:00 | Click **Try 2,000 orders**. | Both totals are **$504,704.59**. The first report has 436 duplicate orders. |
| 0:10 | Choose **Swapped payments** and **Run check**. | All 2,000 IDs appear once, yet 1,952 amounts are wrong. Orders 0000847 and 0001150 have exchanged $1,496.75 and $43.64. |
| 0:30 | Click **Replay recorded repair**. | A saved Nexus answer runs on this input. Watch **1,952 → 0** and download the checked SQL. |
| 0:45 | Open **Any tables & SQL race**, choose **SaaS B2B ARR** and click **Run oracle check**. | Only 466 of 600 accounts appear, and 409 have missing or wrong results. |
| 1:00 | Click **Replay recorded race (0 calls)**. | Two candidates pass. Lane 4 returned the fastest passing response. Compare the original and winning SQL. |
| 1:15 | Click **Apply verified SQL**, then **Export verified bundle**. | RowFlow checks all 600 keys again. The mismatch count drops from 409 to zero. The zip contains the checked SQL, an assertion and a report. |
| 1:35 | Run the first four commands below from `api/`. | The separate payment bundle passes. Injecting a one-cent error with `--break-one` exits 1 and identifies order `0000001`. |

The following terminal example uses a POSIX shell. For the same visual trace on five invented orders, open a fresh tab. The first order shows R$957.56 → R$239.39 → R$478.78 as you change strategies.

```sh
cd api
uv run --locked python -m rowflow.benchmark --out ../demo
uv run --locked python -m rowflow.check --orders ../demo/orders.csv --items ../demo/items.csv \
  --payments ../demo/payments.csv --currency USD --export ../demo/export.zip
uv run --locked python -m rowflow.replay ../demo/export.zip ../demo
uv run --locked python -m rowflow.replay ../demo/export.zip ../demo --break-one
printf 'SELECT o.order_id, COALESCE(SUM(p.cents), 0) AS paid_cents\nFROM orders o LEFT JOIN payments p ON p.order_id = o.order_id\nGROUP BY o.order_id\n' > ../demo/report.sql
uv run --locked python -m rowflow.check --orders ../demo/orders.csv --items ../demo/items.csv \
  --payments ../demo/payments.csv --currency USD --query ../demo/report.sql
```

## Measured benchmarks

| Benchmark | Value |
|---|---:|
| **18-query recorded race** on 6 planted faults in each of three domains | **18/18** verified in round one. Lanes 1–4 passed **11, 18, 12 and 18** respectively in [72 calls](docs/race-eval.json). |
| Full race duration | Median **2,104.5 ms**, p90 **2,377 ms**. Winning response median **1,250.5 ms** excludes verification. |
| Offline replay on five more seeds per domain | **90/90** planted faults detected and **90/90** saved repairs verified. Run `uv run --locked python -m rowflow.replay_race` from `api/`. |
| Race served models · winning lanes | `deepseek-v4p1-flash-1214-ultrafast` ×50 · `glm-5p3` ×22 · lane 1 ×6, lane 2 ×1, lane 3 ×5, lane 4 ×6 |
| **10-query payment repair benchmark** (live Nexus Auto): round-1 / guided pass | **10 / 10 · 10 / 10** · 10 calls · median round 1,571.5 ms (`docs/repair-eval.json`) |
| Payment repair served models (`model: "auto"`) | `deepseek-v4p1-flash-1214-ultrafast` ×7 · `glm-5p3` ×3 |
| **2,000-order USD benchmark** (orders · items · payments · joined rows) | 2,000 · 3,978 · 2,468 · 5,146 · source **$504,704.59** |
| Built-in strategies: Original join / Distinct amounts / Group by order | +$1,154,429.19 (954 wrong) / −$28,161.27 (230 wrong) / **$0.00 (passes)** |
| Silent-drift traps: Split payments / `COALESCE(SUM, 0)` / `INNER JOIN` | 436 duplicate orders ($0 drift) / 47 unpaid ($0 drift) / 89 dropped (−$4,725) |
| Run creation (2,000 orders) · each custom SQL check | ≈ 0.2 s · ≈ 15–21 ms |

In the 10-query payment benchmark, every first repair candidate passed the local oracle, so the counterexample rounds were not needed in this run (the round-2 recovery path is covered by mocked tests). Figures are pinned in the test suite (`api/tests/test_currency_and_benchmark.py`, `test_custom_sql.py`, `test_cli.py`). Larger-scale figures on a real public dataset are in the README.

From `api/`, run `uv run --locked python -m rowflow.eval_replay` to compare a total-only check (6/10 faults caught) with RowFlow (10/10) and recheck saved answers against five additional seeds (50/50 passes). These are seeded faults and repeated executions of the same ten fixes. A [separate live stress run](docs/repair-stress.json) used six calls, producing three verified repairs and three timeouts. Neither live evaluation needed a second round for a passing case.

## Why the verdicts can be trusted

- Every strategy and every custom query is compared **order by order** with totals computed independently in Python from the raw CSV rows, before any join exists. A query that matches the grand total but moves money between orders still fails.
- Missing payments stay **NULL**, never zero; IDs stay text, so leading zeros survive; money is integer cents end to end.
- User SQL runs read-only: one `SELECT` only (checked by DuckDB's own parser), no file or network access, inside a transaction that is always rolled back, with a 5 s limit.
- The export's assertion is computed from `orders LEFT JOIN payments`, so a broken, duplicated or truncated report cannot certify itself.
- The optional Nexus Auto advisor is consent-gated, sends only aggregate counts, can only pick a built-in plan, and is **off in the public demo**. It never approves a result. The live race sends your SQL verbatim, the schema, the contract including filter values, failed checks and abbreviated failure examples. The local checker selects a winner. Remove sensitive values before consenting. Live repair sends your entire SQL, including comments and literals, plus the schema and failure feedback. Remove sensitive text first. Every candidate is checked locally. Leave the server key unset for a replay-only deployment.

## Automate it

- **CLI:** `uv run --locked rowflow check-general --preset saas_arr`, `rowflow check …`, `rowflow replay … --break-one` (see the README's command-line section).
- **Coding agents (MCP):** the zero-dependency stdio server in `.mcp.json` exposes `rowflow_check_sql`, `rowflow_list_benchmarks`, `rowflow_race_repair` (offline recorded replay by default; live only with explicit `allow_live: true`) and `rowflow_export_bundle`.
- **CI:** the composite `action.yml` verifies payment or any-table data, writes a Markdown reconciliation summary to the job summary and fails the workflow on drift.

## Check the code

```sh
cd api && uv run --locked pytest -q && uv run --locked ruff check .
cd ../web && npm test && npm run build
```
