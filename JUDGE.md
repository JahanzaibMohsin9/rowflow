# Judge RowFlow in 2 minutes

**Track:** Indie · **Model category:** Open + closed (Nexus Auto)

RowFlow finds the reporting bug that hides in almost every order-level revenue query: joining order items to payments repeats each payment once per item. It traces the drift to individual orders, compares SQL repairs, checks *your own* SQL, and exports a verified query plus a conservation assertion you can replay in CI. Everything is deterministic and local; no API key is needed.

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
| 0:00 | The synthetic sample opens on order **RF-1042** (2 items, two R$239.39 payments). Click **Original join**, **Distinct amounts**, **Group by order**. | R$957.56 → R$239.39 → R$478.78. The trace shows each payment copied per item, then the equal payment dropped, then each counted once. |
| 0:20 | **Import CSVs → Try 2,000-order USD dataset** (generated, original, fixed seed). | Original join **+$1,154,429.19**, **954 / 2,000** orders wrong. The worst order: one $1,496.75 payment reported as $11,974.00 across 8 items. |
| 0:40 | Click **Distinct amounts** — the usual "fix". | **−$28,161.27**, 230 orders wrong: `SUM(DISTINCT)` silently drops separate payments of the same amount. **Trace equal payments** shows the skipped one. |
| 0:55 | Click **Group by order**. | **$0.00**, every per-order check passes; **Export verified bundle** unlocks. |
| 1:05 | **Test custom SQL** → **COALESCE(SUM, 0)** → **Run check**. Edit the SQL or paste your own. | Grand-total drift **$0.00**, yet **47 orders wrong**: unpaid orders reported as $0 instead of NULL. Each wrong order is listed with its exact drift; click one to find it in the ledger. |
| 1:20 | Tick the consent box → **Repair with Fireworks Nexus**. | Counterexample-guided repair: each round's candidate is judged by the local oracle; the receipt shows mismatches per round, served model and latency, and **Apply verified SQL** loads a passing query. Without a key or when rate-limited, a clearly labelled recorded replay is shown instead. |
| 1:30 | Terminal, from `api/`: the CLI block below. | `check` exits 0 and writes the bundle; `replay` prints `PASS (0 failures)`; `replay --break-one` exits 1 naming the order it changed; `check --query` exits 1 naming all 47 unpaid orders. |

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
| Custom SQL: `INNER JOIN` / `COALESCE(SUM, 0)` / `SUM(DISTINCT)` / ungrouped CTE | 89 / 47 / 230 / 954 orders wrong |
| Repair benchmark, 10 broken queries, live Nexus Auto: round-1 pass / guided pass | **10 / 10 · 10 / 10** · 10 calls · median round 1,571.5 ms (`docs/repair-eval.json`) |
| Served models (`model: "auto"`) | `deepseek-v4p1-flash-1214-ultrafast` ×7 · `glm-5p3` ×3 |
| Run creation (ingest, reference, load, baseline) | ≈ 0.2 s |
| Each custom SQL check | ≈ 15–21 ms |

Every first repair candidate passed the local oracle, so the counterexample rounds were not needed in this run (the round-2 recovery path is covered by mocked tests). Figures are pinned in the test suite (`api/tests/test_currency_and_benchmark.py`, `test_custom_sql.py`, `test_cli.py`). Larger-scale figures on a real public dataset are in the README.

## Why the verdicts can be trusted

- Every strategy and every custom query is compared **order by order** with totals computed independently in Python from the raw CSV rows, before any join exists. A query that matches the grand total but moves money between orders still fails.
- Missing payments stay **NULL**, never zero; IDs stay text, so leading zeros survive; money is integer cents end to end.
- User SQL runs read-only: one `SELECT` only (checked by DuckDB's own parser), no file or network access, inside a transaction that is always rolled back, with a 5 s limit.
- The export's assertion is computed from `orders LEFT JOIN payments`, so a broken, duplicated or truncated report cannot certify itself.
- The optional Nexus Auto advisor is consent-gated, sends only aggregate counts, can only pick a built-in plan, and is **off in the public demo**. It never approves a result. The repair loop sends only the fixed schema, your SQL and anonymized failure shapes (no IDs or rows); every candidate it returns must pass the same local oracle before it is offered as verified.

## Check the code

```sh
cd api && uv run --locked pytest -q && uv run --locked ruff check .
cd ../web && npm test && npm run build
```
