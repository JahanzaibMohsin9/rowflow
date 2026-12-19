from __future__ import annotations

import pytest
from conftest import fx

from rowflow import ingestion
from rowflow.errors import InvalidInput, TooLarge
from rowflow.ingestion import ingest

BASIC = {
    "orders_csv": fx("basic_orders.csv"),
    "items_csv": fx("basic_items.csv"),
    "payments_csv": fx("basic_payments.csv"),
}


def test_bom_and_header_whitespace_are_tolerated():
    ing = ingest(**BASIC)
    # The orders file starts with a UTF-8 BOM and the items header has
    # padding around a name; both must resolve to clean mappings.
    assert ing.mapping["orders"] == {"order_id": "order_id"}
    assert ing.mapping["items"] == {"order_id": "order_id", "item_id": "order_item_id"}
    assert ing.mapping["payments"] == {
        "order_id": "order_id",
        "payment_id": "payment_sequential",
        "amount": "payment_value",
    }


def test_ids_are_preserved_literally():
    ing = ingest(**BASIC)
    assert [o.order_id for o in ing.orders] == ["00042", "A-103", "B-7", "C-9", "D-1"]


def test_extra_columns_are_discarded():
    from dataclasses import fields

    ing = ingest(**BASIC)
    # Only mapped values survive: rows carry keys and cents, nothing else.
    assert [f.name for f in fields(ing.orders[0])] == ["row", "order_id"]
    assert [f.name for f in fields(ing.items[0])] == ["row", "order_id", "item_id"]
    assert [f.name for f in fields(ing.payments[0])] == [
        "row",
        "order_id",
        "payment_id",
        "cents",
    ]


def test_generic_schema_names_are_accepted():
    orders = b"order_id\nG-1\n"
    items = b"order_id,item_id\nG-1,1\n"
    payments = b"order_id,payment_id,payment_amount\nG-1,1,10.00\n"
    ing = ingest(orders, items, payments)
    assert ing.mapping["items"]["item_id"] == "item_id"
    assert ing.mapping["payments"]["payment_id"] == "payment_id"
    assert ing.mapping["payments"]["amount"] == "payment_amount"
    assert ing.payments[0].cents == 1000


def test_explicit_mapping_overrides_detection():
    orders = b"Customer Id\nX-1\n"
    items = b"Order,Line\nX-1,1\n"
    payments = b"Order,Seq,Value\nX-1,1,9.99\n"
    mapping = (
        '{"orders": {"order_id": "Customer Id"},'
        ' "items": {"order_id": "Order", "item_id": "Line"},'
        ' "payments": {"order_id": "Order", "payment_id": "Seq", "amount": "Value"}}'
    )
    ing = ingest(orders, items, payments, mapping)
    assert ing.orders[0].order_id == "X-1"
    assert ing.payments[0].cents == 999


def test_explicit_mapping_unknown_field():
    with pytest.raises(InvalidInput) as err:
        ingest(b"order_id\nX-1\n", b"order_id,order_item_id\nX-1,1\n",
               b"order_id,payment_sequential,payment_value\nX-1,1,1.00\n",
               '{"orders": {"nope": "order_id"}}')
    assert err.value.context["fields"] == ["nope"]


def test_explicit_mapping_missing_column():
    with pytest.raises(InvalidInput) as err:
        ingest(b"order_id\nX-1\n", b"order_id,order_item_id\nX-1,1\n",
               b"order_id,payment_sequential,payment_value\nX-1,1,1.00\n",
               '{"orders": {"order_id": "Absent"}}')
    assert err.value.context["column"] == "Absent"


def test_explicit_mapping_two_fields_one_column():
    with pytest.raises(InvalidInput):
        ingest(b"order_id\nX-1\n", b"order_id,order_item_id\nX-1,1\n",
               b"order_id,payment_sequential,payment_value\nX-1,1,1.00\n",
               '{"payments": {"payment_id": "order_id", "amount": "order_id",'
               ' "order_id": "order_id"}}')


