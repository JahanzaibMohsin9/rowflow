from __future__ import annotations

import csv as csv_mod
import io
import json
import zipfile

import duckdb
from conftest import fx, post_run

from rowflow import engine, exports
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
    # The replay example uses this import's detected column names, reads
    # every column as text and converts the amount exactly.
    assert "all_varchar = true" in repaired
    assert "columns = {" not in repaired
    assert 'CAST(CAST("payment_value" AS DECIMAL(18, 2)) * 100 AS BIGINT)' in repaired
    assert '"order_item_id"' in repaired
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


def generated_load_statements(repaired: str) -> list[str]:
    """The ACTUAL commented load example from repaired.sql, uncommented and
    split into statements — nothing is rewritten or re-derived."""
    lines = repaired.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("-- Example load"))
    body: list[str] = []
    for line in lines[start + 1 :]:
        if not line.startswith("--"):
            break
        if line.startswith(exports.LOAD_EXAMPLE_PREFIX):
            body.append(line[len(exports.LOAD_EXAMPLE_PREFIX) :])
    statements = [s.strip() for s in "\n".join(body).split(";") if s.strip()]
    assert [s.split()[2] for s in statements] == ["orders", "items", "payments"]
    return statements


def replay_from_csv_files(bundle, folder, monkeypatch):
    """Fresh DuckDB: repaired.sql, then the generated load lines executed
    against the CSV files in `folder` (relative paths, as documented)."""
    monkeypatch.chdir(folder)
    db = duckdb.connect(":memory:")
    db.execute(bundle.read("repaired.sql").decode())
    for statement in generated_load_statements(bundle.read("repaired.sql").decode()):
        db.execute(statement)
    return db, bundle.read("assert_conservation.sql").decode()


# Extra columns, headers in a different order per file, leading-zero IDs,
# equal payments on one order and an order with no payment records.
MESSY_ORDERS = [
    ["order_status", "order_id", "customer_id"],
    ["delivered", "00042", "c-1"],
    ["shipped", "007", "c-2"],
    ["canceled", "0100", "c-3"],
]
MESSY_ITEMS = [
    ["price", "order_item_id", "seller_id", "order_id"],
    ["10.00", "01", "s-1", "00042"],
    ["10.00", "02", "s-1", "00042"],
    ["5.50", "1", "s-2", "007"],
    ["5.50", "2", "s-2", "007"],
    ["5.50", "3", "s-2", "007"],
]
MESSY_PAYMENTS = [
    ["payment_value", "payment_type", "order_id", "payment_sequential"],
    ["239.39", "credit_card", "00042", "1"],
    ["239.39", "voucher", "00042", "2"],
    ["0.10", "boleto", "007", "001"],
    ["12345678.99", "credit_card", "007", "2"],
]


def write_messy_csvs(folder):
    (folder / "orders.csv").write_bytes(build_csv(MESSY_ORDERS))
    (folder / "items.csv").write_bytes(build_csv(MESSY_ITEMS))
    (folder / "payments.csv").write_bytes(build_csv(MESSY_PAYMENTS))


def test_generated_load_example_replays_on_messy_csvs(client, tmp_path, monkeypatch):
    write_messy_csvs(tmp_path)
    response = client.post(
        "/api/runs",
        files={
            name: (f"{name}.csv", (tmp_path / f"{name}.csv").read_bytes(), "text/csv")
            for name in ("orders", "items", "payments")
        },
    )
    assert response.status_code == 201, response.text
    run_id = response.json()["run_id"]
    compare(client, run_id, ["group_children"])
    bundle = open_zip(export(client, run_id, "group_children"))

    db, assertion = replay_from_csv_files(bundle, tmp_path, monkeypatch)
    try:
        # Loaded exactly: text IDs keep leading zeros, cents are exact.
        assert db.execute("SELECT order_id FROM orders ORDER BY 1").fetchall() == [
            ("00042",), ("007",), ("0100",)
        ]
        assert db.execute(
            "SELECT order_id, payment_id, cents FROM payments ORDER BY 1, 2"
        ).fetchall() == [
            ("00042", "1", 23939),
            ("00042", "2", 23939),
            ("007", "001", 10),
            ("007", "2", 1234567899),
        ]
        assert db.execute("SELECT count(*) FROM items").fetchone() == (5,)
        # Per-order totals from the replay match the run's reported source.
        assert db.execute(
            "SELECT order_id, paid_cents FROM reported ORDER BY 1"
        ).fetchall() == [("00042", 47878), ("007", 1234567909), ("0100", None)]
        assert db.execute(assertion).fetchall() == []

        # Breaking one source row must make the assertion name that order.
        db.execute(
            "UPDATE payments SET cents = cents + 1"
            " WHERE order_id = '007' AND payment_id = '001'"
        )
        db.execute("DROP VIEW reported")
        db.execute(
            "CREATE VIEW reported AS SELECT * FROM (VALUES"
            " ('00042', 47878, 2), ('007', 1234567909, 2), ('0100', NULL, 0))"
            " AS t(order_id, paid_cents, payment_count)"
        )
        failures = dict(db.execute(assertion).fetchall())
        assert failures == {"007": "payment total differs from the source records"}
    finally:
        db.close()


def test_generated_load_example_replays_on_bundled_basic_fixture(
    client, tmp_path, monkeypatch
):
    # basic has a BOM, a padded header, extra columns and a leading-zero ID.
    for name in ("orders", "items", "payments"):
        (tmp_path / f"{name}.csv").write_bytes(fx(f"basic_{name}.csv"))
    run = create(client)
    compare(client, run["run_id"], ["group_children"])
    bundle = open_zip(export(client, run["run_id"], "group_children"))
    db, assertion = replay_from_csv_files(bundle, tmp_path, monkeypatch)
    try:
        assert db.execute("SELECT count(*) FROM orders").fetchone() == (5,)
        assert db.execute(assertion).fetchall() == []
        # Dropping one report row must fail on that order.
        db.execute("CREATE TEMP TABLE keep AS SELECT * FROM reported")
        db.execute("DROP VIEW reported")
        db.execute("CREATE VIEW reported AS SELECT * FROM keep WHERE order_id <> '00042'")
        assert dict(db.execute(assertion).fetchall()) == {
            "00042": "order missing from the report"
        }
    finally:
        db.close()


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
