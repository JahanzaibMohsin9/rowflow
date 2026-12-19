# RowFlow

RowFlow shows how joining order items to payments can change a report. This starter runs three read-only SQL strategies in DuckDB over **five synthetic orders**. It requires no API key and makes no model calls. It does not currently accept uploads or arbitrary queries.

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

Open [RowFlow](http://127.0.0.1:5173). Vite proxies /api to the local backend. On Windows PowerShell, use npm.cmd if execution policy blocks npm.ps1. Inspect the [API schema](http://127.0.0.1:8000/docs) or [sample response](http://127.0.0.1:8000/api/sample).

## Try an order

Select RF-1042. It contains two items and two different payments of R$239.39 each.

| Strategy | Payment total | Why |
|---|---:|---|
| Original join | R$957.56 | Each payment appears once for each item. |
| Distinct amounts | R$239.39 | Two different payments have the same amount. |
| Group by order | R$478.78 | Each child table contributes at most one summary per order. |

Inspect the SQL in the browser. All amounts use integer cents. An order missing its payment shows “Missing”. The comparison covers recorded payments in the fixture. It does not establish a business definition of revenue.

## Check the starter

```sh
cd api
uv run --locked pytest -q
uv run --locked ruff check .
cd ../web
npm run build
```

The initial project structure and synthetic demonstration were prepared with OpenAI Codex.
