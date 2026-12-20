"""Stage 1: general SQL verification (key-by-key against the pre-join
oracle), the general API routes and the verified export bundle."""

from __future__ import annotations

import io
import json
import zipfile

import duckdb
import pytest
from test_general_oracle import TINY_CONTRACT, TINY_FILES

from rowflow import engine, main, settings

TINY_FILES_2 = {
    "accounts.csv": TINY_FILES["accounts.csv"],
    "invoices.csv": TINY_FILES["invoices.csv"],
}
TINY_ONE_METRIC = {
    "grain_table": "accounts",
    "grain_key": "account_id",
    "metrics": [TINY_CONTRACT["metrics"][0]],
    "passthrough_cols": ["tier"],
}

GOOD = """WITH inv AS (
  SELECT account_id, SUM(CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS v
  FROM invoices WHERE status = 'paid' GROUP BY account_id
),
cr AS (
  SELECT account_id, SUM(CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS v
  FROM credits GROUP BY account_id
)
SELECT a.account_id, a.tier, a.region, inv.v AS paid_invoice_cents, cr.v AS credit_cents
FROM accounts a
LEFT JOIN inv ON inv.account_id = a.account_id
LEFT JOIN cr ON cr.account_id = a.account_id"""

GOOD_ONE_METRIC = """WITH inv AS (
  SELECT account_id, SUM(CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS v
  FROM invoices WHERE status = 'paid' GROUP BY account_id
)
SELECT a.account_id, a.tier, inv.v AS paid_invoice_cents
FROM accounts a LEFT JOIN inv ON inv.account_id = a.account_id"""

BROKEN_COALESCE = """WITH inv AS (
  SELECT account_id, SUM(CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS v
  FROM invoices WHERE status = 'paid' GROUP BY account_id
),
cr AS (
  SELECT account_id, SUM(CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS v
  FROM credits GROUP BY account_id
)
SELECT a.account_id, a.tier, a.region,
       COALESCE(inv.v, 0) AS paid_invoice_cents, COALESCE(cr.v, 0) AS credit_cents
FROM accounts a
LEFT JOIN inv ON inv.account_id = a.account_id
LEFT JOIN cr ON cr.account_id = a.account_id"""


@pytest.fixture(autouse=True)
def clean_general():
    main.general_store.clear()
    main.race_limiter.reset()
    yield
    main.general_store.clear()
    main.race_limiter.reset()
    settings.configure(False)


def upload_files(files: dict[str, bytes]):
    return [("files", (name, content, "text/csv")) for name, content in files.items()]


def create_tiny(client, files=None, contract=None):
    response = client.post(
        "/api/general/runs",
        files=upload_files(files or TINY_FILES),
        data={"contract": json.dumps(contract or TINY_CONTRACT)},
    )
    assert response.status_code == 201, response.text
    return response.json()


def check(client, run_id, sql):
    return client.post(f"/api/general/runs/{run_id}/check-sql", json={"sql": sql})


def failed(body):
    return {c["name"]: c for c in body["checks"] if not c["passed"]}


# --------------------------------------------------------------- routes


def test_arbitrary_upload_creates_a_run_with_oracle_summary(client):
    body = create_tiny(client)
    assert body["contract"]["grain_table"] == "accounts"
    assert {t["name"]: t["rows"] for t in body["tables"]} == {
        "accounts": 3, "invoices": 4, "credits": 3
    }
    assert body["oracle"]["keys"] == 3
    assert body["oracle"]["global_totals"] == {
        "paid_invoice_cents": 2550, "credit_cents": 150
    }


def test_two_table_upload_and_file_count_validation(client):
    body = create_tiny(client, files=TINY_FILES_2, contract=TINY_ONE_METRIC)
    assert len(body["tables"]) == 2
    one = client.post(
        "/api/general/runs",
        files=upload_files({"accounts.csv": TINY_FILES["accounts.csv"]}),
        data={"contract": json.dumps(TINY_ONE_METRIC)},
    )
    assert one.status_code == 422
    five = {f"t{i}.csv": b"a\n1\n" for i in range(5)}
    many = client.post(
        "/api/general/runs", files=upload_files(five), data={"contract": "{}"}
    )
    assert many.status_code == 422


def test_presets_metadata_and_preset_runs(client):
    presets = client.get("/api/general/presets").json()
    assert [d["key"] for d in presets] == ["saas_arr", "ad_roas", "health_claims"]
    assert all(len(d["presets"]) == 3 for d in presets)
    assert all("files" not in d for d in presets)  # metadata only

    run = client.post("/api/general/runs/preset/saas_arr")
    assert run.status_code == 201, run.text
    body = run.json()
    assert body["preset"] == "saas_arr"
    assert body["oracle"]["keys"] == 600
    assert len(body["presets"]) == 3
    assert client.post("/api/general/runs/preset/nope").status_code == 422


def test_public_demo_limits_apply_to_general_uploads(client):
    settings.configure(True)
    big = b"a\n" + b"x" * (2 * 1024 * 1024)
    response = client.post(
        "/api/general/runs",
        files=upload_files({"accounts.csv": big, "invoices.csv": b"a\n1\n"}),
        data={"contract": "{}"},
    )
    assert response.status_code == 413
    assert "2 MiB" in response.json()["detail"]["message"]


