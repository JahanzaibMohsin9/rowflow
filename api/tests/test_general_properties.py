"""Adversarial property / mutation tests for the any-table vertical.

Randomised multi-table datasets (fixed seeds) with leading-zero keys,
SQL-metacharacter keys (apostrophes, double quotes, commas, semicolons),
negative credits, zero amounts vs NULL, three-hop fan-out and empty fact
tables. For every dataset:

1. the pre-join Python oracle, a canonical verified SQL and the exported
   assert_conservation.sql agree exactly;
2. every planted mutation (+1 unit, NULL -> 0, duplicate key row, dropped
   key) is caught by the exported assertion in a fresh DuckDB;
3. a 20,000-row run verifies in well under a second with bounded memory.
"""

from __future__ import annotations

import csv
import io
import random
import time
import tracemalloc
import zipfile

import duckdb
import pytest

from rowflow import engine, general_runs, general_sql
from rowflow.general_oracle import build_oracle, ingest_and_build

SPECIAL_KEYS = ["00001", "00042", "O'Brien", 'He said "hi"', "a,b", "x;y", "mixed-Case"]


def _csv(rows: list[list[str]]) -> bytes:
    buffer = io.StringIO(newline="")
    csv.writer(buffer, lineterminator="\n").writerows(rows)
    return buffer.getvalue().encode("utf-8")


def _money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def make_dataset(seed: int, shape: str = "flat", empty: bool = False):
    """Deterministic random dataset + contract. shape 'flat' has two metrics
    (paid invoices filtered on status, credits with negatives/zeros) and a
    direct detail table; shape 'three_hop' chains accounts -> projects ->
    tasks with one metric on invoices."""
    rng = random.Random(seed)
    keys = list(SPECIAL_KEYS) + [f"{n:06d}" for n in range(1, 21)]
    accounts = [["account_id", "tier", "region"]]
    invoices = [["account_id", "invoice_id", "amount_usd", "status"]]
    credits = [["account_id", "credit_id", "amount_usd"]]
    seats = [["account_id", "seat_id"]]
    projects = [["account_id", "project_id"]]
    tasks = [["project_id", "task_id"]]

    for i, key in enumerate(keys):
        accounts.append([key, rng.choice(["gold", "silver", "bronze"]), rng.choice(["us", "eu", "apac"])])
        if empty:
            continue
        # The last key never has fact rows, so its metrics are always NULL.
        if i == len(keys) - 1:
            continue
        base = rng.randint(100, 50000)
        has_paid = False
        for j in range(1, rng.choice([1, 1, 2, 3]) + 1):
            amount = base if (j == 2 and i % 3 == 0) else rng.randint(100, 50000)
            if rng.random() < 0.10:
                amount = -amount  # negative adjustment
            if rng.random() < 0.08:
                amount = 0  # zero is a real value, not NULL
            status = rng.choice(["paid", "paid", "void"])
            has_paid = has_paid or status == "paid"
            invoices.append([key, f"I{i:02d}{j}", _money(amount), status])
        if i < len(SPECIAL_KEYS) and not has_paid:
            # every special key has a paid invoice, so a +1 mutation is visible
            invoices.append([key, f"I{i:02d}99", _money(base), "paid"])
        credit_base = rng.randint(50, 20000)
        for j in range(1, rng.choice([0, 1, 2]) + 1):
            amount = credit_base if (j == 2 and i % 4 == 0) else rng.randint(50, 20000)
            if rng.random() < 0.25:
                amount = -amount  # negative credit
            if rng.random() < 0.10:
                amount = 0
            credits.append([key, f"C{i:02d}{j}", _money(amount)])
        for j in range(1, rng.choice([0, 1, 2]) + 1):
            seats.append([key, f"S{i:02d}{j}"])
        for p in range(1, rng.choice([0, 1, 2]) + 1):
            pid = f"P{i:02d}{p}"
            projects.append([key, pid])
            for t in range(1, rng.choice([1, 1, 2]) + 1):
                tasks.append([pid, f"T{i:02d}{p}{t}"])

    if shape == "flat":
        files = {
            "accounts.csv": _csv(accounts),
            "invoices.csv": _csv(invoices),
            "credits.csv": _csv(credits),
            "seats.csv": _csv(seats),
        }
        contract = {
            "grain_table": "accounts",
            "grain_key": "account_id",
            "metrics": [
                {
                    "table": "invoices", "key_col": "account_id", "amount_col": "amount_usd",
                    "output_col": "paid_invoice_cents", "filter_col": "status",
                    "filter_value": "paid", "scale": 100,
                },
                {
                    "table": "credits", "key_col": "account_id", "amount_col": "amount_usd",
                    "output_col": "credit_cents", "scale": 100,
                },
            ],
            "passthrough_cols": ["tier", "region"],
            "detail_tables": ["seats"],
        }
    else:
        files = {
            "accounts.csv": _csv(accounts),
            "invoices.csv": _csv(invoices),
            "projects.csv": _csv(projects),
            "tasks.csv": _csv(tasks),
        }
        contract = {
            "grain_table": "accounts",
            "grain_key": "account_id",
            "metrics": [
                {
                    "table": "invoices", "key_col": "account_id", "amount_col": "amount_usd",
                    "output_col": "paid_invoice_cents", "filter_col": "status",
                    "filter_value": "paid", "scale": 100,
                },
            ],
            "passthrough_cols": ["tier"],
            "detail_tables": ["projects", "tasks"],
        }
    return files, contract


