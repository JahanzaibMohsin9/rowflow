from __future__ import annotations

import io
import json
import zipfile
from contextlib import closing

import duckdb
from conftest import fx, post_run

from rowflow import engine
from rowflow.ingestion import ingest


def create(client, prefix="basic"):
    response = post_run(client, prefix)
    assert response.status_code == 201, response.text
    return response.json()


def compare(client, run_id, strategies):
    response = client.post(
        f"/api/runs/{run_id}/compare", json={"strategies": strategies}
    )
    assert response.status_code == 200, response.text
    return response.json()


def export(client, run_id, strategy):
    response = client.get(
        f"/api/runs/{run_id}/export", params={"strategy": strategy}
    )
    return response


def open_zip(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    return zipfile.ZipFile(io.BytesIO(response.content))


def load_basic(db):
    ing = ingest(
        fx("basic_orders.csv"), fx("basic_items.csv"), fx("basic_payments.csv")
    )
    engine._insert_rows(db, "orders", [(o.order_id,) for o in ing.orders])
    engine._insert_rows(db, "items", [(i.order_id, i.item_id) for i in ing.items])
    engine._insert_rows(
        db, "payments", [(p.order_id, p.payment_id, p.cents) for p in ing.payments]
    )


def test_export_contains_the_four_artifacts(client):
    run = create(client)
    compare(client, run["run_id"], ["group_children"])
    bundle = open_zip(export(client, run["run_id"], "group_children"))
    assert set(bundle.namelist()) == {
        "repaired.sql",
        "assert_conservation.sql",
        "reconciliation_report.json",
        "affected_orders.csv",
    }
    report = json.loads(bundle.read("reconciliation_report.json"))
    assert report["contract"]["metric"] == "payments_per_order"
    assert report["contract"]["currency"] == "BRL"
    assert report["strategy"]["key"] == "group_children"
    assert report["totals"]["difference_cents"] == 0
    assert all(c["passed"] for c in report["checks"])
    assert report["affected_orders"]["count"] == 2
    assert report["input"]["mapping"]["payments"]["amount"] == "payment_value"
    repaired = bundle.read("repaired.sql").decode()
    assert "CREATE TABLE IF NOT EXISTS orders" in repaired
    assert "CREATE VIEW reported AS" in repaired
    assert "GROUP BY order_id" in repaired
    affected = bundle.read("affected_orders.csv").decode()
    lines = affected.strip().splitlines()
    assert lines[0].startswith("order_id,items,payments,source_cents")
    assert any(line.startswith("00042,2,2,47878,95756,47878") for line in lines)
    assert any(line.startswith("A-103,3,1,8900,26700,8900") for line in lines)


def test_export_replays_and_catches_a_broken_repair(client):
    run = create(client)
    compare(client, run["run_id"], ["group_children"])
    bundle = open_zip(export(client, run["run_id"], "group_children"))
    repaired = bundle.read("repaired.sql").decode()
    assertion = bundle.read("assert_conservation.sql").decode()

    with closing(duckdb.connect(":memory:")) as db:  # a fresh, unrelated connection
        db.execute(repaired)
        load_basic(db)
        assert db.execute(assertion).fetchall() == []  # good output passes
        # The future mistake this bundle guards against: someone swaps the
        # repaired query back to the naive two-child join (or regresses it).
        db.execute("DROP VIEW reported")
        db.execute(
            "CREATE VIEW reported AS SELECT o.order_id, SUM(p.cents) AS paid_cents"
            " FROM orders o"
            " LEFT JOIN items i ON i.order_id = o.order_id"
            " LEFT JOIN payments p ON p.order_id = o.order_id"
            " GROUP BY o.order_id"
        )
        broken = db.execute(assertion).fetchall()
        ids = {row[0] for row in broken}
        assert {"00042", "A-103"} <= ids  # the assertion names the orders


def test_assertion_is_insensitive_to_source_data_changes(client):
    """A view recomputes from source data, so an updated payment record
    flows through and still reconciles — the check targets the query."""
    run = create(client)
    compare(client, run["run_id"], ["group_children"])
    bundle = open_zip(export(client, run["run_id"], "group_children"))
    repaired = bundle.read("repaired.sql").decode()
    assertion = bundle.read("assert_conservation.sql").decode()
    with closing(duckdb.connect(":memory:")) as db:
        db.execute(repaired)
        load_basic(db)
        db.execute(
            "UPDATE payments SET cents = cents + 100"
            " WHERE order_id = '00042' AND payment_id = '2'"
        )
        assert db.execute(assertion).fetchall() == []


def test_export_gating(client):
    run = create(client)
    run_id = run["run_id"]
    # Strategy not compared yet.
    early = export(client, run_id, "group_children")
    assert early.status_code == 409
    assert early.json()["detail"]["reason"] == "not_executed"
    # Failing strategy refused.
    failing = export(client, run_id, "naive_join")
    assert failing.status_code == 409
    detail = failing.json()["detail"]
    assert detail["reason"] == "checks_failed"
    assert "amount_per_order" in detail["failed_checks"]
    # Unknown strategy and unknown run.
    assert export(client, run_id, "drop_table").status_code == 422
    assert export(client, "doesnotexist", "group_children").status_code == 404


def test_export_blocked_for_orphan_run(client):
    run = create(client, "orphan")
    response = export(client, run["run_id"], "group_children")
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "orphan_children"


def test_clean_run_export_has_no_affected_orders(client):
    run = create(client, "clean")
    response = export(client, run["run_id"], "naive_join")  # passes on clean data
    bundle = open_zip(response)
    affected = bundle.read("affected_orders.csv").decode()
    assert affected.strip().splitlines() == [
        (
            "order_id,items,payments,source_cents,original_report_cents,"
            "repaired_report_cents"
        )
    ]


def test_formula_injection_is_escaped_in_affected_orders(client):
    orders = b"order_id\n=1+1\n"
    items = b"order_id,item_id\n=1+1,1\n=1+1,2\n"
    payments = b"order_id,payment_id,amount\n=1+1,1,10.00\n"
    response = client.post(
        "/api/runs",
        files={
            "orders": ("o.csv", orders, "text/csv"),
            "items": ("i.csv", items, "text/csv"),
            "payments": ("p.csv", payments, "text/csv"),
        },
    )
    assert response.status_code == 201, response.text
    run_id = response.json()["run_id"]
    compare(client, run_id, ["group_children"])
    bundle = open_zip(export(client, run_id, "group_children"))
    affected = bundle.read("affected_orders.csv").decode()
    data_lines = affected.strip().splitlines()[1:]
    assert data_lines, "the inflated order should be listed"
    assert data_lines[0].startswith("'=1+1,")
