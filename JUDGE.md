# Judge RowFlow in 2 minutes

**Live demo:** [https://rowflow.duckdns.org](https://rowflow.duckdns.org) — or run the one container below.

**Track:** Indie · **Model category:** Open + closed (Nexus Auto)

A finance analyst needs one payment total per order before publishing a report. The example balances to the cent, yet 436 orders appear more than once. RowFlow verifies SQL against raw payment records and produces a regression check. You can reproduce the walkthrough without a key.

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
| 0:00 | Click **Try 2,000 orders** on the home screen. | The generated USD benchmark runs **Split payments**. Source and report both total **$504,704.59**, but 436 orders split into multiple rows. |
| 0:15 | Click **View or edit SQL**. Inspect the extra payment ID in the grouping. Select a mismatch. | The output has 2,515 rows for 2,000 orders. The built-in trace pins that order and shows its payments. |
| 0:35 | Click **Back to custom SQL** and **Replay recorded repair**. | A saved Nexus answer runs against this dataset. The mismatch count moves from 436 to zero. The historical receipt is labeled separately. **Download Nexus SQL** saves the exact checked candidate. |
| 0:55 | Scroll to **Built-in strategies**. Compare Original join, Distinct amounts and Group by order. | Original join overstates by $1,154,429.19. DISTINCT understates by $28,161.27. Group by order passes. Its bundle contains the built-in query and checks. |
| 1:15 | Try **COALESCE(SUM, 0)** and **Run check**. | Another balanced report hides 47 unpaid orders. Live repair is optional and requires consent and a server key. |
| 1:30 | Run the first four `uv` commands below from `api/`. | The bundle passes, then replay with a one-cent change exits 1 and identifies order 0000001. |
| 1:45 | Switch the header to **Any tables & SQL race** → **SaaS B2B ARR** → **Run oracle check** → tick consent → **Launch 4-lane Fireworks Ultra-Fast race**. | Four lanes race side by side (CTE pre-aggregation, filter/NULL preservation, minimal-diff, derived table); the fastest oracle-passing lane is marked **WINNER**, with wall time vs sequential speedup, the winning SQL diff, **Apply verified SQL** and **Export verified bundle**. Without a server key or when rate-limited, a clearly labelled recorded replay of the measured run is shown. |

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

## Measured on the 2,000-order USD benchmark

| | Value |
|---|---:|
| Orders · item rows · payment records · joined rows | 2,000 · 3,978 · 2,468 · 5,146 |
| Source total | $504,704.59 |
| Original join | +$1,154,429.19 · 954 orders wrong |
| Distinct amounts | −$28,161.27 · 230 orders wrong |
| Group by order | $0.00 · passes every check |
| Split payments | 436 duplicate orders, zero grand-total drift |
| Custom SQL: `INNER JOIN` / `COALESCE(SUM, 0)` / `SUM(DISTINCT)` / ungrouped CTE | 89 / 47 / 230 / 954 orders wrong |
| Repair benchmark, 10 broken queries, live Nexus Auto: round-1 pass / guided pass | **10 / 10 · 10 / 10** · 10 calls · median round 1,571.5 ms (`docs/repair-eval.json`) |
| Served models (`model: "auto"`) | `deepseek-v4p1-flash-1214-ultrafast` ×7 · `glm-5p3` ×3 |
| **18-query multi-domain 4-lane race** (live, 6 queries per domain): single-shot vs race | **11 / 18 (61.1%)** vs **18 / 18 (100%)** · 0 false passes · 72 calls (`docs/race-eval.json`) |
| Race wall time vs sequential lane time | median **2,104.5 ms** vs 6,454 ms → **≈3.1× speedup** (p90 2,377 ms); first oracle pass 1,250.5 ms |
| Race served models · lanes that won | `deepseek-v4p1-flash-1214-ultrafast` ×50 · `glm-5p3` ×22 · lane 1 ×6, lane 2 ×1, lane 3 ×5, lane 4 ×6 |
| Run creation (ingest, reference, load, baseline) | ≈ 0.2 s |
| Each custom SQL check | ≈ 15–21 ms |

Every first repair candidate passed the local oracle, so the counterexample rounds were not needed in this run (the round-2 recovery path is covered by mocked tests). Figures are pinned in the test suite (`api/tests/test_currency_and_benchmark.py`, `test_custom_sql.py`, `test_cli.py`). Larger-scale figures on a real public dataset are in the README.

From `api/`, run `uv run --locked python -m rowflow.eval_replay` to compare a total-only check (6/10 faults caught) with RowFlow (10/10) and recheck saved answers against five additional seeds (50/50 passes). These are seeded faults and repeated executions of the same ten fixes. A [separate live stress run](docs/repair-stress.json) used six calls, producing three verified repairs and three timeouts. Neither live evaluation needed a second round for a passing case.

## Why the verdicts can be trusted

- Every strategy and every custom query is compared **order by order** with totals computed independently in Python from the raw CSV rows, before any join exists. A query that matches the grand total but moves money between orders still fails.
- Missing payments stay **NULL**, never zero; IDs stay text, so leading zeros survive; money is integer cents end to end.
- User SQL runs read-only: one `SELECT` only (checked by DuckDB's own parser), no file or network access, inside a transaction that is always rolled back, with a 5 s limit.
- The export's assertion is computed from `orders LEFT JOIN payments`, so a broken, duplicated or truncated report cannot certify itself.
- The optional Nexus Auto advisor is consent-gated, sends only aggregate counts, can only pick a built-in plan, and is **off in the public demo**. It never approves a result. The 4-lane race sends only the table schema, the contract, your SQL, failing check names and anonymized failure shapes (child-row counts and rounded amounts — no key values or rows); the same local oracle decides which lane, if any, wins. Live repair sends your entire SQL, including comments and literals, plus the schema and failure feedback. Remove sensitive text first. Every candidate is checked locally. Leave the server key unset for a replay-only deployment.

## Automate it

- **CLI:** `uv run --locked rowflow check-general --preset saas_arr`, `rowflow check …`, `rowflow replay … --break-one` (see the README's command-line section).
- **Coding agents (MCP):** the zero-dependency stdio server in `.mcp.json` exposes `rowflow_check_sql`, `rowflow_list_benchmarks`, `rowflow_race_repair` (offline recorded replay by default; live only with explicit `allow_live: true`) and `rowflow_export_bundle`.
- **CI:** the composite `action.yml` verifies payment or any-table data, writes a Markdown reconciliation summary to the job summary and fails the workflow on drift.

## Check the code

```sh
cd api && uv run --locked pytest -q && uv run --locked ruff check .
cd ../web && npm test && npm run build
```