def canonical_sql(contract: dict) -> str:
    """A correct pre-aggregated query generated from any contract."""
    gk = _quote(contract["grain_key"])
    ctes = []
    joins = []
    select = [f"g.{gk} AS {gk}"] + [f"g.{_quote(c)}" for c in contract["passthrough_cols"]]
    for i, m in enumerate(contract["metrics"]):
        where = ""
        if m.get("filter_col"):
            fv = str(m["filter_value"]).replace("'", "''")
            where = f"\n  WHERE {_quote(m['filter_col'])} = '{fv}'"
        ctes.append(
            f"m{i} AS (\n  SELECT {_quote(m['key_col'])} AS k,\n"
            f"         CAST(SUM(CAST({_quote(m['amount_col'])} AS DECIMAL(18, 2))"
            f" * {m['scale']}) AS BIGINT) AS v\n"
            f"  FROM {_quote(m['table'])}{where}\n"
            f"  GROUP BY {_quote(m['key_col'])}\n)"
        )
        joins.append(f"LEFT JOIN m{i} ON m{i}.k = g.{gk}")
        select.append(f"m{i}.v AS {_quote(m['output_col'])}")
    return (
        "WITH " + ",\n".join(ctes) + "\n"
        f"SELECT {', '.join(select)}\nFROM {_quote(contract['grain_table'])} g\n"
        + "\n".join(joins)
    )


def fresh_replay(bundle: zipfile.ZipFile, run: general_runs.GeneralRun):
    """Execute the exported repaired.sql + raw rows in a fresh DuckDB and
    return (db, assertion SQL)."""
    repaired = bundle.read("repaired.sql").decode("utf-8")
    assertion = bundle.read("assert_conservation.sql").decode("utf-8")
    db = duckdb.connect(":memory:")
    db.execute(repaired)
    for name, table in run.tables.items():
        engine._insert_rows(db, _quote(name), list(table.rows))
    return db, assertion


def export_bundle(run, sql):
    _, blob = general_sql.build_general_export(run, sql)
    return zipfile.ZipFile(io.BytesIO(blob))


def mut_plus_one(db, assertion, grain_key, output_col, key):
    db.execute("CREATE TEMP TABLE keep AS SELECT * FROM reported")
    db.execute("DROP VIEW reported")
    db.execute(
        f"CREATE VIEW reported AS SELECT * REPLACE ("
        f" CASE WHEN {_quote(grain_key)} = {engine.sql_literal(key)}"
        f" THEN {_quote(output_col)} + 1 ELSE {_quote(output_col)} END"
        f" AS {_quote(output_col)}) FROM keep"
    )
    return db.execute(assertion).fetchall()


def mut_null_to_zero(db, assertion, output_col):
    db.execute("CREATE TEMP TABLE keep AS SELECT * FROM reported")
    db.execute("DROP VIEW reported")
    db.execute(
        f"CREATE VIEW reported AS SELECT * REPLACE ("
        f" COALESCE({_quote(output_col)}, 0) AS {_quote(output_col)}) FROM keep"
    )
    return db.execute(assertion).fetchall()


def mut_duplicate(db, assertion, key):
    db.execute("CREATE TEMP TABLE keep AS SELECT * FROM reported")
    db.execute("DROP VIEW reported")
    db.execute(
        "CREATE VIEW reported AS SELECT * FROM keep UNION ALL SELECT * FROM keep"
        f" WHERE {_quote('account_id')} = {engine.sql_literal(key)}"
    )
    return db.execute(assertion).fetchall()


def mut_drop(db, assertion, key):
    db.execute("CREATE TEMP TABLE keep AS SELECT * FROM reported")
    db.execute("DROP VIEW reported")
    db.execute(
        f"CREATE VIEW reported AS SELECT * FROM keep"
        f" WHERE {_quote('account_id')} <> {engine.sql_literal(key)}"
    )
    return db.execute(assertion).fetchall()


# ----------------------------------------------------------- parity properties


