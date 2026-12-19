from __future__ import annotations

import csv
import io
from contextlib import closing

import pytest

from rowflow import engine
from rowflow.errors import InvalidInput
from rowflow.ingestion import ingest
from rowflow.reference import build_reference
from rowflow.strategies import STRATEGIES


def build_csv(rows: list[list[str]]) -> bytes:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


HOSTILE = "a'b\\c\"d,e;--/**/f€日"


def test_hostile_id_characters_round_trip_exactly():
    ing = ingest(
        build_csv([["order_id"], [HOSTILE], ["plain"]]),
        build_csv([["order_id", "item_id"], [HOSTILE, "1"], ["plain", "1"]]),
        build_csv(
            [["order_id", "payment_id", "payment_value"], [HOSTILE, "1", "10.00"],
             ["plain", "1", "5.00"]]
        ),
    )
    ref = build_reference(ing)
    with closing(engine.open_db()) as db:
        engine.load(db, ing)
        stored = {r[0] for r in engine.query(db, "SELECT order_id FROM orders")}
        assert stored == {HOSTILE, "plain"}
        naive = engine.query(db, STRATEGIES["naive_join"].sql)
        by_id = {r[0]: r for r in naive}
        assert by_id[HOSTILE][1] == 1000
        assert by_id["plain"][1] == 500
        assert ref.orders[HOSTILE].paid_cents == 1000


def test_control_characters_in_keys_rejected():
    with pytest.raises(InvalidInput) as err:
        ingest(
            b"order_id\nbad\x00id\n",
            b"order_id,item_id\nX,1\n",
            b"order_id,payment_id,amount\nX,1,1.00\n",
        )
    assert err.value.context["row"] == 1


def test_sql_literal_escapes_and_rejects():
    assert engine.sql_literal("it's") == "'it''s'"
    assert engine.sql_literal("back\\slash") == "'back\\slash'"
    assert engine.sql_literal(123) == "123"
    assert engine.sql_literal(HOSTILE) == "'" + HOSTILE.replace("'", "''") + "'"
    with pytest.raises(ValueError):
        engine.sql_literal("null\x00byte")
    with pytest.raises(ValueError):
        engine.sql_literal("tab\tid")


def test_external_file_reads_are_disabled():
    ing = ingest(
        b"order_id\nA\nB\n",
        b"order_id,item_id\nA,1\nB,1\n",
        b"order_id,payment_id,amount\nA,1,1.00\nB,1,2.00\n",
    )
    with closing(engine.open_db()) as db:
        engine.load(db, ing)
        with pytest.raises(Exception):  # noqa: B017 - DuckDB's own error type
            db.execute("SELECT * FROM read_csv_auto('fixtures/basic_orders.csv')")
