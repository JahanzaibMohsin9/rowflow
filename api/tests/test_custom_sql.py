"""Upgrade 2: sandboxed "Test custom SQL" against the independent reference.

basic fixture (source cents): 00042 47,878 (two equal payments, two items),
A-103 8,900 (three items), B-7 9,990, C-9 3,600 (no items), D-1 NULL (no
payments). Total 70,368.
"""

from __future__ import annotations

import pytest
from conftest import post_run

from rowflow import custom_sql, main
from rowflow.errors import InvalidInput

GROUPED_OK = """WITH pay AS (
  SELECT order_id, SUM(cents) AS paid_cents, COUNT(*) AS payment_count
  FROM payments GROUP BY order_id),
it AS (SELECT order_id, COUNT(*) AS item_count FROM items GROUP BY order_id)
SELECT o.order_id, pay.paid_cents, COALESCE(it.item_count, 0) AS item_count,
       COALESCE(pay.payment_count, 0) AS payment_count
FROM orders o
LEFT JOIN it ON it.order_id = o.order_id
LEFT JOIN pay ON pay.order_id = o.order_id"""


def run_id(client, prefix="basic"):
    response = post_run(client, prefix)
    assert response.status_code == 201, response.text
    return response.json()["run_id"]


def check(client, rid, sql):
    return client.post(f"/api/runs/{rid}/check-sql", json={"sql": sql})


def failed(body):
    return {c["name"]: c for c in body["checks"] if not c["passed"]}


def preset(key):
    return next(p["sql"] for p in custom_sql.PRESETS if p["key"] == key)


# ---------------------------------------------------------------- verdicts


def test_correct_grouped_query_passes(client):
    body = check(client, run_id(client), GROUPED_OK).json()
    assert body["passed"] is True
    assert body["mismatch_total"] == 0
    assert body["totals"] == {
        "source_cents": 70368,
        "reported_cents": 70368,
        "difference_cents": 0,
    }
    assert {c["name"] for c in body["checks"]} == {
        "order_set",
        "one_row_per_order",
        "amount_per_order",
        "item_count",
        "payment_count",
        "global_cents",
    }


def test_two_column_query_is_enough(client):
    body = check(
        client,
        run_id(client),
        "SELECT o.order_id, (SELECT SUM(cents) FROM payments p WHERE p.order_id = o.order_id)"
        " AS paid_cents FROM orders o",
    ).json()
    assert body["passed"] is True
    assert {c["name"] for c in body["checks"]} == {
        "order_set",
        "one_row_per_order",
        "amount_per_order",
        "global_cents",
    }


def test_preset_inner_join_drops_the_order_without_items(client):
    body = check(client, run_id(client), preset("inner_join")).json()
    assert body["passed"] is False
    assert failed(body)["order_set"]["sample_ids"] == ["C-9"]
    assert body["totals"]["difference_cents"] == -3600
    assert body["mismatches"] == [
        {
            "order_id": "C-9",
            "order_key": body["mismatches"][0]["order_key"],
            "result_rows": 0,
            "contributions": [],
            "source_cents": 3600,
            "reported_cents": None,
            "difference_cents": None,
            "reason": "order missing from the result",
        }
    ]


def test_preset_coalesce_zero_hides_the_unpaid_order(client):
    body = check(client, run_id(client), preset("coalesce_zero")).json()
    assert set(failed(body)) == {"amount_per_order"}  # grand total still matches
    assert body["totals"]["difference_cents"] == 0
    assert body["mismatches"][0]["order_id"] == "D-1"
    assert body["mismatches"][0]["reported_cents"] == 0
    assert body["mismatches"][0]["source_cents"] is None
    assert "must be NULL" in body["mismatches"][0]["reason"]


def test_preset_sum_distinct_drops_an_equal_payment(client):
    body = check(client, run_id(client), preset("sum_distinct")).json()
    assert set(failed(body)) == {"amount_per_order", "global_cents"}
    assert body["totals"]["difference_cents"] == -23939
    assert body["mismatches"] == [
        {
            "order_id": "00042",
            "order_key": body["mismatches"][0]["order_key"],
            "result_rows": 1,
            "contributions": [],
            "source_cents": 47878,
            "reported_cents": 23939,
            "difference_cents": -23939,
            "reason": "payment total differs from the source records",
        }
    ]


