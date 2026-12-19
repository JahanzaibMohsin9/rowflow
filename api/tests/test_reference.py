from __future__ import annotations

import pytest
from conftest import fx

from rowflow import reference as reference_mod
from rowflow.errors import InvalidInput, TooLarge
from rowflow.ingestion import ingest
from rowflow.reference import build_reference


def build(prefix: str):
    return build_reference(
        ingest(
            fx(f"{prefix}_orders.csv"),
            fx(f"{prefix}_items.csv"),
            fx(f"{prefix}_payments.csv"),
        )
    )


def test_basic_reference_totals():
    ref = build("basic")
    assert ref.order_count == 5
    assert ref.item_rows == 7
    assert ref.payment_rows == 6
    # 239.39*2 + 89.00 + 69.90 + 30.00 + 36.00 in cents
    assert ref.global_paid_cents == 70368


def test_equal_payments_and_fanout_math():
    ref = build("basic")
    f = ref.orders["00042"]
    assert f.item_count == 2
    assert f.payment_count == 2
    assert f.paid_cents == 47878
    assert f.naive_paid == 95756  # max(2,1) * 47878
    assert f.distinct_paid == 23939  # equal amounts collapse
    assert f.joined_rows == 4
    assert f.equal_amounts is True
    assert f.distinct_amounts == 1
    assert ref.orders_with_equal_amounts == ["00042"]


def test_zero_items_order_keeps_payment():
    ref = build("basic")
    f = ref.orders["C-9"]
    assert f.item_count == 0
    assert f.paid_cents == 3600
    assert f.naive_paid == 3600  # max(0,1) * 3600
    assert f.joined_rows == 1
    assert ref.orders_without_items == ["C-9"]


def test_missing_payment_is_none_not_zero():
    ref = build("basic")
    f = ref.orders["D-1"]
    assert f.payment_count == 0
    assert f.paid_cents is None
    assert f.naive_paid is None
    assert f.distinct_paid is None
    assert ref.orders_without_payments == ["D-1"]
    # The missing order contributes nothing to the global total.
    assert ref.global_paid_cents == 70368


def test_explicit_zero_payment_is_zero_not_missing():
    ref = build("missing_zero")
    assert ref.orders["MZ-1"].paid_cents == 0
    assert ref.orders["MZ-1"].payment_count == 1
    assert ref.orders["MZ-2"].paid_cents is None
    assert ref.global_paid_cents == 0


def test_duplicate_order_id_blocked_with_rows():
    ing = ingest(
        b"order_id\nDUP-1\nDUP-1\n",
        b"order_id,item_id\nDUP-1,1\n",
        b"order_id,payment_id,amount\nDUP-1,1,1.00\n",
    )
    with pytest.raises(InvalidInput) as err:
        build_reference(ing)
    assert err.value.context["row"] == 2
    assert err.value.context["first_seen_row"] == 1


def test_duplicate_payment_identity_blocked_with_rows():
    with pytest.raises(InvalidInput) as err:
        build("dup_payment")
    assert err.value.context["row"] == 2
    assert err.value.context["first_seen_row"] == 1
    assert err.value.context["file"] == "payments"


def test_duplicate_item_identity_blocked():
    ing = ingest(
        b"order_id\nX-1\n",
        b"order_id,item_id\nX-1,1\nX-1,1\n",
        b"order_id,payment_id,amount\nX-1,1,1.00\n",
    )
    with pytest.raises(InvalidInput):
        build_reference(ing)


def test_orphans_are_classified():
    ref = build("orphan")
    assert ref.orphan_payments == [(3, "GHOST-9", "1", 500)]
    assert ref.orphan_items == []
    # The orphan payment is excluded from reconcilable totals.
    assert ref.global_paid_cents == 3000


def test_expansion_cap_blocks_runaway_join():
    with pytest.raises(TooLarge) as err, pytest.MonkeyPatch.context() as mp:
        mp.setattr(reference_mod, "MAX_EXPANDED_JOIN_ROWS", 5)
        build("basic")
    assert err.value.context["limit_rows"] == 5
    assert err.value.context["actual_rows"] == 11


def test_row_references_are_kept():
    ref = build("basic")
    f = ref.orders["00042"]
    assert f.order_row == 1
    assert f.item_rows == [1, 2]
    assert [r.row for r in f.payments] == [1, 2]