# --------------------------------------------------------------- checks


def test_correct_query_passes_every_check(client):
    run = create_tiny(client)
    body = check(client, run["run_id"], GOOD).json()
    assert body["passed"] is True and body["mismatch_total"] == 0
    assert [c["name"] for c in body["checks"]] == [
        "key_set",
        "one_row_per_key",
        "metric_per_key:paid_invoice_cents",
        "metric_per_key:credit_cents",
        "passthrough_columns",
        "global_total:paid_invoice_cents",
        "global_total:credit_cents",
    ]
    assert body["totals"]["paid_invoice_cents"] == {
        "expected": 2550, "reported": 2550, "difference": 0
    }


def test_inner_join_drop_is_caught_by_key_set(client):
    run = create_tiny(client)
    sql = """SELECT a.account_id, a.tier, a.region, i.v AS paid_invoice_cents, 0 AS credit_cents
FROM accounts a JOIN (SELECT account_id, SUM(CAST(amount_usd AS DECIMAL(18,2))*100) AS v
  FROM invoices WHERE status = 'paid' GROUP BY account_id) i ON i.account_id = a.account_id"""
    body = check(client, run["run_id"], sql).json()
    assert "003" in failed(body)["key_set"]["sample_ids"]
    by_key = {m["grain_key"]: m for m in body["mismatches"]}
    assert by_key["003"]["reason"] == "grain key missing from the result"
    assert by_key["003"]["result_rows"] == 0


def test_coalesce_zero_fails_metric_but_not_the_grand_total(client):
    run = create_tiny(client)
    body = check(client, run["run_id"], BROKEN_COALESCE).json()
    assert set(failed(body)) == {"metric_per_key:paid_invoice_cents", "metric_per_key:credit_cents"}
    assert body["totals"]["paid_invoice_cents"]["difference"] == 0
    assert body["totals"]["credit_cents"]["difference"] == 0
    assert body["mismatches"][0]["grain_key"] == "003"
    assert body["mismatches"][0]["metrics"]["paid_invoice_cents"] == {
        "expected": None, "got": 0, "difference": None
    }
    assert "must be NULL" in body["mismatches"][0]["reason"]


def test_sum_distinct_equal_amounts_are_caught(client):
    run = create_tiny(client)
    sql = """WITH inv AS (
  SELECT account_id, SUM(CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS v
  FROM invoices WHERE status = 'paid' GROUP BY account_id
),
cr AS (
  SELECT account_id, SUM(DISTINCT CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS v
  FROM credits GROUP BY account_id
)
SELECT a.account_id, a.tier, a.region, inv.v AS paid_invoice_cents, cr.v AS credit_cents
FROM accounts a
LEFT JOIN inv ON inv.account_id = a.account_id
LEFT JOIN cr ON cr.account_id = a.account_id"""
    body = check(client, run["run_id"], sql).json()
    assert failed(body)["metric_per_key:credit_cents"]["sample_ids"] == ["001"]
    assert body["totals"]["credit_cents"] == {
        "expected": 150, "reported": 50, "difference": -100
    }


def test_direct_join_fanout_inflates_both_metrics(client):
    run = create_tiny(client)
    sql = """SELECT a.account_id, a.tier, a.region,
       SUM(CASE WHEN i.status = 'paid' THEN CAST(i.amount_usd AS DECIMAL(18,2))*100 END)
         AS paid_invoice_cents,
       SUM(CAST(c.amount_usd AS DECIMAL(18,2))*100) AS credit_cents
FROM accounts a
LEFT JOIN invoices i ON i.account_id = a.account_id
LEFT JOIN credits c ON c.account_id = a.account_id
GROUP BY a.account_id, a.tier, a.region"""
    body = check(client, run["run_id"], sql).json()
    assert body["passed"] is False
    assert body["totals"]["paid_invoice_cents"]["difference"] > 0
    assert body["totals"]["credit_cents"]["difference"] > 0


def test_passthrough_swap_fails_only_the_passthrough_check(client):
    run = create_tiny(client)
    sql = GOOD.replace("a.tier, a.region", "a.region AS tier, a.tier AS region")
    body = check(client, run["run_id"], sql).json()
    assert set(failed(body)) == {"passthrough_columns"}
    assert failed(body)["passthrough_columns"]["mismatch_count"] == 3
    assert "passthrough column tier" in body["mismatches"][0]["reason"]


def test_duplicate_rows_and_wrong_values_are_caught(client):
    run = create_tiny(client)
    dup = f"SELECT * FROM ({GOOD}) UNION ALL SELECT * FROM ({GOOD}) WHERE account_id = '002'"
    body = check(client, run["run_id"], dup).json()
    assert failed(body)["one_row_per_key"]["sample_ids"] == ["002"]
    wrong = check(
        client, run["run_id"],
        "SELECT account_id, tier, region, 1 AS paid_invoice_cents, 2 AS credit_cents FROM accounts",
    ).json()
    assert {"metric_per_key:paid_invoice_cents", "metric_per_key:credit_cents"} <= set(failed(wrong))


