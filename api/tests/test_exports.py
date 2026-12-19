from __future__ import annotations

import csv as csv_mod
import io
import json
import zipfile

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
    return client.get(f"/api/runs/{run_id}/export", params={"strategy": strategy})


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


class Replay:
    """A fresh DuckDB with repaired.sql applied and fixture data loaded."""

    def __init__(self, bundle, prefix="basic"):
        self.repaired = bundle.read("repaired.sql").decode()
        self.assertion = bundle.read("assert_conservation.sql").decode()
        self.db = duckdb.connect(":memory:")
        self.db.execute(self.repaired)
        if prefix == "basic":
            load_basic(self.db)
        else:
            ing = ingest(
                fx(f"{prefix}_orders.csv"),
                fx(f"{prefix}_items.csv"),
                fx(f"{prefix}_payments.csv"),
            )
            engine._insert_rows(self.db, "orders", [(o.order_id,) for o in ing.orders])
            engine._insert_rows(
                self.db, "items", [(i.order_id, i.item_id) for i in ing.items]
            )
            engine._insert_rows(
                self.db,
                "payments",
                [(p.order_id, p.payment_id, p.cents) for p in ing.payments],
            )
        self.db.execute("CREATE TEMP TABLE backup AS SELECT * FROM reported")

    def replace_view(self, sql: str) -> None:
        self.db.execute("DROP VIEW reported")
        self.db.execute(f"CREATE VIEW reported AS {sql}")

    def failures(self) -> dict[str, str]:
        rows = self.db.execute(self.assertion).fetchall()
        return {row[0]: row[1] for row in rows}

    def close(self):
        self.db.close()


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
    # The replay example uses this import's detected column names and
    # keeps IDs as text.
    assert '"payment_value": \'DECIMAL\'' in repaired
    assert '"order_id": \'VARCHAR\'' in repaired
    affected = bundle.read("affected_orders.csv").decode()
    lines = affected.strip().splitlines()
    assert lines[0].startswith("order_id,items,payments,source_cents")
    assert any(line.startswith("00042,2,2,47878,95756,47878") for line in lines)
    assert any(line.startswith("A-103,3,1,8900,26700,8900") for line in lines)


def test_replay_good_output_passes_including_equal_amounts(client):
    run = create(client)
    compare(client, run["run_id"], ["group_children"])
    bundle = open_zip(export(client, run["run_id"], "group_children"))
    replay = Replay(bundle)
    try:
        # 00042 has two equal payments: the correct report keeps both.
        assert replay.db.execute(replay.assertion).fetchall() == []
    finally:
        replay.close()


def test_replay_catches_a_broken_repair_query(client):
    run = create(client)
    compare(client, run["run_id"], ["group_children"])
    bundle = open_zip(export(client, run["run_id"], "group_children"))
    replay = Replay(bundle)
    try:
        replay.replace_view(
            "SELECT o.order_id, SUM(p.cents) AS paid_cents,"
            " COUNT(DISTINCT p.payment_id) AS payment_count"
            " FROM orders o"
            " LEFT JOIN items i ON i.order_id = o.order_id"
            " LEFT JOIN payments p ON p.order_id = o.order_id"
            " GROUP BY o.order_id"
        )
        failures = replay.failures()
        assert set(failures) == {"00042", "A-103"}
        assert "payment total differs" in failures["00042"]
    finally:
        replay.close()


def test_replay_catches_duplicate_report_rows(client):
    run = create(client)
    compare(client, run["run_id"], ["group_children"])
    bundle = open_zip(export(client, run["run_id"], "group_children"))
    replay = Replay(bundle)
    try:
        replay.replace_view(
            "SELECT * FROM backup UNION ALL"
            " SELECT * FROM (SELECT * FROM backup LIMIT 1)"
        )
        failures = replay.failures()
        assert failures  # a duplicated order must be named
        assert all("duplicate report rows" in reason for reason in failures.values())
    finally:
        replay.close()


def test_replay_catches_missing_unpaid_and_missing_paid_orders(client):
    run = create(client)
    compare(client, run["run_id"], ["group_children"])
    bundle = open_zip(export(client, run["run_id"], "group_children"))
    replay = Replay(bundle)
    try:
        # D-1 has no payment records (NULL paid) and 00042 is paid: dropping
        # either must fail, including the previously undetected unpaid case.
        replay.replace_view("SELECT * FROM backup WHERE paid_cents IS NOT NULL")
        failures = replay.failures()
        assert "D-1" in failures
        assert "order missing from the report" in failures["D-1"]

        replay.replace_view("SELECT * FROM backup WHERE order_id <> '00042'")
        failures = replay.failures()
        assert failures["00042"] == "order missing from the report"
    finally:
        replay.close()


def test_replay_catches_unknown_and_null_valued_report_rows(client):
    run = create(client)
    compare(client, run["run_id"], ["group_children"])
    bundle = open_zip(export(client, run["run_id"], "group_children"))
    replay = Replay(bundle)
    try:
        replay.replace_view(
            "SELECT * FROM backup UNION ALL"
            " SELECT NULL, NULL, NULL, NULL, NULL, NULL"
        )
        failures = replay.failures()
        assert None in failures
        assert "not in the orders table" in failures[None]

        replay.replace_view(
            "SELECT * FROM backup UNION ALL"
            " SELECT 'GHOST-1', 100, 1, 1, 1, 1"
        )
        failures = replay.failures()
        assert failures["GHOST-1"] == "report row for an order that is not in the orders table"
    finally:
        replay.close()


