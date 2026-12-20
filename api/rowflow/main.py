"""RowFlow API. Local by default; ROWFLOW_PUBLIC_DEMO=1 applies public-demo
limits (see settings.py). One worker, no accounts, no auth claims.

Synchronous handlers run blocking DuckDB work off the event loop. The
original /api/sample endpoint is preserved as the smoke test.
"""

from __future__ import annotations

import csv
import io
import logging
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, Form, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from . import (
    advisor,
    benchmark,
    custom_sql,
    exports,
    general_benchmarks,
    general_runs,
    general_sql,
    pipeline,
    ratelimit,
    repair_race,
    repair_sql,
    reports,
    settings,
)
from .errors import InvalidInput, RateLimited, RowFlowError, RunBlocked, TooLarge
from .ingestion import MAX_FILE_BYTES, preview_columns, preview_mapping
from .money import CURRENCIES, DEFAULT_CURRENCY
from .runs import RunStore
from .sample import Sample, analyze_sample
from .schemas import (
    CompareOut,
    CompareRequest,
    CustomSqlOut,
    CustomSqlRequest,
    FilterName,
    MappingPreview,
    OrdersPage,
    RepairSqlRequest,
    RunCreated,
    SqlPreset,
    StrategyKey,
    TraceOut,
)
from .strategies import BASELINE, STRATEGIES

log = logging.getLogger("rowflow")

settings.configure(settings.env_flag("ROWFLOW_PUBLIC_DEMO"))

app = FastAPI(title="RowFlow", version="0.2.0")
store = RunStore(
    ttl_seconds=settings.LIMITS["idle_seconds"], max_runs=settings.LIMITS["max_runs"]
)
# Second vertical (any-table conservation): its own store, engine untouched.
general_store = general_runs.GeneralRunStore()
UPLOAD_PATHS = ("/api/runs", "/api/runs/preview")
# Public-demo guardrails (never applied in local mode): per-IP sliding windows.
repair_limiter = ratelimit.RateLimiter(limit=3, window_seconds=10 * 60)
race_limiter = ratelimit.RateLimiter(limit=3, window_seconds=10 * 60)
advice_limiter = ratelimit.RateLimiter(limit=10, window_seconds=10 * 60)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@app.middleware("http")
async def refuse_oversized_uploads(request: Request, call_next):
    """Refuse an oversized upload from its Content-Length, before the
    multipart body is read and spooled."""
    if request.method == "POST" and request.url.path in UPLOAD_PATHS:
        limit = 3 * _file_limit() + 256 * 1024  # three files plus form overhead
        length = request.headers.get("content-length")
        if length is not None and length.isdigit() and int(length) > limit:
            return JSONResponse(
                status_code=413,
                content={
                    "detail": {
                        "error": "too_large",
                        "message": f"upload exceeds the {_mib(_file_limit())} MiB per file limit",
                        "limit_bytes": _file_limit(),
                    }
                },
            )
    return await call_next(request)


def _file_limit() -> int:
    # MAX_FILE_BYTES stays patchable in tests; the mode limit applies on top.
    return min(MAX_FILE_BYTES, settings.LIMITS["max_file_bytes"])


def _mib(size: int) -> str:
    return f"{size / (1024 * 1024):g}"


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


@app.get("/api/config")
def config() -> dict:
    """Mode and limits for the UI. Contains no secrets."""
    return settings.public_config()


@app.get("/api/sample")
def sample() -> Sample:
    return analyze_sample()


