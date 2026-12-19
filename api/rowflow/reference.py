"""The independent reference ("oracle").

Built in plain Python from raw payment identities BEFORE any join runs.
No SQL, no DuckDB, nothing derived from a query. The engine's output is
compared against this, so a broken query cannot certify itself.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .errors import InvalidInput, TooLarge
from .ingestion import MAX_EXPANDED_JOIN_ROWS, Ingested


@dataclass(frozen=True, slots=True)
class PaymentRec:
    row: int
    payment_id: str
    cents: int


@dataclass(slots=True)
class OrderFacts:
    order_id: str
    order_row: int
    item_rows: list[int] = field(default_factory=list)
    item_ids: list[str] = field(default_factory=list)
    payments: list[PaymentRec] = field(default_factory=list)
    item_count: int = 0
    payment_count: int = 0
    paid_cents: int | None = None  # None means: no payment records, unknown
    distinct_amounts: int = 0
    equal_amounts: bool = False
    naive_paid: int | None = None  # expected under the naive two-child join
    distinct_paid: int | None = None  # expected under SUM(DISTINCT cents)
    joined_rows: int = 1  # rows the naive join produces for this order


@dataclass(slots=True)
class Reference:
    orders: dict[str, OrderFacts]  # insertion order preserved
    item_rows: int = 0
    payment_rows: int = 0
    global_paid_cents: int = 0
    orphan_items: list[tuple[int, str, str]] = field(default_factory=list)
    orphan_payments: list[tuple[int, str, str, int]] = field(default_factory=list)
    orders_without_items: list[str] = field(default_factory=list)
    orders_without_payments: list[str] = field(default_factory=list)
    orders_with_equal_amounts: list[str] = field(default_factory=list)

    @property
    def order_count(self) -> int:
        return len(self.orders)


def build_reference(ing: Ingested) -> Reference:
    orders: dict[str, OrderFacts] = {}
    for o in ing.orders:
        if o.order_id in orders:
            raise InvalidInput(
                "duplicate order id",
                file="orders",
                row=o.row,
                column="order_id",
                first_seen_row=orders[o.order_id].order_row,
            )
        orders[o.order_id] = OrderFacts(order_id=o.order_id, order_row=o.row)

    ref = Reference(orders=orders)

    seen_items: set[tuple[str, str]] = set()
    item_first_row: dict[tuple[str, str], int] = {}
    for it in ing.items:
        key = (it.order_id, it.item_id)
        if key in seen_items:
            raise InvalidInput(
                "duplicate (order_id, item_id)",
                file="items",
                row=it.row,
                column="item_id",
                first_seen_row=item_first_row[key],
            )
        seen_items.add(key)
        item_first_row[key] = it.row
        facts = orders.get(it.order_id)
        if facts is None:
            ref.orphan_items.append((it.row, it.order_id, it.item_id))
        else:
            facts.item_rows.append(it.row)
            facts.item_ids.append(it.item_id)
    ref.item_rows = len(ing.items)

    seen_payments: set[tuple[str, str]] = set()
    payment_first_row: dict[tuple[str, str], int] = {}
    for p in ing.payments:
        key = (p.order_id, p.payment_id)
        if key in seen_payments:
            raise InvalidInput(
                "duplicate (order_id, payment_id)",
                file="payments",
                row=p.row,
                column="payment_id",
                first_seen_row=payment_first_row[key],
            )
        seen_payments.add(key)
        payment_first_row[key] = p.row
        facts = orders.get(p.order_id)
        if facts is None:
            ref.orphan_payments.append((p.row, p.order_id, p.payment_id, p.cents))
        else:
            facts.payments.append(PaymentRec(p.row, p.payment_id, p.cents))
    ref.payment_rows = len(ing.payments)

    expanded = 0
    for facts in orders.values():
        i = len(facts.item_ids)
        p = len(facts.payments)
        facts.item_count = i
        facts.payment_count = p
        if p:
            facts.paid_cents = sum(rec.cents for rec in facts.payments)
            amounts = {rec.cents for rec in facts.payments}
            facts.distinct_amounts = len(amounts)
            facts.equal_amounts = facts.distinct_amounts < p
            facts.naive_paid = max(i, 1) * facts.paid_cents
            facts.distinct_paid = sum(amounts)
            ref.global_paid_cents += facts.paid_cents
        facts.joined_rows = max(i, 1) * max(p, 1)
        expanded += facts.joined_rows
        if not i:
            ref.orders_without_items.append(facts.order_id)
        if not p:
            ref.orders_without_payments.append(facts.order_id)
        if facts.equal_amounts:
            ref.orders_with_equal_amounts.append(facts.order_id)

    if expanded > MAX_EXPANDED_JOIN_ROWS:
        raise TooLarge(
            f"the join would expand to {expanded} rows",
            limit_rows=MAX_EXPANDED_JOIN_ROWS,
            actual_rows=expanded,
        )
    return ref
