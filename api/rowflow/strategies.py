"""Approved SQL strategies. Fixed templates over fixed schemas.

Users and models never write SQL here; a model-suggested plan (milestone 3)
can only select one of these templates. Result columns are uniform:
(order_id, paid_cents, item_count, payment_count, distinct_amounts,
joined_rows). paid_cents is NULL when an order has no payment records:
missing is never zero.
"""

from __future__ import annotations

from dataclasses import dataclass

JOIN = """FROM orders o
LEFT JOIN items i ON i.order_id = o.order_id
LEFT JOIN payments p ON p.order_id = o.order_id"""

_NAIVE_SELECT = """SELECT o.order_id,
       {aggregate} AS paid_cents,
       COUNT(DISTINCT i.item_id) AS item_count,
       COUNT(DISTINCT p.payment_id) AS payment_count,
       COUNT(DISTINCT p.cents) AS distinct_amounts,
       COUNT(*) AS joined_rows
{JOIN}
GROUP BY o.order_id"""

# Lineage: how many times each payment row appears in the pre-aggregation
# stream the strategy actually joins. Expected under a correct report: 1.
_NAIVE_LINEAGE = """SELECT o.order_id, p.payment_id, COUNT(*) AS copies
{JOIN}
WHERE p.payment_id IS NOT NULL
GROUP BY o.order_id, p.payment_id"""

GROUPED = """WITH item_counts AS (
  SELECT order_id, COUNT(*) AS item_count FROM items GROUP BY order_id
), payment_totals AS (
  SELECT order_id, SUM(cents) AS paid_cents, COUNT(*) AS payment_count
  FROM payments GROUP BY order_id
), distinct_amounts AS (
  SELECT order_id, COUNT(DISTINCT cents) AS n FROM payments GROUP BY order_id
)
SELECT o.order_id,
       pt.paid_cents,
       COALESCE(ic.item_count, 0) AS item_count,
       COALESCE(pt.payment_count, 0) AS payment_count,
       COALESCE(da.n, 0) AS distinct_amounts,
       1 AS joined_rows
FROM orders o
LEFT JOIN item_counts ic ON ic.order_id = o.order_id
LEFT JOIN payment_totals pt ON pt.order_id = o.order_id
LEFT JOIN distinct_amounts da ON da.order_id = o.order_id"""

# Lineage through the grouped path itself: every payment flows into its
# order's summary (the CTE the strategy actually joins) exactly once.
_GROUPED_LINEAGE = """WITH payment_totals AS (
  SELECT order_id, SUM(cents) AS paid_cents FROM payments GROUP BY order_id
)
SELECT pay.order_id, pay.payment_id, COUNT(*) AS copies
FROM payments pay
JOIN payment_totals pt ON pt.order_id = pay.order_id
JOIN orders o ON o.order_id = pay.order_id
GROUP BY pay.order_id, pay.payment_id"""


@dataclass(frozen=True, slots=True)
class Strategy:
    key: str
    label: str
    sql: str
    lineage_sql: str | None
    why: str


STRATEGIES: dict[str, Strategy] = {
    "naive_join": Strategy(
        key="naive_join",
        label="Original join",
        sql=_NAIVE_SELECT.format(aggregate="SUM(p.cents)", JOIN=JOIN),
        lineage_sql=_NAIVE_LINEAGE.format(JOIN=JOIN),
        why=(
            "Both child tables join straight onto orders, so each payment "
            "row repeats once per matching item before the SUM."
        ),
    ),
    "distinct_amounts": Strategy(
        key="distinct_amounts",
        label="Distinct amounts",
        sql=_NAIVE_SELECT.format(aggregate="SUM(DISTINCT p.cents)", JOIN=JOIN),
        lineage_sql=None,
        why=(
            "SUM(DISTINCT) collapses equal amounts inside an order, so two "
            "separate payments of the same value are counted once."
        ),
    ),
    "group_children": Strategy(
        key="group_children",
        label="Group by order",
        sql=GROUPED,
        lineage_sql=_GROUPED_LINEAGE,
        why=(
            "Each child table is summarized by order before joining, so "
            "every payment and item contributes exactly once."
        ),
    ),
}

BASELINE = "naive_join"
STRATEGY_KEYS = tuple(STRATEGIES)


def get_strategy(key: str) -> Strategy:
    return STRATEGIES[key]