def test_preset_ungrouped_cte_fans_out_while_counts_look_right(client):
    body = check(client, run_id(client), preset("ungrouped_cte")).json()
    assert set(failed(body)) == {"amount_per_order", "global_cents"}
    assert body["totals"]["difference_cents"] == 47878 + 17800
    # Largest drift first.
    assert [m["order_id"] for m in body["mismatches"]] == ["00042", "A-103"]
    assert body["mismatches"][0]["difference_cents"] == 47878


def test_duplicate_rows_are_named(client):
    body = check(
        client,
        run_id(client),
        f"SELECT * FROM ({GROUPED_OK}) UNION ALL SELECT * FROM ({GROUPED_OK}) WHERE order_id = 'B-7'",
    ).json()
    assert failed(body)["one_row_per_order"]["sample_ids"] == ["B-7"]


def test_presets_are_served_and_all_fail_on_the_benchmark(client):
    presets = client.get("/api/sql-presets").json()
    assert [p["key"] for p in presets] == [
        "inner_join",
        "coalesce_zero",
        "sum_distinct",
        "ungrouped_cte",
        "group_by_payment_id",
    ]
    rid = client.post("/api/runs/demo-benchmark").json()["run_id"]
    for p in presets:
        body = check(client, rid, p["sql"]).json()
        assert body["passed"] is False, p["key"]
        assert body["mismatch_total"] > 0
        assert len(body["mismatches"]) <= custom_sql.MISMATCH_LIST
    assert check(client, rid, GROUPED_OK).json()["passed"] is True


def test_split_payments_keep_their_sum_and_exact_trace_when_sorted(client):
    run = client.post("/api/runs/demo-benchmark").json()
    assert run["benchmark"]
    rid = run["run_id"]
    sql = preset("group_by_payment_id")
    asc = check(client, rid, sql + " ORDER BY paid_cents ASC").json()
    desc = check(client, rid, sql + " ORDER BY paid_cents DESC").json()
    assert asc["rows_returned"] == 2515
    assert asc["totals"]["difference_cents"] == 0
    assert asc["mismatch_total"] == 436
    assert set(failed(asc)) == {"one_row_per_order"}
    assert asc["mismatches"] == desc["mismatches"]
    for m in asc["mismatches"]:
        assert m["result_rows"] == len(m["contributions"]) > 1
        assert sum(m["contributions"]) == m["reported_cents"] == m["source_cents"]
    sample = asc["mismatches"][0]
    trace = client.get(f"/api/runs/{rid}/orders/{sample['order_key']}").json()
    assert trace["order_id"] == sample["order_id"]


def test_null_duplicates_stay_null_and_evidence_is_bounded(client):
    rid = run_id(client)
    sql = f"SELECT * FROM ({GROUPED_OK})" + (
        " UNION ALL SELECT 'D-1', NULL, 1, 0" * 5
    )
    body = check(client, rid, sql).json()
    assert not body["passed"]
    m = body["mismatches"][0]
    assert m["result_rows"] == 6
    assert m["contributions"] == [None] * 4
    assert m["reported_cents"] is None and m["difference_cents"] is None