def test_ambiguous_columns_are_rejected():
    orders = b"order_id\nX-1\n"
    items = b"order_id,order_item_id,item_id\nX-1,1,1\n"  # two candidates
    payments = b"order_id,payment_sequential,payment_value\nX-1,1,1.00\n"
    with pytest.raises(InvalidInput) as err:
        ingest(orders, items, payments)
    assert err.value.context["field"] == "item_id"


def test_case_only_duplicates_are_ambiguous():
    orders = b"order_id\nX-1\n"
    items = b"order_id,order_item_id,Order_Item_Id\nX-1,1,1\n"
    payments = b"order_id,payment_sequential,payment_value\nX-1,1,1.00\n"
    with pytest.raises(InvalidInput) as err:
        ingest(orders, items, payments)
    assert "ambiguous" in err.value.message


def test_missing_required_column():
    orders = b"order_id\nX-1\n"
    items = b"order_id\nX-1\n"  # no item_id column
    payments = b"order_id,payment_sequential,payment_value\nX-1,1,1.00\n"
    with pytest.raises(InvalidInput) as err:
        ingest(orders, items, payments)
    assert err.value.context["file"] == "items"
    assert err.value.context["expected"] == ["order_item_id", "item_id"]


def test_duplicate_header_names_rejected():
    orders = b"order_id,order_id\nX-1,X-1\n"
    with pytest.raises(InvalidInput) as err:
        ingest(orders, b"order_id,item_id\nX-1,1\n",
               b"order_id,payment_id,amount\nX-1,1,1.00\n")
    assert err.value.context["column"] == "order_id"


def test_blank_required_key_reports_row():
    with pytest.raises(InvalidInput) as err:
        ingest(fx("blank_key_orders.csv"), fx("blank_key_items.csv"),
               fx("blank_key_payments.csv"))
    assert err.value.context["file"] == "items"
    assert err.value.context["row"] == 2


def test_bad_amount_reports_row_and_column():
    with pytest.raises(InvalidInput) as err:
        ingest(fx("bad_amount_orders.csv"), fx("bad_amount_items.csv"),
               fx("bad_amount_payments.csv"))
    assert err.value.context["file"] == "payments"
    assert err.value.context["row"] == 1
    assert err.value.context["column"] == "payment_value"


def test_non_utf8_rejected():
    with pytest.raises(InvalidInput):
        ingest(b"\xff\xfe\x00o\x00r\x00d", b"order_id,item_id\nX-1,1\n",
               b"order_id,payment_id,amount\nX-1,1,1.00\n")


def test_row_cap(monkeypatch):
    monkeypatch.setattr(ingestion, "MAX_ROWS_PER_TABLE", 3)
    with pytest.raises(TooLarge) as err:
        ingest(**BASIC)
    assert err.value.context["file"] == "orders"


def test_oversized_field_rejected():
    giant = b"order_id\n" + b"a" * (ingestion.MAX_FIELD_BYTES + 10) + b"\n"
    with pytest.raises(TooLarge):
        ingest(giant, b"order_id,item_id\nX-1,1\n",
               b"order_id,payment_id,amount\nX-1,1,1.00\n")


def test_blank_lines_are_skipped():
    orders = b"order_id\nX-1\n\nX-2\n\n"
    items = b"order_id,item_id\nX-1,1\nX-2,1\n"
    payments = b"order_id,payment_id,amount\nX-1,1,1.00\nX-2,1,2.00\n"
    ing = ingest(orders, items, payments)
    assert len(ing.orders) == 2


def test_bad_mapping_json():
    with pytest.raises(InvalidInput):
        ingest(**BASIC, mapping_json="not json")


def test_empty_orders_file_rejected():
    with pytest.raises(InvalidInput) as err:
        ingest(
            b"order_id\n",
            b"order_id,item_id\nX-1,1\n",
            b"order_id,payment_id,amount\nX-1,1,1.00\n",
        )
    assert err.value.context["file"] == "orders"
    assert "no data rows" in err.value.message
