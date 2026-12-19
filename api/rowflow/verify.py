"""Verification of a strategy's result against the independent reference.

Every check is pass/fail with a mismatch count and sample order IDs.
NULL (missing payment) and None compare by identity, never as zero.
An offsetting error that preserves the global total still fails here,
because amount_per_order is checked order by order.
"""

from __future__ import annotations

from dataclasses import dataclass

from .engine import LineageRow, ResultRow
from .reference import OrderFacts, Reference
from .strategies import Strategy

SAMPLE = 5


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    label: str
    passed: bool
    mismatch_count: int
    sample_ids: tuple[str, ...]

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "label": self.label,
            "passed": self.passed,
            "mismatch_count": self.mismatch_count,
            "sample_ids": list(self.sample_ids),
        }


def _check(name: str, label: str, mismatches: list[str]) -> Check:
    return Check(
        name=name,
        label=label,
        passed=not mismatches,
        mismatch_count=len(mismatches),
        sample_ids=tuple(mismatches[:SAMPLE]),
    )


def _same(left: int | None, right: int | None) -> bool:
    return left == right  # None (missing) equals only None, never zero


def _expected_joined_rows(strategy_key: str, f: OrderFacts) -> int:
    return 1 if strategy_key == "group_children" else f.joined_rows


def _lineage_mismatches(
    lineage: list[LineageRow], ref: Reference
) -> list[str]:
    """Every payment of a known order must appear exactly once in the
    strategy's own pre-aggregation stream."""
    got: dict[tuple[str, str], int] = {}
    for order_id, payment_id, copies in lineage:
        got[(order_id, payment_id)] = copies
    mismatches: list[str] = []
    for facts in ref.orders.values():
        for rec in facts.payments:
            copies = got.get((facts.order_id, rec.payment_id))
            if copies != 1:
                mismatches.append(f"{facts.order_id}/{rec.payment_id}")
    return mismatches


def verify_result(
    strategy: Strategy,
    rows: list[ResultRow],
    lineage: list[LineageRow] | None,
    ref: Reference,
) -> list[Check]:
    key = strategy.key
    by_id: dict[str, ResultRow] = {}
    duplicate_ids: list[str] = []
    for row in rows:
        if row[0] in by_id:
            duplicate_ids.append(row[0])
        by_id[row[0]] = row

    checks: list[Check] = []

    extra = sorted(set(by_id) - set(ref.orders))
    missing = sorted(set(ref.orders) - set(by_id))
    checks.append(
        _check(
            "order_set",
            "Result contains exactly the source orders",
            extra + missing + duplicate_ids,
        )
    )

    row_count_bad = (
        ["row count differs from order count"]
        if len(rows) != ref.order_count and not duplicate_ids
        else []
    )
    checks.append(
        _check(
            "one_row_per_order",
            "One result row per order",
            duplicate_ids + row_count_bad,
        )
    )

    item_bad = [
        f.order_id
        for f in ref.orders.values()
        if f.order_id in by_id and by_id[f.order_id][2] != f.item_count
    ]
    checks.append(
        _check(
            "item_count",
            "Item count per order matches the source",
            item_bad,
        )
    )

    pay_bad = [
        f.order_id
        for f in ref.orders.values()
        if f.order_id in by_id and by_id[f.order_id][3] != f.payment_count
    ]
    checks.append(
        _check(
            "payment_count",
            "Payment record count per order matches the source",
            pay_bad,
        )
    )

    amount_bad = []
    for f in ref.orders.values():
        got = by_id[f.order_id][1] if f.order_id in by_id else None
        if not _same(got, f.paid_cents):
            amount_bad.append(f.order_id)
    checks.append(
        _check(
            "amount_per_order",
            "Payment amount per order matches the independent total",
            amount_bad,
        )
    )

    if key == "distinct_amounts":
        # SUM(DISTINCT) cannot attribute which equal payment survives, so
        # multiplicity is checked per order: distinct amounts must equal
        # the payment record count.
        lost = [
            f.order_id
            for f in ref.orders.values()
            if f.order_id in by_id and by_id[f.order_id][4] != f.payment_count
        ]
        checks.append(
            _check(
                "payment_multiplicity",
                "Each payment record contributes exactly once",
                lost,
            )
        )
    else:
        assert lineage is not None
        checks.append(
            _check(
                "payment_multiplicity",
                "Each payment record contributes exactly once",
                _lineage_mismatches(lineage, ref),
            )
        )

    join_bad = [
        f.order_id
        for f in ref.orders.values()
        if f.order_id in by_id
        and by_id[f.order_id][5] != _expected_joined_rows(key, f)
    ]
    checks.append(
        _check(
            "joined_row_count",
            "Pre-aggregation row count per order is the expected fan-out",
            join_bad,
        )
    )

    reported_total = sum(row[1] for row in rows if row[1] is not None)
    global_ok = [] if reported_total == ref.global_paid_cents else ["global total"]
    checks.append(
        _check(
            "global_cents",
            "Grand total matches the source payment total in cents",
            global_ok,
        )
    )
    return checks