# ---------------------------------------------------------------- sandbox


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO orders VALUES ('X')",
        "UPDATE payments SET cents = 0",
        "DELETE FROM payments",
        "DROP TABLE orders",
        "CREATE TABLE t AS SELECT 1",
        "ALTER TABLE orders ADD COLUMN x INT",
        "COPY orders TO 'out.csv'",
        "ATTACH 'x.db'",
        "PRAGMA database_list",
        "CALL pragma_version()",
        "SET threads = 1",
        "INSTALL httpfs",
        "LOAD httpfs",
        "SELECT 1; DROP TABLE orders",
        "SELECT order_id, 1 AS paid_cents FROM orders; SELECT 1",
        "WITH x AS (DELETE FROM payments RETURNING *) SELECT * FROM x",
        "SELECT * FROM read_csv('C:/Windows/win.ini')",
        "SELECT * FROM query('SELECT 1')",
        "SELECT getenv('PATH')",
        "SELECT * FROM glob('*')",
        "EXPLAIN SELECT 1",
        "",
        "   ",
    ],
)
def test_non_select_and_dangerous_queries_are_refused(client, sql):
    rid = run_id(client)
    response = check(client, rid, sql)
    assert response.status_code == 422, (sql, response.text)
    assert response.json()["detail"]["error"] == "invalid_input"
    # Tables untouched.
    assert check(client, rid, GROUPED_OK).json()["passed"] is True


def test_keywords_inside_literals_and_comments_are_fine(client):
    body = check(
        client,
        run_id(client),
        "-- DROP TABLE orders; this is only a comment\n"
        "SELECT o.order_id, 'delete; drop' AS note, /* update */ p.paid_cents\n"
        "FROM orders o LEFT JOIN (SELECT order_id, SUM(cents) AS paid_cents\n"
        "  FROM payments GROUP BY order_id) p ON p.order_id = o.order_id;",
    )
    assert body.status_code == 200, body.text
    assert body.json()["passed"] is True


def test_missing_columns_and_non_integer_cents_are_explained(client):
    rid = run_id(client)
    missing = check(client, rid, "SELECT order_id FROM orders")
    assert missing.status_code == 422
    assert missing.json()["detail"]["fields"] == ["paid_cents"]
    fractional = check(client, rid, "SELECT order_id, 1.5 AS paid_cents FROM orders")
    assert fractional.status_code == 422
    assert "CAST" in fractional.json()["detail"]["message"]
    syntax = check(client, rid, "SELECT FROM WHERE")
    assert syntax.status_code == 422


def test_slow_query_is_interrupted(client, monkeypatch):
    monkeypatch.setattr(custom_sql, "TIMEOUT_S", 0.2)
    rid = run_id(client)
    response = check(
        client,
        rid,
        "SELECT 'x' AS order_id, COUNT(*) AS paid_cents"
        " FROM range(100000000) a, range(1000) b",
    )
    assert response.status_code == 422
    assert "time limit" in response.json()["detail"]["message"]
    # The run is still usable afterwards.
    assert check(client, rid, GROUPED_OK).json()["passed"] is True


def test_row_cap(client, monkeypatch):
    monkeypatch.setattr(custom_sql, "ROW_CAP", 3)
    response = check(client, run_id(client), GROUPED_OK)
    assert response.status_code == 422
    assert "more than 3 rows" in response.json()["detail"]["message"]


def test_rollback_is_a_backstop_even_if_a_mutation_reached_execution(client):
    rid = run_id(client)
    run = main.store.get(rid)
    # Bypass validate_sql on purpose: execution itself must not persist.
    custom_sql._execute(run, "DELETE FROM payments")
    assert run.db.execute("SELECT COUNT(*) FROM payments").fetchone() == (6,)


def test_validate_rejects_oversized_sql():
    with pytest.raises(InvalidInput):
        custom_sql.validate_sql("SELECT 1 " + " " * custom_sql.MAX_SQL_CHARS)


def test_blocked_and_unknown_runs(client):
    blocked = check(client, run_id(client, "orphan"), GROUPED_OK)
    assert blocked.status_code == 409
    assert check(client, "nope", GROUPED_OK).status_code == 404


def test_custom_sql_does_not_touch_strategy_results(client):
    rid = run_id(client)
    run = main.store.get(rid)
    before = dict(run.results)
    check(client, rid, preset("sum_distinct"))
    assert run.results == before

def test_ambiguous_amount_aliases_cannot_pass(client):
    sql = "SELECT order_id, 0 AS PAID_CENTS, SUM(cents) AS paid_cents FROM payments GROUP BY 1"
    response = check(client, run_id(client), sql)
    assert response.status_code == 422
    assert "unique alias" in response.text
