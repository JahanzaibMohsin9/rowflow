"""4-lane parallel Fireworks Ultra-Fast SQL repair race for general runs.

Four specialist lanes are called concurrently with asyncio.gather (14 s
timeout each). Every candidate SQL — from any lane — is executed and judged
independently by general_sql.check_general_sql() (DuckDB sandbox + the
pre-join Python oracle). A lane's own claim is never trusted. The first
verified lane (lowest lane number) wins. If all four fail Round 1, Round 2
feeds the best Round-1 candidate's failing checks and anonymized
counterexample shapes back to all four lanes.

Privacy: build_lane_payload() is the only payload builder. It sends the
table/column schema, the contract, the user's SQL, failing check names and
counts, and up to three anonymized failure shapes (child-row counts, rounded
amounts, null flags, ratio, pattern). Never grain key values, raw rows,
filenames or source data.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
from pydantic import BaseModel

from . import advisor, general_sql, repair_sql
from .errors import InvalidInput
from .general_runs import GeneralRun

LANE_TIMEOUT_S = 25.0  # per lane, configurable via eval_race --timeout
MAX_ROUNDS = 2
PER_RUN_LIMIT = 2  # race requests per run (each up to 8 lane calls)
MAX_TOKENS = 800
MAX_RESPONSE_BYTES = 48 * 1024

LANES: tuple[dict[str, str], ...] = (
    {
        "lane": 1,
        "strategy": "CTE Pre-Aggregation Specialist",
        "model": "deepseek-v4p1-flash-1214-ultrafast",
        "focus": (
            "Your speciality: pre-aggregate EVERY fact and detail table to one row per "
            "grain key in its own CTE (with any filter predicate inside that CTE) BEFORE "
            "joining them to the grain table with LEFT JOINs. Never join two child tables "
            "to each other."
        ),
    },
    {
        "lane": 2,
        "strategy": "Filter & NULL-Preservation Specialist",
        "model": "glm-5p3",
        "focus": (
            "Your speciality: filters and NULL semantics. A predicate on a LEFT JOINed "
            "child table belongs inside that child's CTE or ON clause, never in an outer "
            "WHERE (which silently turns the LEFT JOIN into an INNER JOIN). A grain key "
            "with zero matching fact rows must report NULL, never 0: do not wrap totals in "
            "COALESCE(..., 0). Preserve every passthrough column exactly."
        ),
    },
    {
        "lane": 3,
        "strategy": "Minimal-Diff Surgical Rewrite",
        "model": "deepseek-v4p1-flash-1214-ultrafast",
        "focus": (
            "Your speciality: minimal-diff repair. Keep the analyst's original structure, "
            "CTE and column aliases wherever possible and change only the broken join, "
            "aggregation or filter placement. Do not add SUM(DISTINCT) to hide fan-out."
        ),
    },
    {
        "lane": 4,
        "strategy": "Derived-Table / Correlated Subquery Specialist",
        "model": "auto",
        "focus": (
            "Your speciality: an independent alternative formulation using derived tables "
            "or correlated scalar subqueries per grain key, one subquery per metric, so no "
            "child table can multiply another."
        ),
    },
)

BASE_PROMPT = (
    "You repair one read-only DuckDB SELECT query for a per-grain conservation report. "
    "You receive the table schema, the conservation contract, the broken SQL, the "
    "failing checks and up to three anonymized counterexample shapes (never real IDs or "
    "rows). Rules: exactly one SELECT or WITH ... SELECT statement; no DDL/DML; no file "
    "or system functions. The query must return one row per row of the grain table with "
    "columns: the grain key, every metric output_col, and every passthrough column. A "
    "metric is the exact sum of the declared amount column (as DECIMAL(18, 2) * scale, "
    "CAST to BIGINT) over the metric table's rows matching the grain key and, when "
    "declared, filter_col = filter_value. If a grain key has no matching fact rows its "
    "metric MUST be NULL, never 0. Payments/rows must each be counted exactly once: "
    "items, details or other child tables must never multiply a metric. Answer with one "
    'JSON object and nothing else: {"sql": "the full corrected query", '
    '"explanation": "one short sentence"}.'
)


class LaneReceipt(BaseModel):
    round: int
    lane: int
    strategy: str
    model: str | None = None
    requested_model: str
    served_model: str | None = None
    elapsed_ms: int = 0
    verify_ms: int = 0
    passed: bool = False
    mismatch_count: int | None = None
    failed_checks: list[str] = []
    sql: str | None = None
    error: str | None = None


class RaceOut(BaseModel):
    status: str  # verified | failed | unavailable | rate_limited | timeout | error | invalid
    note: str = ""
    final_sql: str | None = None
    winning_lane: int | None = None
    winning_round: int | None = None
    rounds: list[LaneReceipt] = []
    wall_ms: int = 0
    sum_lane_ms: int = 0
    first_pass_ms: int | None = None  # latency of the fastest oracle-passing lane
    round1_passed_lanes: int = 0
    model: str | None = None


def schema_payload(run: GeneralRun) -> list[dict[str, Any]]:
    return [
        {"table": name, "columns": list(table.columns)}
        for name, table in run.tables.items()
    ]


def _round_amount(value: int | None, scale: int) -> int | None:
    """Round to the nearest whole currency unit (scale units) so no exact
    source amount leaves the process."""
    if value is None:
        return None
    return round(value / scale) * scale


def _pattern(expected: int | None, got: int | None) -> str:
    if expected is None and got is not None:
        return "expected NULL (no matching fact rows) but the query returned a number"
    if expected is not None and got is None:
        return "expected a total but the query returned NULL or the key is missing"
    if expected is None and got is None:
        return "missing key or NULL"
    assert expected is not None and got is not None
    if expected != 0:
        ratio = got / expected
        if ratio >= 1.95 and abs(ratio - round(ratio)) <= 0.02:
            return f"overstated about {round(ratio)}x (a fact row counted once per child row)"
        if 0 < ratio < 0.98:
            return f"understated to about {ratio:.2f} of expected (rows collapsed or dropped)"
    return "total differs from the expected sum"


def failure_shapes(run: GeneralRun, result: dict[str, Any], limit: int = 3) -> list[dict]:
    """Up to `limit` anonymized structural counterexamples. Fixed keys only:
    child-row counts, rounded amounts, null flags, ratio and pattern. No
    grain key values, raw cells, filenames or source columns."""
    oracle = run.oracle
    scales = {m.output_col: m.scale for m in run.contract.metrics}
    shapes: list[dict] = []
    for m in result.get("mismatches", [])[:limit]:
        key = m["grain_key"]
        metrics_shape: dict[str, dict[str, Any]] = {}
        for out, detail in m["metrics"].items():
            expected = detail["expected"]
            got = detail["got"]
            expected = int(expected) if expected is not None else None
            got = int(got) if got is not None else None
            scale = scales.get(out, 100)
            ratio = None
            if expected not in (None, 0) and got is not None:
                ratio = round(got / expected, 2)
            metrics_shape[out] = {
                "expected_units_rounded": _round_amount(expected, scale),
                "got_units_rounded": _round_amount(got, scale),
                "expected_is_null": expected is None,
                "got_is_null": got is None,
                "got_to_expected_ratio": ratio,
                "pattern": _pattern(expected, got),
            }
        shapes.append(
            {
                "result_rows": m.get("result_rows"),
                "child_row_counts": {
                    table: counts.get(key, 0) for table, counts in oracle.child_rows.items()
                },
                "metrics": metrics_shape,
                "reason": m.get("reason"),
            }
        )
    return shapes


def _failing(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"check": c["name"], "mismatches": c["mismatch_count"]}
        for c in checks
        if not c["passed"]
    ]


def build_lane_payload(
    run: GeneralRun,
    lane: dict[str, str],
    sql: str,
    round_no: int,
    failing: list[dict[str, Any]],
    shapes: list[dict],
    previous: list[dict[str, Any]],
) -> dict[str, Any]:
    """The ONLY payload shape sent to a lane. Schema + contract + user SQL +
    failing check names/counts + anonymized shapes + previous attempts."""
    user = {
        "round": round_no,
        "lane_focus": lane["focus"],
        "tables": schema_payload(run),
        "contract": run.contract.as_dict(),
        "broken_sql": sql,
        "failing_checks": failing,
        "counterexample_shapes": shapes,
        "previous_attempts": previous,
    }
    return {
        "model": lane["model"],
        "max_tokens": MAX_TOKENS,
        "temperature": 0,
        "messages": [
            {
                "role": "system",
                "content": BASE_PROMPT + " Your role: " + lane["strategy"] + ". " + lane["focus"],
            },
            {"role": "user", "content": json.dumps(user)},
        ],
    }


async def _call_lane(
    client: httpx.AsyncClient, key: str, lane: dict[str, str], payload: dict[str, Any]
) -> tuple[str | None, str | None, str | None]:
    """One bounded provider call. Returns (sql, served_model, error_status)."""
    try:
        response = await client.post(
            advisor.API_URL, headers={"Authorization": f"Bearer {key}"}, json=payload
        )
    except httpx.TimeoutException:
        return None, None, "timeout"
    except httpx.HTTPError:
        return None, None, "error"
    if response.status_code == 429:
        return None, None, "rate_limited"
    if response.status_code in (401, 403):
        return None, None, "unavailable"
    if response.status_code != 200:
        return None, None, "error"
    try:
        body = json.loads(response.text[:MAX_RESPONSE_BYTES])
        served = body.get("model")
        text = body["choices"][0]["message"]["content"]
        if not isinstance(text, str):
            return None, None, "invalid"
    except (json.JSONDecodeError, KeyError, IndexError, TypeError):
        return None, None, "invalid"
    candidate = repair_sql.extract_sql(text)
    if candidate is None:
        return None, str(served) if served else None, "invalid"
    return candidate, str(served) if served else None, None


async def _verify(run: GeneralRun, candidate: str) -> tuple[dict[str, Any] | None, str | None, int]:
    from starlette.concurrency import run_in_threadpool

    started = time.perf_counter()
    try:
        checked = await run_in_threadpool(general_sql.check_general_sql, run, candidate)
    except InvalidInput as exc:
        return None, exc.message, round((time.perf_counter() - started) * 1000)
    return checked, None, round((time.perf_counter() - started) * 1000)


async def _run_round(
    run: GeneralRun,
    client: httpx.AsyncClient,
    key: str,
    sql: str,
    round_no: int,
    lanes: tuple[dict[str, str], ...],
    feedback: dict[str, Any] | None,
) -> tuple[list[LaneReceipt], int]:
    """Fire every lane concurrently, then verify each candidate through the
    independent oracle. Returns (receipts, round wall ms)."""
    base_failing = feedback["failing_checks"] if feedback else None
    base_shapes = feedback["shapes"] if feedback else None
    previous = feedback["previous"] if feedback else []
    payloads = [
        build_lane_payload(
            run, lane, sql, round_no, base_failing or [], base_shapes or [], previous
        )
        for lane in lanes
    ]

    async def timed(lane: dict[str, str], payload: dict[str, Any]):
        t0 = time.perf_counter()
        candidate, served, error = await _call_lane(client, key, lane, payload)
        return candidate, served, error, round((time.perf_counter() - t0) * 1000)

    round_started = time.perf_counter()
    results = await asyncio.gather(*(timed(lane, payload) for lane, payload in zip(lanes, payloads, strict=True)))
    receipts: list[LaneReceipt] = []
    for lane, (candidate, served, error, elapsed) in zip(lanes, results, strict=True):
        receipt = LaneReceipt(
            round=round_no,
            lane=int(lane["lane"]),
            strategy=lane["strategy"],
            requested_model=lane["model"],
            served_model=served,
            model=served or lane["model"],
            elapsed_ms=elapsed,
        )
        if error is not None or candidate is None:
            receipt.error = error or "invalid"
            receipts.append(receipt)
            continue
        receipt.sql = candidate
        checked, refusal, verify_ms = await _verify(run, candidate)
        receipt.verify_ms = verify_ms
        if refusal is not None or checked is None:
            receipt.error = f"refused: {refusal}"
            receipts.append(receipt)
            continue
        receipt.passed = bool(checked["passed"])
        receipt.mismatch_count = int(checked["mismatch_total"])
        receipt.failed_checks = [c["name"] for c in checked["checks"] if not c["passed"]]
        receipts.append(receipt)
    wall_ms = round((time.perf_counter() - round_started) * 1000)
    return receipts, wall_ms


def pick_winner(receipts: list[LaneReceipt]) -> LaneReceipt | None:
    """The fastest oracle-passing lane wins (lowest elapsed_ms; ties go to
    the lower lane number). Passing is decided only by the oracle."""
    passing = [r for r in receipts if r.passed]
    if not passing:
        return None
    return min(passing, key=lambda r: (r.elapsed_ms, r.lane))


def shared_client(timeout: float | None = None) -> httpx.AsyncClient:
    """ONE pooled client shared by all four concurrent lanes (and reused
    across queries by the benchmark), so the race does not open four fresh
    TLS connections per query."""
    return httpx.AsyncClient(
        timeout=LANE_TIMEOUT_S if timeout is None else timeout,
        follow_redirects=False,
        limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
    )


def _best_failed(run: GeneralRun, sql: str, receipts: list[LaneReceipt]) -> dict[str, Any]:
    candidates = [r for r in receipts if r.sql and not r.passed and r.error is None]
    if not candidates:
        return {"previous": [], "failing_checks": [], "shapes": []}
    best = min(candidates, key=lambda r: (r.mismatch_count if r.mismatch_count is not None else 10**9, r.lane))
    checked = general_sql.check_general_sql(run, best.sql or "")
    return {
        "previous": [
            {
                "round": best.round,
                "lane": best.lane,
                "sql": best.sql,
                "failed_checks": _failing(checked["checks"]),
                "counterexample_shapes": failure_shapes(run, checked),
            }
        ],
        "failing_checks": _failing(checked["checks"]),
        "shapes": failure_shapes(run, checked),
    }


async def race(
    run: GeneralRun,
    sql: str,
    client: httpx.AsyncClient | None = None,
    max_rounds: int = MAX_ROUNDS,
    lanes: tuple[dict[str, str], ...] = LANES,
    timeout: float | None = None,
) -> RaceOut:
    """Run the parallel race. The caller already checked consent, validated
    the SQL and reserved one quota unit."""
    started = time.perf_counter()
    key = advisor.load_api_key()
    if not key:
        return RaceOut(status="unavailable", note="No FIREWORKS_API_KEY configured")

    first = general_sql.check_general_sql(run, sql)
    if first["passed"]:
        return RaceOut(
            status="verified",
            note="The query already reconciles; no model call was needed.",
            final_sql=sql,
            wall_ms=round((time.perf_counter() - started) * 1000),
        )

    feedback: dict[str, Any] = {
        "failing_checks": _failing(first["checks"]),
        "shapes": failure_shapes(run, first),
        "previous": [],
    }
    rounds: list[LaneReceipt] = []
    wall_total = 0
    own_client = client is None
    if own_client:
        client = shared_client(timeout)
    try:
        for round_no in range(1, max_rounds + 1):
            receipts, wall_ms = await _run_round(run, client, key, sql, round_no, lanes, feedback)
            rounds.extend(receipts)
            wall_total += wall_ms
            winner = pick_winner(receipts)
            if winner is not None:
                return RaceOut(
                    status="verified",
                    note=f"Lane {winner.lane} ({winner.strategy}) verified by the oracle in round {round_no}",
                    final_sql=winner.sql,
                    winning_lane=winner.lane,
                    winning_round=round_no,
                    rounds=rounds,
                    wall_ms=round((time.perf_counter() - started) * 1000),
                    sum_lane_ms=sum(r.elapsed_ms for r in rounds),
                    first_pass_ms=winner.elapsed_ms,
                    round1_passed_lanes=sum(1 for r in rounds if r.round == 1 and r.passed),
                    model=winner.served_model or winner.model,
                )
            if all(r.sql is None for r in receipts):
                # No lane produced usable SQL at all: report the shared failure honestly.
                errors = [r.error for r in receipts if r.error]
                status = errors[0] if errors and len(set(errors)) == 1 else "error"
                if status.startswith("refused"):
                    status = "invalid"
                return RaceOut(
                    status=status,
                    note="No lane returned a usable candidate",
                    rounds=rounds,
                    wall_ms=round((time.perf_counter() - started) * 1000),
                    sum_lane_ms=sum(r.elapsed_ms for r in rounds),
                )
            feedback = _best_failed(run, sql, receipts)
    finally:
        if own_client:
            await client.aclose()

    return RaceOut(
        status="failed",
        note=f"No lane produced an oracle-verified repair in {max_rounds} round(s)",
        rounds=rounds,
        wall_ms=round((time.perf_counter() - started) * 1000),
        sum_lane_ms=sum(r.elapsed_ms for r in rounds),
    )
