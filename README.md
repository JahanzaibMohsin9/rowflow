# RowFlow

RowFlow shows how joining order items to payments can silently change a report, traces the difference to individual orders, compares SQL repairs, and exports a corrected query with checks that catch the same mistake tomorrow.

It runs entirely on your machine: a FastAPI + DuckDB backend and a React + TypeScript frontend. No API key is required and the deterministic path makes no model calls.

| Original join: two R$239.39 payments counted once per item | Distinct amounts: the second equal payment is dropped |
|---|---|
| ![Original join on synthetic order RF-1042 reports R$957.56 against a R$478.78 source](docs/sample-original-join.png) | ![Distinct amounts on synthetic order RF-1042 reports R$239.39 against a R$478.78 source](docs/sample-distinct-amounts.png) |

<sub>Screenshots use the built-in synthetic sample (invented orders), not real data.</sub>

## Run locally

Use Python 3.12, uv, Node.js 24 and npm. Run each block from the repository root in a separate terminal.

**API**

```sh
cd api
uv sync --locked --python 3.12
uv run --locked uvicorn rowflow.main:app --host 127.0.0.1 --port 8000
```

**Web**

```sh
cd web
npm ci
npm run dev
```

Open [RowFlow](http://127.0.0.1:5173). Vite proxies `/api` to the local backend. On Windows PowerShell, use `npm.cmd` if execution policy blocks `npm.ps1`. The API schema is at [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

## Try an order

The built-in synthetic sample loads immediately with RF-1042 in the order trace: it contains two items and two different payments of R$239.39 each. Switch between **Original join**, **Distinct amounts** and **Group by order** at the top right.

| Strategy | Payment total | Why |
|---|---:|---|
| Original join | R$957.56 | Each payment appears once for each item. |
| Distinct amounts | R$239.39 | Two different payments have the same amount. |
| Group by order | R$478.78 | Each child table contributes at most one summary per order. |

The sample uses five invented orders. It is not a business export.

## Use your own CSVs

Choose **Import CSVs**, supply three UTF-8 CSV files with header rows, press **Check files** to confirm the detected columns, then **Start analysis**:

| File | Required fields | Accepted source column names |
|---|---|---|
| Orders | `order_id` | `order_id` |
| Items | `order_id`, `item_id` | `order_id`; `order_item_id` or `item_id` |
| Payments | `order_id`, `payment_id`, `amount` | `order_id`; `payment_sequential` or `payment_id`; `payment_value`, `payment_amount` or `amount` |

Extra columns are accepted and discarded immediately (the Olist dataset exports work as-is). Headers are trimmed and a UTF-8 BOM is tolerated. IDs are preserved literally — leading zeros, case and punctuation survive. Column matching is case-insensitive; zero matches or several matches stop the import with an explicit message before any analysis runs. An explicit mapping can also be supplied to `POST /api/runs` as a JSON `mapping` form field.

The confirmed report definition is fixed: **one row per order · sum of recorded payment records · BRL**. All order statuses are included. This is the total of recorded payment records, not net revenue, recognized revenue or cash received.

**Limits and validation**

- 25 MiB per file, 250,000 rows per table, 1 MiB per field, and 2,000,000 rows for the expanded naive join; exceeding any limit is refused with an actionable message.
- Required keys must be non-blank and contain no control characters.
- Order IDs must be unique; `(order_id, item_id)` and `(order_id, payment_id)` must be unique. Violations are refused with the offending row number.
- Amounts must be plain decimal strings with a dot separator and at most two decimals (`239.39`, `75`, `-12.50`). Commas, exponents, `NaN`/`Infinity`, more than two decimals and magnitudes beyond R$10 trillion are rejected — never rounded. Everything is computed in integer cents.
- Zero is a valid amount and stays zero. An order with no payment records reports **NULL**, never zero.
- Negative amounts (reversals, adjustments) are accepted and preserved exactly.
- Child rows whose `order_id` is not in the orders file are exposed as **orphans**; the run is created for inspection, but comparison, verification and export are blocked until the input is fixed.

## How it works

1. **Ingestion** parses the three bounded streams into normalized rows and builds an **independent reference in Python** from the raw payment identities and integer-cent sums — before any join exists. The reference stores the order set, item counts, payment counts, sums, equal-amount flags and source row references.
2. **Execution** runs approved SQL templates in one in-memory DuckDB connection per run, with external access and extension loading disabled. Users and models never supply SQL.
3. **Verification** compares the executed result against the reference for every order. Each check reports pass/fail, a mismatch count and sample order IDs:
   - result contains exactly the source orders; one row per order;
   - item count and payment-record count per order;
   - payment amount per order (NULL equals only NULL);
   - each payment record contributes exactly once (checked through the strategy's own pre-aggregation rows; for `SUM(DISTINCT)` at order level, because SQL cannot attribute which equal payment survives);
   - pre-aggregation row count per order is the expected fan-out;
   - grand total in cents equals the source total.
   An offsetting error that preserves the grand total still fails, because amounts are checked order by order.
4. **Trace** shows, for one order, the source CSV row numbers, the joined item × payment pairs (bounded and disclosed when truncated), and how each strategy counts every payment.

Strategies compared:

| Key | What it does |
|---|---|
| `naive_join` (baseline) | `orders LEFT JOIN items LEFT JOIN payments`, then `SUM(p.cents)` |
| `distinct_amounts` | Same join with `SUM(DISTINCT p.cents)` — loses legitimate equal-amount payments |
| `group_children` | Each child table summarized by `order_id` before joining — every payment and item contributes once |

## Export

**Export verified bundle** unlocks only when the selected strategy passes every check on the current input. The bundle is a zip with fixed names:

- `repaired.sql` — input table schema, a runnable load example using the column names detected in this import (every column read as text with `all_varchar = true` and only the mapped columns projected by name, so extra or reordered columns are fine and leading zeros survive; amounts converted exactly via `DECIMAL(18, 2)` to integer cents), the exact executed strategy query as a view named `reported`, and replay notes;
- `assert_conservation.sql` — returns **zero rows** only when the `reported` view is correct: exactly one row per source order, each order's total equal to the sum of its raw payment records (missing payments stay NULL, never zero), and matching payment counts. The expectation is computed from `orders LEFT JOIN payments`, so a broken, duplicated or truncated report — including a dropped order with no payments — fails and names the order and the reason. An empty report or empty input also fails instead of passing vacuously;
- `reconciliation_report.json` — contract, input counts and mapping, warnings, strategy, timings, every check and its sample IDs, affected-order count, replay steps, version;
- `affected_orders.csv` — one line per order whose total was wrong in the original naive report, with the source, original and repaired totals. Written with RFC-4180 quoting (commas, quotes and newlines inside IDs stay in one field) and formula-neutralized for spreadsheets.

Replay in a fresh DuckDB:

```sql
.read repaired.sql
-- uncomment the example INSERTs in repaired.sql and run them from the folder
-- holding orders.csv / items.csv / payments.csv
.read assert_conservation.sql   -- zero rows = reconciled
```

## Optional Nexus Auto advice

The advisor is off unless you tick **Ask Nexus on compare** before **Compare all strategies** (API: `"advice": true` on `POST /api/runs/{id}/compare`) **and** set `FIREWORKS_API_KEY` in a root `.env` (copy `.env.example`). It sends only a fixed structural summary — row counts, key multiplicities, missingness, equal-amount counts — with no order IDs, rows, filenames or column names. The reply is strictly validated; the model may only choose `group_children`, `distinct_amounts` or `ask_user` (a request for clarification that executes nothing) — never SQL. A proposed plan runs locally and is verified by the same checks as any built-in strategy; the response distinguishes a recommendation, an executed strategy and a clarification request. The per-run call quota is reserved before the provider request, so simultaneous requests cannot overspend. Without a key, on timeout, provider error or malformed output the app shows “Built-in checks only” and remains fully usable. Usage of the live path may incur Fireworks charges.

## Evaluation

```sh
cd api
uv run --locked python -m rowflow.evaluate            # bundled fixtures
uv run --locked python -m rowflow.evaluate --data ../data/olist_extracted --runs 5
uv run --locked python -m rowflow.evaluate --json
```

The command reports the input profile, hardware, dependency versions, cold ingest/reference/load timings, per-strategy cold and median warm SQL timings, mismatch counts and failed checks. Model latency is not measured by the evaluator.

**Measured on this machine** (Windows 11, 14 CPUs, Python 3.12.10, DuckDB 1.5.6, RowFlow 0.2.0), reproduced by the shipping code:

| Input | Orders | Item rows | Payment records | Joined rows | Source total | Naive join | Distinct amounts | Group by order |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Bundled `basic` fixture | 5 | 7 | 6 | 11 | R$703.68 | +R$656.78 · 2 orders wrong | −R$239.39 · 1 order wrong | R$0.00 · passes |
| [Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) sample | 99,441 | 112,650 | 103,886 | 118,434 | R$16,008,872.12 | +R$4,461,854.54 · 9,802 orders wrong | −R$17,869.28 · 282 orders wrong | R$0.00 · passes |

On the Olist sample the cold run took about 2.6 s ingest, 1.0 s reference and 9.3 s DuckDB load; each strategy query took about 0.65 s cold and 0.64–0.67 s warm (median of 5). The Olist figures reproduce an earlier independent SQLite check of the same join error; the Olist CSVs are not included in this repository. That dataset is CC BY-NC-SA 4.0; review its license and the event rules before using it or its figures.

## API

| Operation | Purpose |
|---|---|
| `GET /api/health`, `GET /api/sample` | Liveness and the synthetic demonstration |
| `POST /api/runs/preview` | Header-only column-mapping check before analysis |
| `POST /api/runs` | Multipart upload (`orders`, `items`, `payments`, optional `mapping`, `metric`, `currency`) → 201 run summary and baseline |
| `GET /api/runs/{id}/orders` | Paged evidence list (`strategy`, `filter=changed\|missing\|all\|equal_payments`, server-side `search` on order IDs, `cursor`, `limit` ≤ 100). `missing` covers orders without item rows **and** orders without payment records; `total` is the filtered count, `mismatch_count` the strategy-wide count |
| `GET /api/runs/{id}/orders/{key}` | One order trace by opaque key |
| `POST /api/runs/{id}/compare` | Run and verify strategies (`{"strategies": [...], "advice": false}`) |
| `GET /api/runs/{id}/export?strategy=...` | Export zip for a passing strategy |
| `DELETE /api/runs/{id}` | Discard the run and its connection |

Runs live in memory only, in a bounded store (8 runs, 30-minute idle expiry, 410 on expiry, 413 on size limits, 422 on invalid input, 409 when verification or export is blocked). Errors are structured with row/column hints and never include tracebacks or raw cell contents.

## Known limits

- Localhost, single worker, no accounts or tenancy; do not expose it as a public upload service.
- One metric and one currency (BRL); an intentional item-level report needs a different contract.
- The export assertion guards the `reported` view against a broken query; it does not detect tampering with the input tables themselves.
- `SUM(DISTINCT)` attribution is shown by payment row order; SQL itself does not say which equal payment survives.
- Expired-run memory covers the most recently expired runs; older IDs return 404.

## Check the code

```sh
cd api
uv run --locked pytest -q
uv run --locked ruff check .
cd ../web
npm test
npm run build
```

## Attribution

- Earlier on 19 December 2026 (during the build week), OpenAI Codex assisted with research, planning, an independent SQLite feasibility check and the initial scaffold. The implementation, tests, UI, export and evaluation were then developed in Claude Code sessions routed through Fireworks Nexus Auto. All verification, comparison and export logic is deterministic and runs locally; the model suggestion path is optional, off by default, and never approves a result.
- Fixtures under `api/fixtures/` are original, invented data.
- The [Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) is referenced for the measured figures above and is not redistributed here.