def test_missing_columns_are_explained(client):
    run = create_tiny(client)
    response = check(client, run["run_id"], "SELECT account_id, tier FROM accounts")
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert set(detail["fields"]) == {"paid_invoice_cents", "credit_cents", "region"}


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE accounts",
        "DELETE FROM invoices",
        "SELECT 1; DROP TABLE accounts",
        "SELECT * FROM read_csv('x.csv')",
        "CREATE TABLE t AS SELECT 1",
        "COPY accounts TO 'out.csv'",
        "SELECT * FROM query('SELECT 1')",
        "",
    ],
)
def test_unsafe_sql_is_refused_and_tables_survive(client, sql):
    run = create_tiny(client)
    response = check(client, run["run_id"], sql)
    assert response.status_code == 422
    # The run is intact and still verifies the good query.
    assert check(client, run["run_id"], GOOD).json()["passed"] is True


# --------------------------------------------------------------- export


def open_zip(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    return zipfile.ZipFile(io.BytesIO(response.content))


def test_export_requires_a_verified_query(client):
    run = create_tiny(client)
    early = client.get(f"/api/general/runs/{run['run_id']}/export")
    assert early.status_code == 409
    assert early.json()["detail"]["reason"] == "not_verified"
    check(client, run["run_id"], BROKEN_COALESCE)
    failing = client.get(f"/api/general/runs/{run['run_id']}/export", params={"sql": BROKEN_COALESCE})
    assert failing.status_code == 409
    assert failing.json()["detail"]["reason"] == "checks_failed"
    assert client.get("/api/general/runs/nope/export").status_code == 404


def test_post_export_rechecks_exact_sql_without_query_string(client):
    run = create_tiny(client)
    path = f"/api/general/runs/{run['run_id']}/export"
    sql = GOOD + "\n-- example comment"
    bundle = open_zip(client.post(path, json={"sql": sql}))
    assert json.loads(bundle.read("reconciliation_report.json"))["sql"] == sql
    assert client.post(path, json={"sql": BROKEN_COALESCE}).status_code == 409


def test_export_bundle_replays_and_catches_breaks(client):
    run = create_tiny(client)
    assert check(client, run["run_id"], GOOD).json()["passed"] is True
    bundle = open_zip(client.get(f"/api/general/runs/{run['run_id']}/export"))
    assert set(bundle.namelist()) == {
        "repaired.sql", "assert_conservation.sql", "reconciliation_report.json"
    }
    repaired = bundle.read("repaired.sql").decode()
    assertion = bundle.read("assert_conservation.sql").decode()
    report = json.loads(bundle.read("reconciliation_report.json"))
    assert report["kind"] == "general_conservation"
    assert report["contract"]["grain_key"] == "account_id"
    assert report["totals"]["credit_cents"]["difference"] == 0
    assert "CREATE VIEW reported AS" in repaired
    assert "read_csv('accounts.csv', header = true, all_varchar = true)" in repaired
    assert "SUM(CAST(CAST(\"amount_usd\" AS DECIMAL(32, 13)) * 100 AS BIGINT))" in assertion
    assert "WHERE \"status\" = 'paid'" in assertion

    # Replay in a fresh DuckDB: DDL + view from repaired.sql, raw rows from the run.
    stored = main.general_store.get(run["run_id"])
    db = duckdb.connect(":memory:")
    try:
        db.execute(repaired)
        for name, table in stored.tables.items():
            engine._insert_rows(db, '"' + name + '"', list(table.rows))
        assert db.execute(assertion).fetchall() == []

        # Break one metric by one cent in a frozen copy of the report.
        db.execute("CREATE TEMP TABLE keep AS SELECT * FROM reported")
        db.execute("DROP VIEW reported")
        db.execute(
            "CREATE VIEW reported AS SELECT * REPLACE (paid_invoice_cents + 1"
            " AS paid_invoice_cents) FROM keep"
        )
        failures = dict(db.execute(assertion).fetchall())
        assert set(failures) == {"001", "002"}
        assert failures["001"] == "paid_invoice_cents differs from the source records"

        # Break a passthrough column: every key is named.
        db.execute("DROP VIEW reported")
        db.execute("CREATE VIEW reported AS SELECT * REPLACE ('XX' AS tier) FROM keep")
        failures = dict(db.execute(assertion).fetchall())
        assert set(failures) == {"001", "002", "003"}
        assert all("passthrough column tier" in v for v in failures.values())
    finally:
        db.close()


def test_export_with_explicit_sql_param(client):
    run = create_tiny(client)
    response = client.get(
        f"/api/general/runs/{run['run_id']}/export", params={"sql": GOOD}
    )
    assert response.status_code == 200
    assert "reconciliation_report.json" in open_zip(response).namelist()


def test_general_delete_route(client):
    run = create_tiny(client)
    assert client.delete(f"/api/general/runs/{run['run_id']}").status_code == 204
    assert check(client, run["run_id"], GOOD).status_code == 404
