"""RowFlow local API. Localhost only, one worker, no auth claims.

Synchronous handlers run blocking DuckDB work off the event loop. The
original /api/sample endpoint is preserved as the smoke test.
"""

from __future__ import annotations

import csv
import io
import logging
from typing import Annotated

from fastapi import FastAPI, File, Form, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import advisor, benchmark, custom_sql, engine, exports, reports
from .errors import InvalidInput, RowFlowError, RunBlocked, TooLarge
from .ingestion import MAX_FILE_BYTES, ingest, preview_columns, preview_mapping
from .money import CURRENCIES, DEFAULT_CURRENCY
from .reference import build_reference
from .runs import Run, RunStore, new_run_id, new_run_secret
from .sample import Sample, analyze_sample
from .schemas import (
    CompareOut,
    CompareRequest,
    CustomSqlOut,
    CustomSqlRequest,
    FilterName,
    MappingPreview,
    OrdersPage,
    RunCreated,
    SqlPreset,
    StrategyKey,
    TraceOut,
)
from .strategies import BASELINE, STRATEGIES

log = logging.getLogger("rowflow")

app = FastAPI(title="RowFlow", version="0.2.0")
store = RunStore()


@app.exception_handler(RowFlowError)
async def rowflow_error(_: Request, exc: RowFlowError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail()})


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    fields = [".".join(str(p) for p in err.get("loc", ())[1:]) for err in exc.errors()]
    return JSONResponse(
        status_code=422,
        content={
            "detail": {
                "error": "invalid_request",
                "message": "Request validation failed",
                "fields": fields,
            }
        },
    )


@app.exception_handler(Exception)
async def unexpected_error(_: Request, exc: Exception) -> JSONResponse:
    log.error("unhandled %s", type(exc).__name__)
    return JSONResponse(
        status_code=500,
        content={"detail": {"error": "internal", "message": "Unexpected server error"}},
    )


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/sample")
def sample() -> Sample:
    return analyze_sample()


def _uploaded(orders: UploadFile, items: UploadFile, payments: UploadFile) -> dict[str, bytes]:
    uploaded = {}
    for role, upload in (("orders", orders), ("items", items), ("payments", payments)):
        content = upload.file.read(MAX_FILE_BYTES + 1)
        if len(content) > MAX_FILE_BYTES:
            raise TooLarge(
                f"{role} file exceeds the 25 MiB limit",
                file=role,
                limit_bytes=MAX_FILE_BYTES,
            )
        uploaded[role] = content
    return uploaded


@app.post("/api/runs/preview", response_model=MappingPreview)
def preview(
    orders: Annotated[UploadFile, File()],
    items: Annotated[UploadFile, File()],
    payments: Annotated[UploadFile, File()],
    mapping: Annotated[str | None, Form()] = None,
    partial: Annotated[bool, Form()] = False,
) -> MappingPreview:
    """Header-only mapping check before any analysis runs. With
    `partial=true`, unresolved fields come back as null with the file's
    headers so the importer can let the user choose the column."""
    uploaded = _uploaded(orders, items, payments)
    if partial:
        return MappingPreview(
            **preview_columns(uploaded["orders"], uploaded["items"], uploaded["payments"])
        )
    resolved = preview_mapping(
        uploaded["orders"], uploaded["items"], uploaded["payments"], mapping
    )
    names = {role: _header_names(content) for role, content in uploaded.items()}
    return MappingPreview(mapping=resolved, headers=names)


def _header_names(content: bytes) -> list[str]:
    text = content.decode("utf-8-sig", errors="replace")
    first = next(csv.reader(io.StringIO(text, newline="")), [])
    return [name.strip() for name in first if name.strip()]


def _check_contract(metric: str, currency: str) -> None:
    if metric != "payments_per_order":
        raise InvalidInput(
            "only one metric is supported", field="metric", expected=["payments_per_order"]
        )
    if currency not in CURRENCIES:
        raise InvalidInput(
            "unsupported currency", field="currency", expected=list(CURRENCIES)
        )


@app.post("/api/runs", status_code=201, response_model=RunCreated)
def create_run(
    orders: Annotated[UploadFile, File()],
    items: Annotated[UploadFile, File()],
    payments: Annotated[UploadFile, File()],
    metric: Annotated[str, Form()] = "payments_per_order",
    currency: Annotated[str, Form()] = DEFAULT_CURRENCY,
    mapping: Annotated[str | None, Form()] = None,
) -> RunCreated:
    _check_contract(metric, currency)
    uploaded = _uploaded(orders, items, payments)
    return _start_run(uploaded, metric, currency, mapping)


@app.post("/api/runs/demo-benchmark", status_code=201, response_model=RunCreated)
def create_benchmark_run() -> RunCreated:
    """One click: the bundled, deterministic 2,000-order USD benchmark."""
    data = benchmark.generate()
    uploaded = {
        "orders": data.orders_csv,
        "items": data.items_csv,
        "payments": data.payments_csv,
    }
    return _start_run(uploaded, "payments_per_order", benchmark.CURRENCY, None)


