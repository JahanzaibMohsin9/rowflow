"""A small invented fixture. The source of truth is independent of the SQL strategies."""

from contextlib import closing

import duckdb
from pydantic import BaseModel

ORDERS = {
    "RF-1042": (2, [23939, 23939]),
    "RF-1043": (3, [8900]),
    "RF-1044": (1, [6990, 3000]),
    "RF-1045": (0, [3600]),
    "RF-1046": (1, []),
}

JOIN = """FROM orders o
LEFT JOIN items i USING (order_id)
LEFT JOIN payments p USING (order_id)"""

QUERIES = {
    "joined": f"""SELECT o.order_id, SUM(p.cents) AS paid
{JOIN}
GROUP BY o.order_id""",
    "distinct": f"""SELECT o.order_id, SUM(DISTINCT p.cents) AS paid
{JOIN}
GROUP BY o.order_id""",
    "grouped": """WITH item_counts AS (
  SELECT order_id, COUNT(*) AS n FROM items GROUP BY order_id
), payment_totals AS (
  SELECT order_id, SUM(cents) AS paid FROM payments GROUP BY order_id
)
SELECT o.order_id, p.paid, i.n
FROM orders o
LEFT JOIN item_counts i USING (order_id)
LEFT JOIN payment_totals p USING (order_id)""",
}


class Order(BaseModel):
    id: str
    items: int
    payments: list[int]
    expected: int | None
    results: dict[str, int | None]


class Sample(BaseModel):
    synthetic: bool = True
    currency: str = "BRL"
    queries: dict[str, str]
    orders: list[Order]


def analyze_sample() -> Sample:
    with closing(duckdb.connect(":memory:", config={"enable_external_access": "false"})) as db:
        db.execute("""
            CREATE TABLE orders (order_id VARCHAR PRIMARY KEY);
            CREATE TABLE items (order_id VARCHAR, item_id INTEGER);
            CREATE TABLE payments (order_id VARCHAR, seq INTEGER, cents BIGINT);
        """)
        db.executemany("INSERT INTO orders VALUES (?)", [(key,) for key in ORDERS])
        db.executemany(
            "INSERT INTO items VALUES (?, ?)",
            [(key, i) for key, (n, _) in ORDERS.items() for i in range(1, n + 1)],
        )
        db.executemany(
            "INSERT INTO payments VALUES (?, ?, ?)",
            [
                (key, i, v)
                for key, (_, amounts) in ORDERS.items()
                for i, v in enumerate(amounts, 1)
            ],
        )
        results = {}
        for name, query in QUERIES.items():
            rows = db.execute(query).fetchall()
            if len(rows) != len(ORDERS) or {r[0] for r in rows} != ORDERS.keys():
                raise ValueError("Unexpected order identities or duplicate rows")
            results[name] = {row[0]: row[1] for row in rows}
    return Sample(
        queries=QUERIES,
        orders=[
            Order(
                id=key,
                items=items,
                payments=payments,
                expected=sum(payments) if payments else None,
                results={name: values[key] for name, values in results.items()},
            )
            for key, (items, payments) in ORDERS.items()
        ],
    )
