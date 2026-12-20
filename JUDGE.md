# Judge RowFlow in 2 minutes

**Live demo:** [https://rowflow.duckdns.org](https://rowflow.duckdns.org) — or run the single container below.

**Track:** Indie · **Model category:** Open + closed (Nexus Auto) · **400+ automated tests**

RowFlow verifies SQL reports against an independent pre-join integer-cent Python oracle across **any 2–4 CSV tables** (e-commerce payments, SaaS ARR, marketing ROAS, healthcare claims, or your own exports), races **4 parallel Fireworks Ultra-Fast repair lanes** judged strictly by that oracle (**11/18 → 18/18, +38.9% lift, 0 false passes, 1.25 s median first pass, 3.1× speedup**), and plugs into **Web UI, CLI, 4-tool MCP, and GitHub Actions**. You can reproduce the full walkthrough without an API key.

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
| 0:00 | Click **Try 2,000 orders** on the home screen. | The generated USD benchmark runs **Split payments**. Source and report both total **$504,704.59**, yet **436 orders** split into multiple rows. Click **View or edit SQL** and select a mismatch to pin it in the visual trace. |
| 0:25 | Switch the header to **Any tables & SQL race** → **SaaS B2B ARR** → **Run oracle check** → **Launch 4-lane Fireworks Ultra-Fast race** (or 1-click **Replay recorded race (0 calls)**). | Four specialist lanes race side by side (CTE pre-aggregation, filter/NULL preservation, minimal-diff, derived table). The fastest oracle-passing lane is marked **WINNER**, showing wall time vs sequential speedup and a clean multi-line SQL diff. Click **Apply verified SQL** (auto-rechecks to **0 mismatches**) and **Export verified bundle**. |
| 1:00 | Return to **Payment trace** → scroll to **Built-in strategies** and compare **Original join**, **Distinct amounts**, and **Group by order**. | Original join overstates by **+$1,154,429.19** (954 orders wrong); `SUM(DISTINCT)` silently drops equal payments by **−$28,161.27** (230 orders wrong); **Group by order** passes at **$0.00**. |
| 1:20 | In **Test custom SQL**, run **COALESCE(SUM, 0)**. | Another balanced report (**$0.00** grand-total drift) hides **47 unpaid orders** coerced from `NULL` to `$0.00`. |
| 1:35 | Run the `uv` commands below from `api/`. | `rowflow.check` writes a verified export zip; `rowflow.replay` prints `PASS (0 failures)`; `rowflow.replay --break-one` injects a 1-cent regression and exits 1 naming order `0000001`. |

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
| **18-query multi-domain 4-lane race** (live, 6 queries × 3 domains): single-shot vs race | **11 / 18 (61.1%)** vs **18 / 18 (100%, +38.9% lift)** · **0 false passes** · 72 calls (`docs/race-eval.json`) |
| Race wall time vs sequential lane time | median **2,104.5 ms** vs 6,454 ms → **≈3.1× speedup** (p90 2,377 ms); first oracle pass **1,250.5 ms** |
| Race served models · winning lanes | `deepseek-v4p1-flash-1214-ultrafast` ×50 · `glm-5p3` ×22 · lane 1 ×6, lane 2 ×1, lane 3 ×5, lane 4 ×6 |
| **10-query payment repair benchmark** (live Nexus Auto): round-1 / guided pass | **10 / 10 · 10 / 10** · 10 calls · median round 1,571.5 ms (`docs/repair-eval.json`) |
| Payment repair served models (`model: "auto"`) | `deepseek-v4p1-flash-1214-ultrafast` ×7 · `glm-5p3` ×3 |
| **2,000-order USD benchmark** (orders · items · payments · joined rows) | 2,000 · 3,978 · 2,468 · 5,146 · source **$504,704.59** |
| Built-in strategies: Original join / Distinct amounts / Group by order | +$1,154,429.19 (954 wrong) / −$28,161.27 (230 wrong) / **$0.00 (passes)** |
| Silent-drift traps: Split payments / `COALESCE(SUM, 0)` / `INNER JOIN` | 436 duplicate orders ($0 drift) / 47 unpaid ($0 drift) / 89 dropped (−$4,725) |
| Run creation (2,000 orders) · each custom SQL check | ≈ 0.2 s · ≈ 15–21 ms |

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