def _start_run(
    uploaded: dict[str, bytes], metric: str, currency: str, mapping: str | None
) -> RunCreated:
    ingested = ingest(
        uploaded["orders"], uploaded["items"], uploaded["payments"], mapping
    )
    reference = build_reference(ingested)

    db = engine.open_db()
    try:
        engine.load(db, ingested)
        blocked = (
            "orphan_children"
            if reference.orphan_items or reference.orphan_payments
            else None
        )
        run = Run(
            id=new_run_id(),
            secret=new_run_secret(),
            db=db,
            ingested=ingested,
            reference=reference,
            warnings=reports.warnings_for(reference),
            blocked=blocked,
            currency=currency,
        )
        baseline = reports.execute_strategy(run, BASELINE)
    except Exception:
        db.close()
        raise
    store.add(run)
    return RunCreated(
        run_id=run.id,
        metric=metric,
        currency=currency,
        mapping=ingested.mapping,
        counts={
            "orders": reference.order_count,
            "items": reference.item_rows,
            "payments": reference.payment_rows,
            "estimated_joined_rows": sum(
                f.joined_rows for f in reference.orders.values()
            ),
        },
        source=reports.source_summary(reference),
        warnings=run.warnings,
        blocked=run.blocked,
        baseline=baseline,
        strategies=reports.available_strategies(),
    )


@app.get("/api/runs/{run_id}/orders", response_model=OrdersPage)
def list_orders(
    run_id: str,
    strategy: StrategyKey = BASELINE,
    filter: FilterName = "all",
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=reports.PAGE_MAX)] = 50,
    search: Annotated[str | None, Query(max_length=200)] = None,
) -> OrdersPage:
    run = store.get(run_id)
    return reports.orders_page(run, strategy, filter, limit, cursor, search)


@app.get("/api/runs/{run_id}/orders/{key}", response_model=TraceOut)
def get_order(run_id: str, key: str) -> TraceOut:
    run = store.get(run_id)
    return reports.order_trace(run, key)


@app.post("/api/runs/{run_id}/compare", response_model=CompareOut)
async def compare(run_id: str, body: CompareRequest) -> CompareOut:
    run = store.get(run_id)
    if run.blocked == "orphan_children":
        raise RunBlocked(
            "Verification is blocked: child rows reference orders that are not in the orders file",
            reason=run.blocked,
            warnings=[w for w in run.warnings if w["kind"] == "orphan_children"],
        )
    unique = list(dict.fromkeys(body.strategies))
    results = await run_in_threadpool(
        lambda: [reports.execute_strategy(run, key) for key in unique]
    )
    advisory = None
    if body.advice:
        # Check the quota, check the key and reserve the call in ONE critical
        # section, before awaiting the provider, so concurrent requests can
        # never both pass the check and spend the last call.
        with run.lock:
            if run.advice_calls >= advisor.PER_RUN_LIMIT:
                advisory = advisor.Advisory(
                    status="rate_limited", note="Advice limit reached for this run"
                )
            elif advisor.load_api_key() is None:
                advisory = advisor.Advisory(status="unavailable")
            else:
                run.advice_calls += 1
        if advisory is None:
            advisory = await advisor.request_advice(run.reference, currency=run.currency)
            if advisory.status == "ok":
                if advisory.plan == "ask_user":
                    # A clarification request executes nothing.
                    advisory.needs_clarification = True
                    advisory.note = "The model asked for clarification; nothing was executed"
                elif advisory.plan in advisor.EXECUTABLE_PLANS and advisory.plan not in unique:
                    # A proposed plan is only ever a built-in template,
                    # executed and verified locally like any other strategy.
                    proposed = await run_in_threadpool(
                        reports.execute_strategy, run, advisory.plan
                    )
                    results.append({**proposed, "provenance": "model_suggested"})
                    advisory.executed = True
                elif advisory.plan in unique:
                    advisory.executed = True  # already requested explicitly
    return CompareOut(results=results, advisory=advisory)


@app.get("/api/sql-presets", response_model=list[SqlPreset])
def sql_presets() -> list[SqlPreset]:
    """Realistic broken analyst queries for the custom SQL tester."""
    return [SqlPreset(**preset) for preset in custom_sql.PRESETS]


@app.post("/api/runs/{run_id}/check-sql", response_model=CustomSqlOut)
def check_sql(run_id: str, body: CustomSqlRequest) -> CustomSqlOut:
    """Verify a user-written read-only SELECT against the independent
    reference. Deterministic and local: no model call, nothing exported."""
    run = store.get(run_id)
    if run.blocked == "orphan_children":
        raise RunBlocked(
            "Verification is blocked: child rows reference orders that are not in the orders file",
            reason=run.blocked,
        )
    return CustomSqlOut(**custom_sql.check_custom_sql(run, body.sql))


@app.get("/api/runs/{run_id}/export")
def export_run(run_id: str, strategy: str) -> Response:
    run = store.get(run_id)
    if strategy not in STRATEGIES:
        raise InvalidInput(
            "unknown strategy", field="strategy", expected=list(STRATEGIES)
        )
    filename, blob = exports.build_export(run, strategy)
    return Response(
        content=blob,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.delete("/api/runs/{run_id}", status_code=204)
def delete_run(run_id: str) -> Response:
    store.delete(run_id)
    return Response(status_code=204)
