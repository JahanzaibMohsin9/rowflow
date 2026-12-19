"""Report building: execute a strategy against a run's DuckDB connection,
verify against the reference, and shape responses. All monetary values go
through cents_json; large integers cross the wire as strings.
"""

from __future__ import annotations

import base64
import binascii
import json
import time
from itertools import islice
from typing import Any

from .engine import LineageRow, ResultRow, query
from .errors import InvalidInput
from .money import cents_json
from .reference import Reference
from .runs import Run
from .strategies import STRATEGIES, Strategy, get_strategy
from .verify import verify_result

PAGE_MAX = 100
PAIR_LIMIT = 400
FILTERS = ("all", "changed", "missing", "equal_payments")


def _query_rows(run: Run, strategy: Strategy) -> list[ResultRow]:
    """Execute a strategy's result query on the run's connection (locked)."""
    with run.lock:
        return [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in query(run.db, strategy.sql)]


def execute_strategy(run: Run, key: str) -> dict[str, Any]:
    """Run one approved strategy (cached per run) and verify it. The run's
    DuckDB connection is only touched under the run's lock."""
    cached = run.results.get(key)
    if cached is not None:
        return cached
    strategy = get_strategy(key)
    with run.lock:
        started = time.perf_counter()
        rows: list[ResultRow] = [
            (r[0], r[1], r[2], r[3], r[4], r[5]) for r in query(run.db, strategy.sql)
        ]
        lineage: list[LineageRow] | None = None
        if strategy.lineage_sql:
            lineage = [
                (r[0], r[1], r[2]) for r in query(run.db, strategy.lineage_sql)
            ]
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
    checks = [c.as_dict() for c in verify_result(strategy, rows, lineage, run.reference)]
    reported = sum(row[1] for row in rows if row[1] is not None)
    report: dict[str, Any] = {
        "strategy": key,
        "label": strategy.label,
        "provenance": "built_in",
        "sql": strategy.sql,
        "elapsed_ms": elapsed_ms,
        "totals": {
            "reported_cents": cents_json(reported),
            "difference_cents": cents_json(reported - run.reference.global_paid_cents),
            "orders_reported": len(rows),
        },
        "checks": checks,
        "passed": all(c["passed"] for c in checks),
    }
    run.results[key] = report
    run.row_cache.setdefault(key, {row[0]: row for row in rows})
    return report


def strategy_rows(run: Run, key: str) -> dict[str, ResultRow]:
    """Result rows for a strategy keyed by order id. Cached per run, so a
    trace or a paged listing never re-runs a full scan it already has."""
    cached = run.row_cache.get(key)
    if cached is not None:
        return cached
    rows = _query_rows(run, get_strategy(key))
    keyed = {row[0]: row for row in rows}
    run.row_cache[key] = keyed
    return keyed


def available_strategies() -> list[dict[str, str]]:
    return [
        {"key": s.key, "label": s.label, "why": s.why} for s in STRATEGIES.values()
    ]


def warnings_for(ref: Reference) -> list[dict[str, Any]]:
    def warn(kind: str, ids: list[str]) -> dict[str, Any]:
        return {"kind": kind, "count": len(ids), "sample": ids[:5]}

    out = [
        warn("orders_without_items", ref.orders_without_items),
        warn("orders_without_payments", ref.orders_without_payments),
        warn("equal_payment_amounts", ref.orders_with_equal_amounts),
    ]
    if ref.orphan_items or ref.orphan_payments:
        out.append(
            {
                "kind": "orphan_children",
                "count": len(ref.orphan_items) + len(ref.orphan_payments),
                "item_count": len(ref.orphan_items),
                "payment_count": len(ref.orphan_payments),
                "sample": [
                    f"items row {row}: order {order_id!r} not in orders"
                    for row, order_id, _ in ref.orphan_items[:3]
                ]
                + [
                    f"payments row {row}: order {order_id!r} not in orders"
                    for row, order_id, _, _ in ref.orphan_payments[:3]
                ],
            }
        )
    return out


def source_summary(ref: Reference) -> dict[str, Any]:
    return {
        "payment_records": ref.payment_rows,
        "payment_cents": cents_json(ref.global_paid_cents),
        "orders_without_items": len(ref.orders_without_items),
        "orders_without_payments": len(ref.orders_without_payments),
        "orders_with_equal_payment_amounts": len(ref.orders_with_equal_amounts),
    }


