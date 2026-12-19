# RowFlow

**Judging?** Start with [JUDGE.md](JUDGE.md) — the 2-minute walkthrough and measured figures.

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

## Run in one container

```sh
docker build -t rowflow .
docker run --rm -p 8000:8000 rowflow     # open http://127.0.0.1:8000
```

FastAPI serves the built frontend and the API from one process (`/api/*` takes priority; other paths fall back to `index.html`). The image runs as a non-root user, contains no secrets or data (see `.dockerignore`), and starts in **public-demo mode** (`ROWFLOW_PUBLIC_DEMO=1`):

| Setting | Local (default) | Public demo |
|---|---:|---:|
| Upload size per file | 25 MiB | 2 MiB |
| Rows per table | 250,000 | 20,000 |
| Expanded naive-join rows | 2,000,000 | 200,000 |
| Concurrent runs · idle expiry | 8 · 30 min | 24 · 10 min |
| Optional model advisor | consent-gated | off (no paid calls possible) |

Oversized uploads are refused from their `Content-Length` before the body is parsed. The sample, the 2,000-order benchmark, the custom SQL tester and export all work in public-demo mode, and the UI states that uploads are processed in server memory and never stored. Use `-e ROWFLOW_PUBLIC_DEMO=0` for local-size limits. The container honours `PORT`. Runs live in process memory, so deploy it as **one instance with one worker** on a host that keeps the process running between requests; `GET /api/config` reports the active mode and limits.

## Try an order

The built-in synthetic sample loads immediately with RF-1042 in the order trace: it contains two items and two different payments of R$239.39 each. Switch between **Original join**, **Distinct amounts** and **Group by order** at the top right.

| Strategy | Payment total | Why |
|---|---:|---|
| Original join | R$957.56 | Each payment appears once for each item. |
| Distinct amounts | R$239.39 | Two different payments have the same amount. |
| Group by order | R$478.78 | Each child table contributes at most one summary per order. |

The sample uses five invented orders. It is not a business export.

## Try the 2,000-order USD benchmark

Choose **Import CSVs**, then **Try 2,000-order USD dataset**. RowFlow generates a deterministic, fully original e-commerce dataset (fixed seed, standard library only, no third-party licence) and analyzes it in about 0.2 s. It contains every shape that breaks a naive join: multi-item fan-out up to 8 lines, equal split payments, gift-card + card splits, orders with no item rows, unpaid orders (NULL, never $0), negative refund records, zero-padded order IDs and extra, reordered columns. The same data is available from `POST /api/runs/demo-benchmark`.

| Benchmark (seed 20261219) | Value |
|---|---:|
| Orders · item rows · payment records · joined rows | 2,000 · 3,978 · 2,468 · 5,146 |
| Source total | $504,704.59 |
| Original join | +$1,154,429.19 · 954 orders wrong |
| Distinct amounts | −$28,161.27 · 230 orders wrong |
| Group by order | $0.00 · passes every check |
| Orders without items / without payments / with equal payments | 89 / 47 / 230 |

## Test your own SQL

After any import (or the benchmark), choose **Test custom SQL**. Pick one of four realistic broken queries or paste your own read-only `SELECT` over `orders(order_id)`, `items(order_id, item_id)` and `payments(order_id, payment_id, cents)`, returning `order_id` and `paid_cents` (integer cents) and optionally `item_count` and `payment_count`. **Run check** verifies it per order against the same independent Python totals as the built-in plans and lists the orders it gets wrong, largest drift first, beside the verified **Group by order** total. Click an order to find it in the ledger. It is deterministic and local: no model call, nothing exported.

Results on the 2,000-order USD benchmark:

| Broken query | Orders wrong | Grand-total drift | Failing checks |
|---|---:|---:|---|
| `INNER JOIN` to items | 89 | −$4,725.00 | order set, grand total |
| `COALESCE(SUM, 0)` | 47 | **$0.00** | amount per order only — the total looks right |
| `SUM(DISTINCT)` | 230 | −$28,161.27 | amount per order, grand total |
| Ungrouped CTE join (counts use `DISTINCT`) | 954 | +$1,154,429.19 | amount per order, grand total |