@pytest.mark.parametrize("shape", ["flat", "three_hop"])
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_oracle_sql_and_exported_assertion_agree(shape, seed):
    files, contract = make_dataset(seed, shape)
    run = general_runs.build_general_run(files, contract)
    try:
        sql = canonical_sql(contract)
        result = general_sql.check_general_sql(run, sql)
        assert result["passed"] is True, result["mismatches"][:2]
        assert result["mismatch_total"] == 0
        # Totals from the verified SQL equal the independent oracle.
        for out, expected in run.oracle.global_totals.items():
            assert int(result["totals"][out]["reported"]) == expected
            assert int(result["totals"][out]["expected"]) == expected
        # NULL is not zero: the last generated key ("000020") has no fact rows.
        assert run.oracle.metrics[contract["metrics"][0]["output_col"]]["000020"] is None

        bundle = export_bundle(run, sql)
        db, assertion = fresh_replay(bundle, run)
        try:
            assert db.execute(assertion).fetchall() == []
            for out, expected in run.oracle.global_totals.items():
                got = db.execute(f'SELECT SUM({_quote(out)}) FROM reported').fetchone()[0]
                assert int(got or 0) == expected
        finally:
            db.close()
    finally:
        run.close()


def test_metacharacter_and_leading_zero_keys_survive_every_stage():
    files, contract = make_dataset(7, "flat")
    ing = ingest_and_build(files, contract)
    oracle = build_oracle(ing.tables, ing.contract)
    for key in ("00001", "00042", "O'Brien", 'He said "hi"', "a,b", "x;y"):
        assert key in oracle.keys
    run = general_runs.build_general_run(files, contract)
    try:
        sql = canonical_sql(contract)
        assert general_sql.check_general_sql(run, sql)["passed"] is True
        bundle = export_bundle(run, sql)
        db, assertion = fresh_replay(bundle, run)
        try:
            keys = {r[0] for r in db.execute("SELECT account_id FROM accounts").fetchall()}
            assert {"00001", "O'Brien", 'He said "hi"', "a,b", "x;y"} <= keys
            assert db.execute(assertion).fetchall() == []
            # +1 on a metacharacter key: literal escaping must work.
            target = next(
                k for k in ("O'Brien", 'He said "hi"', "a,b", "x;y", "00042")
                if run.oracle.metrics["paid_invoice_cents"][k] is not None
            )
            rows = mut_plus_one(db, assertion, "account_id", "paid_invoice_cents", target)
            assert rows == [(target, "paid_invoice_cents differs from the source records")]
        finally:
            db.close()
    finally:
        run.close()


def test_empty_fact_tables_are_all_null_and_mutations_caught():
    files, contract = make_dataset(11, "flat", empty=True)
    run = general_runs.build_general_run(files, contract)
    try:
        assert all(v is None for v in run.oracle.metrics["paid_invoice_cents"].values())
        assert run.oracle.global_totals == {"paid_invoice_cents": 0, "credit_cents": 0}
        sql = canonical_sql(contract)
        assert general_sql.check_general_sql(run, sql)["passed"] is True
        bundle = export_bundle(run, sql)
        db, assertion = fresh_replay(bundle, run)
        try:
            assert db.execute(assertion).fetchall() == []
            rows = mut_null_to_zero(db, assertion, "paid_invoice_cents")
            # every key is named: NULL became 0
            assert len({r[0] for r in rows}) == len(run.oracle.keys)
            assert all("paid_invoice_cents differs" in r[1] for r in rows)
        finally:
            db.close()
    finally:
        run.close()


@pytest.mark.parametrize("shape", ["flat", "three_hop"])
@pytest.mark.parametrize("seed", [4, 5])
def test_every_planted_mutation_is_caught_by_the_exported_assertion(shape, seed):
    files, contract = make_dataset(seed, shape)
    run = general_runs.build_general_run(files, contract)
    try:
        sql = canonical_sql(contract)
        bundle = export_bundle(run, sql)
        out = contract["metrics"][0]["output_col"]
        null_keys = sorted(k for k, v in run.oracle.metrics[out].items() if v is None)
        assert null_keys, "dataset must contain a key with no matching fact rows"
        valued = sorted(k for k, v in run.oracle.metrics[out].items() if v is not None)
        target = valued[0]

        # +1 unit on one key
        db, assertion = fresh_replay(bundle, run)
        try:
            rows = mut_plus_one(db, assertion, "account_id", out, target)
            assert rows == [(target, f"{out} differs from the source records")]
        finally:
            db.close()

        # NULL -> 0 names exactly the keys that were NULL
        db, assertion = fresh_replay(bundle, run)
        try:
            rows = mut_null_to_zero(db, assertion, out)
            assert {r[0] for r in rows} == set(null_keys)
        finally:
            db.close()

        # duplicate key row
        db, assertion = fresh_replay(bundle, run)
        try:
            rows = mut_duplicate(db, assertion, target)
            assert (target, "duplicate report rows for one key") in rows
        finally:
            db.close()

        # dropped key
        db, assertion = fresh_replay(bundle, run)
        try:
            rows = mut_drop(db, assertion, target)
            assert (target, "grain key missing from the report") in rows
        finally:
            db.close()
    finally:
        run.close()