def _encode_cursor(order_id: str, abs_diff: int) -> str:
    payload = json.dumps([abs_diff, order_id], separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[int, str]:
    try:
        abs_diff, order_id = json.loads(
            base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        )
        if not isinstance(abs_diff, int) or not isinstance(order_id, str):
            raise TypeError
        return abs_diff, order_id
    except (TypeError, ValueError, binascii.Error, UnicodeDecodeError):
        raise InvalidInput("cursor is not valid for this listing") from None


def orders_page(
    run: Run,
    strategy_key: str,
    filter_name: str,
    limit: int,
    cursor: str | None,
    search: str | None = None,
) -> dict[str, Any]:
    if strategy_key not in STRATEGIES:
        raise InvalidInput(
            "unknown strategy", field="strategy", expected=list(STRATEGIES)
        )
    if filter_name not in FILTERS:
        raise InvalidInput("unknown filter", field="filter", expected=list(FILTERS))
    needle = (search or "").strip().lower()
    rows = strategy_rows(run, strategy_key)
    entries: list[dict[str, Any]] = []
    changed = 0
    for facts in run.reference.orders.values():
        row = rows.get(facts.order_id)
        reported = row[1] if row else None
        expected = facts.paid_cents
        diff = reported - expected if reported is not None and expected is not None else None
        is_changed = not (
            (reported is None and expected is None) or reported == expected
        )
        if is_changed:
            changed += 1  # counted across ALL orders, before any filtering
        if filter_name == "changed" and not is_changed:
            continue
        # Missing records: no item rows OR no payment records, matching the
        # review warnings.
        if filter_name == "missing" and facts.item_count > 0 and expected is not None:
            continue
        if filter_name == "equal_payments" and not facts.equal_amounts:
            continue
        if needle and needle not in facts.order_id.lower():
            continue
        entry = {
            "key": run.order_key(facts.order_id),
            "order_id": facts.order_id,
            "items": facts.item_count,
            "payments": facts.payment_count,
            "distinct_amounts": row[4] if row else 0,
            "source_cents": cents_json(expected),
            "reported_cents": cents_json(reported),
            "difference_cents": cents_json(diff),
            "equal_amounts": facts.equal_amounts,
            "missing_payments": expected is None,
            "changed": is_changed,
            "_sort": (-(abs(diff) if diff is not None else 0), facts.order_id),
        }
        entries.append(entry)

    entries.sort(key=lambda e: e["_sort"])
    start = 0
    if cursor:
        last_abs, last_id = _decode_cursor(cursor)
        for i, entry in enumerate(entries):
            sort = entry["_sort"]
            if -sort[0] < last_abs or (-sort[0] == last_abs and sort[1] > last_id):
                start = i
                break
        else:
            start = len(entries)
    page = entries[start : start + limit]
    next_cursor = None
    if start + limit < len(entries):
        last = page[-1]
        next_cursor = _encode_cursor(last["order_id"], -last["_sort"][0])
    for entry in page:
        entry.pop("_sort")
    return {
        "strategy": strategy_key,
        "filter": filter_name,
        "search": needle or None,
        "total": len(entries),
        "mismatch_count": changed,
        "orders": page,
        "next_cursor": next_cursor,
    }


def _plan_entry(
    run: Run, strategy: Strategy, facts_row: ResultRow | None, facts, ref: Reference
) -> dict[str, Any]:
    reported = facts_row[1] if facts_row else None
    entry: dict[str, Any] = {
        "strategy": strategy.key,
        "label": strategy.label,
        "reported_cents": cents_json(reported),
        "why": strategy.why,
    }
    if strategy.key == "distinct_amounts":
        # SQL cannot attribute which of the equal payments survives; the
        # display marks later equal amounts as dropped, by row order.
        seen_amounts: set[int] = set()
        copies = []
        for rec in facts.payments:
            first = rec.cents not in seen_amounts
            seen_amounts.add(rec.cents)
            copies.append(
                {"payment_id": rec.payment_id, "cents": cents_json(rec.cents),
                 "copies": 1 if first else 0}
            )
        entry["payment_copies"] = copies
    else:
        fanout = max(facts.item_count, 1) if strategy.key == "naive_join" else 1
        entry["payment_copies"] = [
            {
                "payment_id": rec.payment_id,
                "cents": cents_json(rec.cents),
                "copies": fanout,
            }
            for rec in facts.payments
        ]
    return entry


def order_trace(run: Run, key: str) -> dict[str, Any]:
    order_id = run.order_id_for(key)
    if order_id is None:
        raise InvalidInput("unknown order key for this run", field="key")
    facts = run.reference.orders[order_id]
    rows = {skey: strategy_rows(run, skey).get(order_id) for skey in STRATEGIES}
    pair_count = facts.joined_rows
    items = facts.item_ids or [None]
    pays = facts.payments or [None]
    # Build at most PAIR_LIMIT pairs; truncation comes from the precomputed
    # fan-out count, never from materializing the whole product.
    pairs = list(
        islice(
            (
                {
                    "item_id": item_id,
                    "payment_id": rec.payment_id if rec is not None else None,
                }
                for item_id in items
                for rec in pays
            ),
            PAIR_LIMIT,
        )
    )
    truncated = pair_count > PAIR_LIMIT
    return {
        "key": key,
        "order_id": order_id,
        "source": {
            "orders_csv_row": facts.order_row,
            "item_csv_rows": facts.item_rows,
            "payment_csv_rows": [rec.row for rec in facts.payments],
            "item_ids": facts.item_ids,
            "payments": [
                {"payment_id": rec.payment_id, "cents": cents_json(rec.cents)}
                for rec in facts.payments
            ],
            "paid_cents": cents_json(facts.paid_cents),
        },
        "join": {
            "pair_count": pair_count,
            "pairs": pairs,
            "truncated": truncated,
        },
        "plans": [
            _plan_entry(run, s, rows[s.key], facts, run.reference)
            for s in STRATEGIES.values()
        ],
    }