Sandbox: the query must be a single `SELECT`/`WITH` statement (DuckDB's own parser must agree); DDL/DML and session keywords (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `CREATE`, `ALTER`, `COPY`, `ATTACH`, `PRAGMA`, `CALL`, `SET`, `INSTALL`, `LOAD`, …) and file/system functions (`read_csv`, `glob`, `query`, `getenv`, …) are refused, ignoring comments and string literals. It runs in the run's DuckDB connection (external access and extension loading disabled) inside a transaction that is always rolled back, with a 5 s interrupt, a 300,000-row cap and a 20,000-character limit.

## Repair with Fireworks Nexus Auto (counterexample-guided)

After **Test custom SQL** finds a query wrong, tick the consent box and choose **Repair with Fireworks Nexus**. RowFlow then asks Fireworks Nexus Auto (`model: "auto"`, 12 s timeout per round, bounded reply) for a corrected query and runs it through the same sandbox and independent oracle. If it still fails, the new failing checks and up to three **anonymized counterexample shapes** (item and payment counts, amounts rounded to whole currency units, expected-vs-got pattern and ratio) are fed into the next round, for at most three rounds. The loop stops the moment a candidate passes; the UI shows a per-round receipt (served model, latency, mismatches per round, failing checks) and **Apply verified SQL**.

- **Privacy:** the request contains only the fixed table schema, your SQL, failing check names/counts and those anonymized shapes — never order IDs, payment IDs, raw rows, file names or source column names. Pinned by tests.
- **Trust:** the model only proposes SQL; `custom_sql.check_custom_sql()` (sandbox + independent Python totals) is the sole judge. Unsafe candidates are refused by the sandbox and the refusal is fed back.
- **Cost and failure:** opt-in per request, at most 4 repair requests per run (quota reserved atomically before any call), each up to 3 model calls. Without a key, on rate limit, timeout or malformed output the loop stops with an honest status and the deterministic tester still works. In public-demo mode repair is rate-limited per IP (3 requests per 10 minutes).
- **Recorded replay:** `web/src/recordedRepair.json` holds receipts measured once on the 2,000-order USD benchmark for the four presets; the UI labels them as a recorded replay (not a live call) when live repair is unavailable or rate-limited.

Measure the repair loop yourself (writes `docs/repair-eval.json`; 10 broken queries, round-1 single-shot vs up-to-3-round guided, served models, median latency; `--dry-run` validates the queries without any model call):

```sh
cd api
uv run --locked python -m rowflow.eval_repair --dry-run
uv run --locked python -m rowflow.eval_repair --call-budget 20   # live; needs FIREWORKS_API_KEY
```

**Measured once live** (2026-12-19T19:22:43Z, 10 model calls of a 20-call budget, `docs/repair-eval.json`):

| Repair benchmark, 2,000-order USD dataset | Result |
|---|---:|
| Broken queries (10 distinct analyst mistakes) | 10 |
| Round-1 single-shot pass (oracle-verified) | **10 / 10** |
| Counterexample-guided pass, up to 3 rounds | **10 / 10** |
| Model calls used | 10 |
| Median round latency | 1,571.5 ms |
| Served models (`model: "auto"`) | `deepseek-v4p1-flash-1214-ultrafast` ×7 · `glm-5p3` ×3 |

Every first-round candidate already passed the independent oracle on this benchmark, so no query needed a second round; round-1 and guided pass rates are therefore equal here. The counterexample feedback and round-2 recovery path are covered by mocked tests, not exercised in this live run. The four preset receipts from the same run ship as `web/src/recordedRepair.json` (labelled recorded replay in the UI).

## Use your own CSVs

Choose **Import CSVs**, supply three UTF-8 CSV files with header rows, press **Check files** to review the detected columns, pick the report currency (**BRL**, **USD**, **EUR** or **GBP**), then **Start analysis**:

| File | Required fields | Accepted source column names |
|---|---|---|
| Orders | `order_id` | `order_id` |
| Items | `order_id`, `item_id` | `order_id`; `order_item_id` or `item_id` |
| Payments | `order_id`, `payment_id`, `amount` | `order_id`; `payment_sequential` or `payment_id`; `payment_value`, `payment_amount` or `amount` |

Extra columns are accepted and discarded immediately (the Olist dataset exports work as-is). Headers are trimmed and a UTF-8 BOM is tolerated. IDs are preserved literally — leading zeros, case and punctuation survive. Column matching is case-insensitive. When a field has no match or several matches, the importer shows a dropdown of that file's headers so you choose the column; analysis cannot start until every field is mapped and no column is used twice in one file. The confirmed mapping is sent to `POST /api/runs` as a JSON `mapping` form field (it can also be supplied directly through the API).

The confirmed report definition is fixed: **one row per order · sum of recorded payment records · the chosen currency** (BRL by default). The currency only changes labels and the export contract; every amount is computed in exact integer cents. All order statuses are included. This is the total of recorded payment records, not net revenue, recognized revenue or cash received.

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
2. **Execution** runs the built-in strategy templates in one in-memory DuckDB connection per run, with external access and extension loading disabled. Two optional paths accept SQL — the **Test custom SQL** checker and the consent-gated repair loop — and neither is ever trusted: a user or model query must be a single read-only `SELECT`, runs inside an always-rolled-back transaction with a timeout and row cap, and is judged only by the same independent per-order oracle as the built-in templates.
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

## Command line and CI

The same ingestion, independent reference and verification run from a terminal. Exit codes: **0** every check passes, **1** conservation fails (offending order IDs and exact cent differences are printed), **2** unusable input.

```sh
cd api
# Write the deterministic 2,000-order USD benchmark as CSV files
uv run --locked python -m rowflow.benchmark --out ../demo

# Verify a built-in strategy (default group_children) and write the export bundle
uv run --locked python -m rowflow.check --orders ../demo/orders.csv --items ../demo/items.csv \
  --payments ../demo/payments.csv --currency USD --export ../demo/export.zip

# Verify YOUR report query in CI (same sandbox as the in-app tester)
uv run --locked python -m rowflow.check --orders ../demo/orders.csv --items ../demo/items.csv \
  --payments ../demo/payments.csv --currency USD --query report.sql

# Replay the export: generated load statements + assert_conservation.sql in a fresh DuckDB
uv run --locked python -m rowflow.replay ../demo/export.zip ../demo
uv run --locked python -m rowflow.replay ../demo/export.zip ../demo --break-one
```

`rowflow.check` options: `--strategy naive_join|distinct_amounts|group_children`, `--query FILE`, `--currency`, `--mapping JSON`, `--export ZIP` (built-in strategy only, written when it passes), `--limit N`, `--json`. `rowflow.replay` runs the bundle's own `repaired.sql` and the exact generated load statements against `orders.csv`, `items.csv` and `payments.csv` in the folder (rename with `--orders/--items/--payments`) and prints `PASS (0 failures)` or every failing `(order_id, failure)` row. `--break-one` freezes the correct report and adds one cent to one order's total — a simulated regression the assertion must name (changing an input row instead would move both sides of the comparison, because the view recomputes from the inputs).

On the benchmark, `check` with a `COALESCE(SUM(p.cents), 0)` query exits 1 with a **$0.00** grand-total drift and names all 47 unpaid orders; `replay --break-one` exits 1 naming order `0000001`.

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
| `GET /api/config` | Deployment mode and upload limits (no secrets) |
| `POST /api/runs/preview` | Header-only column-mapping check before analysis; returns each file's `headers`. With `partial=true`, unresolved fields are `null` and listed in `issues` instead of failing |
| `POST /api/runs` | Multipart upload (`orders`, `items`, `payments`, optional `mapping`, `metric`, `currency` = `BRL`\|`USD`\|`EUR`\|`GBP`) → 201 run summary and baseline |
| `GET /api/sql-presets` | The four broken example queries for the custom SQL tester |
| `POST /api/runs/{id}/repair-sql` | Consent-gated counterexample-guided repair (`{"sql": "...", "consent": true}`) → per-round receipts and, only if the oracle passes it, `final_sql` |
| `POST /api/runs/{id}/check-sql` | Verify a read-only `SELECT` (`{"sql": "..."}`) per order against the reference; 422 with a reason when refused |
| `POST /api/runs/demo-benchmark` | Create a run from the bundled deterministic 2,000-order USD benchmark |
| `GET /api/runs/{id}/orders` | Paged evidence list (`strategy`, `filter=changed\|missing\|all\|equal_payments`, server-side `search` on order IDs, `cursor`, `limit` ≤ 100). `missing` covers orders without item rows **and** orders without payment records; `total` is the filtered count, `mismatch_count` the strategy-wide count |
| `GET /api/runs/{id}/orders/{key}` | One order trace by opaque key |
| `POST /api/runs/{id}/compare` | Run and verify strategies (`{"strategies": [...], "advice": false}`) |
| `GET /api/runs/{id}/export?strategy=...` | Export zip for a passing strategy |
| `DELETE /api/runs/{id}` | Discard the run and its connection |

Runs live in memory only, in a bounded store (8 runs, 30-minute idle expiry, 410 on expiry, 413 on size limits, 422 on invalid input, 409 when verification or export is blocked). Errors are structured with row/column hints and never include tracebacks or raw cell contents.

## Known limits

- Single process and worker, no accounts or tenancy; runs live in memory and are lost on restart. Expose it publicly only in public-demo mode, as one instance.
- One metric, one currency per run (BRL, USD, EUR or GBP, all with two decimals; no conversion between currencies); an intentional item-level report needs a different contract.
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