def test_three_hop_fanout_is_tracked_but_does_not_leak_into_verified_sql():
    files, contract = make_dataset(9, "three_hop")
    run = general_runs.build_general_run(files, contract)
    try:
        assert set(run.oracle.child_rows) == {"projects", "tasks", "invoices"}
        for key in run.oracle.keys:
            product = 1
            for counts in run.oracle.child_rows.values():
                product *= max(1, counts[key])
            assert run.oracle.fanout[key] == product
        # A naive ungrouped three-hop join inflates; the canonical query does not.
        naive = """SELECT a.account_id, a.tier,
       SUM(CAST(i.amount_usd AS DECIMAL(18, 2)) * 100) AS paid_invoice_cents
FROM accounts a
LEFT JOIN projects p ON p.account_id = a.account_id
LEFT JOIN tasks t ON t.project_id = p.project_id
LEFT JOIN invoices i ON i.account_id = a.account_id AND i.status = 'paid'
GROUP BY a.account_id, a.tier"""
        bad = general_sql.check_general_sql(run, naive)
        assert bad["passed"] is False
        assert any(c["name"] == "metric_per_key:paid_invoice_cents" for c in bad["checks"] if not c["passed"])
        assert general_sql.check_general_sql(run, canonical_sql(contract))["passed"] is True
    finally:
        run.close()


# ---------------------------------------------------------------- scale bounds


def test_scale_20000_rows_verifies_sub_second_with_bounded_memory():
    rng = random.Random(2026)
    n = 20_000
    accounts = [["account_id", "tier", "region"]] + [
        [f"{i:06d}", "gold" if i % 2 else "silver", "us" if i % 3 else "eu"] for i in range(n)
    ]
    invoices = [["account_id", "invoice_id", "amount_usd", "status"]] + [
        [f"{i:06d}", f"INV{i:06d}", _money(rng.randint(100, 90000)), "paid" if i % 5 else "void"]
        for i in range(n)
    ]
    credits = [["account_id", "credit_id", "amount_usd"]] + [
        [f"{i:06d}", f"CR{i:06d}", _money(rng.randint(50, 5000))] for i in range(0, n, 2)
    ]
    contract = {
        "grain_table": "accounts", "grain_key": "account_id",
        "metrics": [
            {
                "table": "invoices", "key_col": "account_id", "amount_col": "amount_usd",
                "output_col": "paid_invoice_cents", "filter_col": "status",
                "filter_value": "paid", "scale": 100,
            },
            {
                "table": "credits", "key_col": "account_id", "amount_col": "amount_usd",
                "output_col": "credit_cents", "scale": 100,
            },
        ],
        "passthrough_cols": ["tier", "region"],
        "detail_tables": [],
    }
    files = {
        "accounts.csv": _csv(accounts),
        "invoices.csv": _csv(invoices),
        "credits.csv": _csv(credits),
    }
    run = general_runs.build_general_run(files, contract)
    try:
        assert len(run.oracle.keys) == n
        assert run.oracle.counts == {"accounts": n, "invoices": n, "credits": n // 2}
        sql = canonical_sql(contract)
        tracemalloc.start()
        try:
            started = time.perf_counter()
            result = general_sql.check_general_sql(run, sql)
            elapsed = time.perf_counter() - started
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert result["passed"] is True and result["mismatch_total"] == 0
        assert result["rows_returned"] == n
        assert elapsed < 1.0, f"verification took {elapsed:.3f}s"
        assert peak < 300 * 1024 * 1024, f"peak traced memory {peak / (1024 * 1024):.1f} MiB"
        # A single +1 drift on 20k keys is still caught exactly.
        broken = sql.replace(
            "CAST(SUM(CAST(\"amount_usd\" AS DECIMAL(18, 2)) * 100) AS BIGINT) AS v\n"
            "  FROM \"credits\"",
            "CAST(SUM(CAST(\"amount_usd\" AS DECIMAL(18, 2)) * 100) AS BIGINT) + 1 AS v\n"
            "  FROM \"credits\"",
        )
        bad = general_sql.check_general_sql(run, broken)
        assert bad["passed"] is False
        assert bad["mismatch_total"] == n // 2  # every key with a credit row
    finally:
        run.close()
