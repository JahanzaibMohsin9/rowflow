"""Upgrade 1: per-run currency, interactive column mapping and the bundled
2,000-order USD benchmark."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile

import pytest
from conftest import fx, post_run

from rowflow import benchmark
from rowflow.ingestion import ingest
from rowflow.reference import build_reference

# ---------------------------------------------------------------- currency


@pytest.mark.parametrize("code", ["BRL", "USD", "EUR", "GBP"])
def test_run_keeps_the_chosen_currency_through_export(client, code):
    response = post_run(client, "basic", currency=code)
    assert response.status_code == 201, response.text
    run = response.json()
    assert run["currency"] == code
    # Money values are currency-independent integer cents.
    assert run["source"]["payment_cents"] == 70368
    client.post(f"/api/runs/{run['run_id']}/compare", json={"strategies": ["group_children"]})
    bundle = zipfile.ZipFile(
        io.BytesIO(
            client.get(
                f"/api/runs/{run['run_id']}/export", params={"strategy": "group_children"}
            ).content
        )
    )
    report = json.loads(bundle.read("reconciliation_report.json"))
    assert report["contract"]["currency"] == code
    assert f"-- Currency: {code}" in bundle.read("repaired.sql").decode()


def test_default_currency_is_still_brl(client):
    assert post_run(client, "basic").json()["currency"] == "BRL"


# ------------------------------------------------------ interactive mapping


def files(orders: bytes, items: bytes, payments: bytes):
    return {
        "orders": ("o.csv", orders, "text/csv"),
        "items": ("i.csv", items, "text/csv"),
        "payments": ("p.csv", payments, "text/csv"),
    }


ODD_ORDERS = b"ref,status\n001,paid\n002,paid\n"
ODD_ITEMS = b"ref,line,order_item_id,item_id\n001,1,1,1\n002,1,1,1\n"
ODD_PAYMENTS = b"ref,seq,total_usd\n001,1,10.00\n002,1,5.50\n"


def test_partial_preview_returns_headers_and_issues_instead_of_failing(client):
    response = client.post(
        "/api/runs/preview",
        files=files(ODD_ORDERS, ODD_ITEMS, ODD_PAYMENTS),
        data={"partial": "true"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["headers"] == {
        "orders": ["ref", "status"],
        "items": ["ref", "line", "order_item_id", "item_id"],
        "payments": ["ref", "seq", "total_usd"],
    }
    assert body["mapping"]["orders"] == {"order_id": None}
    assert body["mapping"]["items"]["item_id"] is None
    issues = {(i["file"], i["field"]): i for i in body["issues"]}
    assert issues[("orders", "order_id")]["problem"] == "missing"
    assert issues[("items", "item_id")]["problem"] == "ambiguous"
    assert issues[("items", "item_id")]["candidates"] == ["item_id", "order_item_id"]
    assert len(issues) == 6  # every unresolved field, nothing more


def test_default_preview_still_fails_fast_and_reports_headers(client):
    strict = client.post("/api/runs/preview", files=files(ODD_ORDERS, ODD_ITEMS, ODD_PAYMENTS))
    assert strict.status_code == 422
    ok = client.post(
        "/api/runs/preview",
        files=files(fx("basic_orders.csv"), fx("basic_items.csv"), fx("basic_payments.csv")),
    )
    assert ok.status_code == 200
    assert ok.json()["headers"]["items"] == ["order_id", "order_item_id", "price"]
    assert ok.json()["issues"] == []


def test_user_chosen_mapping_and_currency_create_the_run(client):
    mapping = {
        "orders": {"order_id": "ref"},
        "items": {"order_id": "ref", "item_id": "line"},
        "payments": {"order_id": "ref", "payment_id": "seq", "amount": "total_usd"},
    }
    response = client.post(
        "/api/runs",
        files=files(ODD_ORDERS, ODD_ITEMS, ODD_PAYMENTS),
        data={"mapping": json.dumps(mapping), "currency": "USD"},
    )
    assert response.status_code == 201, response.text
    run = response.json()
    assert run["currency"] == "USD"
    assert run["mapping"] == mapping
    assert run["source"]["payment_cents"] == 1550
    assert run["baseline"]["passed"] is True  # one item, one payment each


def test_user_mapping_to_the_same_column_twice_is_refused(client):
    mapping = {
        "orders": {"order_id": "ref"},
        "items": {"order_id": "ref", "item_id": "ref"},
        "payments": {"order_id": "ref", "payment_id": "seq", "amount": "total_usd"},
    }
    response = client.post(
        "/api/runs",
        files=files(ODD_ORDERS, ODD_ITEMS, ODD_PAYMENTS),
        data={"mapping": json.dumps(mapping), "currency": "USD"},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["message"] == "two fields map to the same column"


# ---------------------------------------------------------------- benchmark


@pytest.fixture(scope="module")
def bench():
    return benchmark.generate()


def test_benchmark_is_deterministic(bench):
    again = benchmark.generate()
    assert bench == again
    digest = hashlib.sha256(
        bench.orders_csv + bench.items_csv + bench.payments_csv
    ).hexdigest()
    assert digest == hashlib.sha256(
        again.orders_csv + again.items_csv + again.payments_csv
    ).hexdigest()


def test_benchmark_contains_every_trap(bench):
    ing = ingest(bench.orders_csv, bench.items_csv, bench.payments_csv)
    ref = build_reference(ing)
    assert ref.order_count == 2000
    assert all(len(o.order_id) == 7 for o in ing.orders)
    assert ing.orders[0].order_id == "0000001"  # leading zeros survive
    assert len(ref.orders_without_items) > 0
    assert len(ref.orders_without_payments) > 0
    assert len(ref.orders_with_equal_amounts) > 0
    assert any(p.cents < 0 for p in ing.payments)  # refunds
    assert max(f.item_count for f in ref.orders.values()) >= 5  # fan-out
    # Unpaid orders stay NULL (None), never zero.
    unpaid = next(iter(ref.orders_without_payments))
    assert ref.orders[unpaid].paid_cents is None
    # Extra, reordered columns are present and ignored by detection.
    header = next(csv.reader(io.StringIO(bench.payments_csv.decode())))
    assert header == ["order_id", "payment_type", "payment_value", "payment_sequential"]


def test_benchmark_endpoint_creates_a_usd_run_with_the_expected_verdicts(client):
    response = client.post("/api/runs/demo-benchmark")
    assert response.status_code == 201, response.text
    run = response.json()
    assert run["currency"] == "USD"
    # Pinned figures: the generator is seeded, so any drift is a change.
    assert run["counts"] == {
        "orders": 2000,
        "items": 3978,
        "payments": 2468,
        "estimated_joined_rows": 5146,
    }
    assert run["source"]["payment_cents"] == 50470459
    assert run["source"]["orders_without_items"] == 89
    assert run["source"]["orders_without_payments"] == 47
    assert run["source"]["orders_with_equal_payment_amounts"] == 230
    assert run["baseline"]["passed"] is False
    assert run["baseline"]["totals"]["difference_cents"] == 115442919  # fan-out
    compared = client.post(
        f"/api/runs/{run['run_id']}/compare",
        json={"strategies": ["distinct_amounts", "group_children"]},
    ).json()["results"]
    by_key = {r["strategy"]: r for r in compared}
    assert by_key["distinct_amounts"]["passed"] is False
    assert by_key["distinct_amounts"]["totals"]["difference_cents"] == -2816127
    assert by_key["group_children"]["passed"] is True
    assert by_key["group_children"]["totals"]["difference_cents"] == 0
