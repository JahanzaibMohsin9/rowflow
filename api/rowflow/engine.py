"""DuckDB execution. One in-memory connection per run, external access and
extension installation disabled, values inserted as parameters."""

from __future__ import annotations

import duckdb

from .ingestion import Ingested

CONFIG = {
    "enable_external_access": "false",
    "autoinstall_known_extensions": "false",
    "autoload_known_extensions": "false",
}

ResultRow = tuple[str, int | None, int, int, int, int]
LineageRow = tuple[str, str, int]


def open_db() -> duckdb.DuckDBPyConnection:
    return duckdb.connect(":memory:", config=CONFIG)


def load(db: duckdb.DuckDBPyConnection, ing: Ingested) -> None:
    db.execute("CREATE TABLE orders (order_id VARCHAR PRIMARY KEY)")
    db.execute("CREATE TABLE items (order_id VARCHAR, item_id VARCHAR)")
    db.execute(
        "CREATE TABLE payments (order_id VARCHAR, payment_id VARCHAR, cents BIGINT)"
    )
    if ing.orders:
        db.executemany(
            "INSERT INTO orders VALUES (?)", [(o.order_id,) for o in ing.orders]
        )
    if ing.items:
        db.executemany(
            "INSERT INTO items VALUES (?, ?)",
            [(i.order_id, i.item_id) for i in ing.items],
        )
    if ing.payments:
        db.executemany(
            "INSERT INTO payments VALUES (?, ?, ?)",
            [(p.order_id, p.payment_id, p.cents) for p in ing.payments],
        )


def query(db: duckdb.DuckDBPyConnection, sql: str) -> list[tuple]:
    return db.execute(sql).fetchall()