def _uploaded(orders: UploadFile, items: UploadFile, payments: UploadFile) -> dict[str, bytes]:
    uploaded = {}
    for role, upload in (("orders", orders), ("items", items), ("payments", payments)):
        limit = _file_limit()
        content = upload.file.read(limit + 1)
        if len(content) > limit:
            raise TooLarge(
                f"{role} file exceeds the {_mib(limit)} MiB limit",
                file=role,
                limit_bytes=limit,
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
    response = _start_run(uploaded, "payments_per_order", benchmark.CURRENCY, None)
    response.benchmark = True
    return response


def _start_run(
    uploaded: dict[str, bytes], metric: str, currency: str, mapping: str | None
) -> RunCreated:
    run = pipeline.build_run(uploaded, currency, mapping)
    ingested = run.ingested
    reference = run.reference
    baseline = reports.execute_strategy(run, BASELINE)  # cached by build_run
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
async def compare(run_id: str, body: CompareRequest, request: Request) -> CompareOut:
    run = store.get(run_id)
    if body.advice and settings.PUBLIC_DEMO and not advice_limiter.allow(_client_ip(request)):
        raise RateLimited(
            "Too many advice requests from this address; try again later",
            retry_after_seconds=advice_limiter.window,
        )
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
            if settings.PUBLIC_DEMO:
                # Visitors to a public demo can never trigger paid calls.
                advisory = advisor.Advisory(
                    status="unavailable", note="The model advisor is off in the public demo"
                )
            elif run.advice_calls >= advisor.PER_RUN_LIMIT:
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


@app.post("/api/runs/{run_id}/repair-sql", response_model=repair_sql.RepairOut)
async def repair_sql_route(
    run_id: str, body: RepairSqlRequest, request: Request
) -> repair_sql.RepairOut:
    """Counterexample-guided SQL repair. Opt-in (consent flag), quota reserved
    atomically before any await, and the model's candidates are judged only by
    the sandboxed independent oracle in custom_sql.check_custom_sql()."""
    run = store.get(run_id)
    if run.blocked == "orphan_children":
        raise RunBlocked(
            "Verification is blocked: child rows reference orders that are not in the orders file",
            reason=run.blocked,
        )
    if not body.consent:
        raise InvalidInput(
            "consent is required to send the full SQL and failure examples to Fireworks",
            field="consent",
        )
    custom_sql.validate_sql(body.sql)  # refuse unsafe SQL before any quota or call
    if settings.PUBLIC_DEMO and not repair_limiter.allow(_client_ip(request)):
        raise RateLimited(
            "Too many repair requests from this address; try again later",
            retry_after_seconds=repair_limiter.window,
        )
    with run.lock:
        if run.repair_calls >= repair_sql.PER_RUN_LIMIT:
            return repair_sql.RepairOut(
                status="rate_limited",
                note=f"Repair limit reached for this run ({repair_sql.PER_RUN_LIMIT} requests)",
            )
        if advisor.load_api_key() is None:
            return repair_sql.RepairOut(
                status="unavailable",
                note="No Fireworks API key configured; the deterministic tester still works",
            )
        run.repair_calls += 1
    return await repair_sql.repair(run, body.sql)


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


# ---------------------------------------------------------------- general
# Any-table conservation vertical. Strictly additive: separate store, separate
# modules; the orders/items/payments routes above are unchanged.


@app.get("/api/general/presets")
def general_presets() -> list[dict]:
    """Three original multi-domain datasets with their contracts and broken
    analyst SQL presets (metadata only; no run is created)."""
    return general_benchmarks.metadata()


def _general_upload(uploads: list[UploadFile]) -> dict[str, bytes]:
    if not (general_oracle_min <= len(uploads) <= general_oracle_max):
        raise InvalidInput(
            f"provide {general_oracle_min} to {general_oracle_max} CSV files",
            field="files",
            count=len(uploads),
        )
    limit = min(MAX_FILE_BYTES, settings.LIMITS["max_file_bytes"])
    files: dict[str, bytes] = {}
    for upload in uploads:
        content = upload.file.read(limit + 1)
        if len(content) > limit:
            raise TooLarge(
                f"{upload.filename or 'file'} exceeds the {limit / (1024 * 1024):g} MiB limit",
                limit_bytes=limit,
            )
        files[upload.filename or "table.csv"] = content
    return files


general_oracle_min = 2
general_oracle_max = 4


@app.post("/api/general/runs", status_code=201)
def create_general_run(
    files: Annotated[list[UploadFile], File()],
    contract: Annotated[str, Form()],
) -> dict:
    """2 to 4 arbitrary CSV files plus a JSON conservation contract."""
    run = general_runs.build_general_run(_general_upload(files), contract)
    general_store.add(run)
    return general_runs.run_summary(run)


@app.post("/api/general/runs/preset/{key}", status_code=201)
def create_general_preset_run(key: str) -> dict:
    if key not in general_benchmarks.BENCHMARK_KEYS:
        raise InvalidInput(
            "unknown preset", field="key", expected=list(general_benchmarks.BENCHMARK_KEYS)
        )
    bench = general_benchmarks.generate(key)
    run = general_runs.build_general_run(bench.files, bench.contract)
    general_store.add(run)
    summary = general_runs.run_summary(run)
    summary["preset"] = key
    summary["presets"] = [dict(p) for p in bench.presets]
    return summary


@app.post("/api/general/runs/{run_id}/check-sql")
def check_general_run_sql(run_id: str, body: CustomSqlRequest) -> dict:
    """Verify a user-written read-only SELECT key-by-key against the
    independent pre-join oracle. Deterministic, local, no model call."""
    run = general_store.get(run_id)
    result = general_sql.check_general_sql(run, body.sql)
    if result["passed"]:
        run.last_verified_sql = body.sql.strip()
    return result


@app.post("/api/general/runs/{run_id}/race-repair", response_model=repair_race.RaceOut)
async def general_race_repair(
    run_id: str, body: RepairSqlRequest, request: Request
) -> repair_race.RaceOut:
    """4-lane parallel repair race. Opt-in (consent), atomic per-run quota,
    public-demo per-IP limit. Every lane's SQL is judged by the oracle."""
    run = general_store.get(run_id)
    if not body.consent:
        raise InvalidInput(
            "consent is required to send the SQL, schema and anonymized failure shapes to Fireworks",
            field="consent",
        )
    custom_sql.validate_sql(body.sql)
    if settings.PUBLIC_DEMO and not race_limiter.allow(_client_ip(request)):
        raise RateLimited(
            "Too many repair-race requests from this address; try again later",
            retry_after_seconds=race_limiter.window,
        )
    with run.lock:
        if run.race_calls >= repair_race.PER_RUN_LIMIT:
            return repair_race.RaceOut(
                status="rate_limited",
                note=f"Race limit reached for this run ({repair_race.PER_RUN_LIMIT} requests)",
            )
        if advisor.load_api_key() is None:
            return repair_race.RaceOut(
                status="unavailable",
                note="No Fireworks API key configured; the deterministic oracle still works",
            )
        run.race_calls += 1
    result = await repair_race.race(run, body.sql)
    if result.status == "verified" and result.final_sql:
        run.last_verified_sql = result.final_sql
    return result


@app.post("/api/general/runs/{run_id}/export")
def export_general_sql(run_id: str, body: CustomSqlRequest) -> Response:
    """Send exact SQL in the body to keep literals out of URLs and access logs."""
    return export_general_run(run_id, body.sql)


@app.get("/api/general/runs/{run_id}/export")
def export_general_run(run_id: str, sql: str | None = None) -> Response:
    """Verified repaired.sql + independent assert_conservation.sql +
    reconciliation_report.json for a query that passes every check."""
    run = general_store.get(run_id)
    candidate = sql if sql is not None else run.last_verified_sql
    if candidate is None:
        raise RunBlocked(
            "No verified query yet: run a check or the repair race first",
            reason="not_verified",
        )
    filename, blob = general_sql.build_general_export(run, candidate)
    return Response(
        content=blob,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.delete("/api/general/runs/{run_id}", status_code=204)
def delete_general_run(run_id: str) -> Response:
    general_store.delete(run_id)
    return Response(status_code=204)


def mount_frontend(application: FastAPI, directory: Path) -> None:
    """Serve the built single-page app from the same process. Registered
    after every API route, so /api/* always wins; unknown /api paths stay
    JSON 404s; any other path falls back to index.html for client routing."""
    root = directory.resolve()

    @application.get("/{full_path:path}", include_in_schema=False)
    def frontend(full_path: str) -> Response:
        if full_path == "api" or full_path.startswith("api/"):
            return JSONResponse(
                status_code=404,
                content={"detail": {"error": "not_found", "message": "Unknown API path"}},
            )
        candidate = (root / full_path).resolve()
        if full_path and candidate.is_file() and candidate.is_relative_to(root):
            cache = (
                "public, max-age=31536000, immutable"
                if candidate.parent.name == "assets"
                else "no-cache"
            )
            return FileResponse(candidate, headers={"Cache-Control": cache})
        return FileResponse(root / "index.html", headers={"Cache-Control": "no-cache"})


_static = settings.static_dir()
if _static is not None:
    mount_frontend(app, _static)