def test_replay_catches_payment_count_and_one_cent_errors(client):
    run = create(client)
    compare(client, run["run_id"], ["group_children"])
    bundle = open_zip(export(client, run["run_id"], "group_children"))
    replay = Replay(bundle)
    try:
        replay.replace_view(
            "SELECT order_id, paid_cents, payment_count + 1 AS payment_count,"
            " item_count, distinct_amounts, joined_rows FROM backup"
        )
        failures = replay.failures()
        basic_ids = {
            row.split(",")[0]
            for row in fx("basic_orders.csv").decode("utf-8-sig").splitlines()[1:]
        }
        assert set(failures) == basic_ids

        # The reviewer's cent-level check: raise one payment by one cent.
        replay.replace_view("SELECT * FROM backup")
        replay.db.execute(
            "UPDATE payments SET cents = cents + 1"
            " WHERE order_id = '00042' AND payment_id = '1'"
        )
        failures = replay.failures()
        assert set(failures) == {"00042"}
        assert "payment total differs" in failures["00042"]
    finally:
        replay.close()


def test_replay_fails_on_empty_report_and_empty_input(client):
    run = create(client)
    compare(client, run["run_id"], ["group_children"])
    bundle = open_zip(export(client, run["run_id"], "group_children"))
    replay = Replay(bundle)
    try:
        replay.replace_view(
            "SELECT order_id, paid_cents, payment_count FROM backup WHERE false"
        )
        failures = replay.failures()
        assert failures.get("replay") == "the reported view is empty; nothing was verified"
    finally:
        replay.close()


def test_replay_valid_zero_and_null_on_missing_zero_fixture(client):
    run = create(client, "missing_zero")
    compare(client, run["run_id"], ["group_children"])
    bundle = open_zip(export(client, run["run_id"], "group_children"))
    replay = Replay(bundle, prefix="missing_zero")
    try:
        # MZ-1 has an explicit 0.00 payment (zero, not NULL); MZ-2 has none
        # (NULL, not zero). Both are correct and must pass.
        assert replay.db.execute(replay.assertion).fetchall() == []
    finally:
        replay.close()


def test_export_gating(client):
    run = create(client)
    run_id = run["run_id"]
    early = export(client, run_id, "group_children")
    assert early.status_code == 409
    assert early.json()["detail"]["reason"] == "not_executed"
    failing = export(client, run_id, "naive_join")
    assert failing.status_code == 409
    detail = failing.json()["detail"]
    assert detail["reason"] == "checks_failed"
    assert "amount_per_order" in detail["failed_checks"]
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


def build_csv(rows: list[list[str]]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv_mod.writer(buffer)
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def hostile_run(client):
    """Orders whose ids contain CSV metacharacters and a formula prefix,
    inflated by the naive join so they land in affected_orders.csv."""
    response = client.post(
        "/api/runs",
        files={
            "orders": (
                "o.csv",
                build_csv([["order_id"], ['A,1'], ["=cmd()"]]),
                "text/csv",
            ),
            "items": (
                "i.csv",
                build_csv(
                    [["order_id", "item_id"], ["A,1", "1"], ["A,1", "2"],
                     ["=cmd()", "1"], ["=cmd()", "2"]]
                ),
                "text/csv",
            ),
            "payments": (
                "p.csv",
                build_csv(
                    [["order_id", "payment_id", "amount"], ["A,1", "1", "10.00"],
                     ["=cmd()", "1", "5.00"]]
                ),
                "text/csv",
            ),
        },
    )
    assert response.status_code == 201, response.text
    run_id = response.json()["run_id"]
    compare(client, run_id, ["group_children"])
    bundle = open_zip(export(client, run_id, "group_children"))
    return bundle.read("affected_orders.csv")


def test_affected_orders_csv_survives_commas_quotes_and_formulas(client):
    raw = hostile_run(client)
    rows = list(csv_mod.reader(io.StringIO(raw.decode("utf-8"), newline="")))
    assert rows[0] == [
        "order_id",
        "items",
        "payments",
        "source_cents",
        "original_report_cents",
        "repaired_report_cents",
    ]
    by_id = {row[0]: row for row in rows[1:]}
    assert len(by_id) == 2
    assert "A,1" in by_id  # comma id kept as ONE field
    assert by_id["A,1"][1:4] == ["2", "1", "1000"]
    # Formula prefix neutralized for spreadsheets, still one field.
    assert "'=cmd()" in by_id
    assert by_id["'=cmd()"][3] == "500"


def test_affected_orders_csv_keeps_leading_zeros_and_unicode(client):
    response = client.post(
        "/api/runs",
        files={
            "orders": ("o.csv", build_csv([["order_id"], ["00042"], ["€-ordér"]]), "text/csv"),
            "items": (
                "i.csv",
                build_csv(
                    [["order_id", "item_id"], ["00042", "1"], ["00042", "2"],
                     ["€-ordér", "1"], ["€-ordér", "2"]]
                ),
                "text/csv",
            ),
            "payments": (
                "p.csv",
                build_csv(
                    [["order_id", "payment_id", "amount"], ["00042", "1", "10.00"],
                     ["€-ordér", "1", "5.00"]]
                ),
                "text/csv",
            ),
        },
    )
    assert response.status_code == 201, response.text
    run_id = response.json()["run_id"]
    compare(client, run_id, ["group_children"])
    bundle = open_zip(export(client, run_id, "group_children"))
    raw = bundle.read("affected_orders.csv")
    rows = list(csv_mod.reader(io.StringIO(raw.decode("utf-8"), newline="")))
    ids = [row[0] for row in rows[1:]]
    assert "00042" in ids  # leading zeros survive as text
    assert "€-ordér" in ids
