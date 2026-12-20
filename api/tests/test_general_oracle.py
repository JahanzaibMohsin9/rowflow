"""Stage 1: arbitrary multi-table ingestion and the independent pre-join
conservation oracle."""

from __future__ import annotations

import json

import pytest

from rowflow import general_benchmarks as gb
from rowflow.errors import InvalidInput, TooLarge
from rowflow.general_oracle import (
    build_oracle,
    ingest_and_build,
    ingest_tables,
    parse_contract,
    safe_ident,
    table_name_for,
)

TINY_FILES = {
    "accounts.csv": b"account_id,tier,region\n001,gold,us\n002,silver,eu\n003,bronze,ap\n",
    "invoices.csv": (
        b"account_id,invoice_id,amount_usd,status\n"
        b"001,i1,10.00,paid\n001,i2,10.00,paid\n002,i3,5.50,paid\n002,i4,7.00,void\n"
    ),
    "credits.csv": b"account_id,credit_id,amount_usd\n001,c1,1.00\n001,c2,1.00\n002,c3,-0.50\n",
}
TINY_CONTRACT = {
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
    "detail_tables": [],
}


# ----------------------------------------------------------- sanitizing


def test_safe_ident_sanitizes_names_to_sql_identifiers():
    assert safe_ident("Account ID") == "account_id"
    assert safe_ident("2026 sales!", "table") == "t_2026_sales"
    assert safe_ident("2026 sales!") == "c_2026_sales"
    assert safe_ident("select", "table") == "select_t"
    assert safe_ident("group", "column") == "group_c"
    assert safe_ident("  __Paid Amount__ ") == "paid_amount"
    assert safe_ident("1col", "column") == "c_1col"
    assert len(safe_ident("x" * 200)) == 48
    with pytest.raises(InvalidInput):
        safe_ident("!!!")
    assert table_name_for("C:\\data\\Accounts.CSV") == "accounts"
    assert table_name_for("9lives.csv") == "t_9lives"


def test_headers_are_sanitized_and_raw_text_survives():
    tables = ingest_tables(
        {
            "Order Lines.csv": b"Order ID,Amount USD\n00042,10.00\n",
            "refunds.csv": b"Order ID,Refund USD\n00042,-1.50\n",
        }
    )
    lines = tables["order_lines"]
    assert lines.columns == ("order_id", "amount_usd")
    assert lines.original_columns == ("Order ID", "Amount USD")
    assert lines.rows == (("00042", "10.00"),)  # leading zeros stay text


def test_file_count_and_duplicate_table_names_are_refused():
    with pytest.raises(InvalidInput):
        ingest_tables({"only.csv": b"a\n1\n"})
    with pytest.raises(InvalidInput):
        ingest_tables({f"t{i}.csv": b"a\n1\n" for i in range(5)})
    with pytest.raises(InvalidInput):
        ingest_tables({"Sales.csv": b"a\n1\n", "sales.csv": b"a\n1\n"})


def test_upload_and_row_limits_honour_public_demo(monkeypatch):
    from rowflow import settings

    settings.configure(True)
    try:
        big = b"a\n" + b"x\n" * 20_001
        with pytest.raises(TooLarge):
            ingest_tables({"t.csv": big, "u.csv": b"a\n1\n"})
        with pytest.raises(TooLarge):
            ingest_tables({"t.csv": b"a\n" + b"y" * (2 * 1024 * 1024 + 1), "u.csv": b"a\n1\n"})
    finally:
        settings.configure(False)


# ------------------------------------------------------------- contract


def test_tiny_contract_and_oracle_multi_metric():
    ingested = ingest_and_build(TINY_FILES, json.dumps(TINY_CONTRACT))
    oracle = build_oracle(ingested.tables, ingested.contract)
    assert oracle.keys == ("001", "002", "003")
    assert oracle.metrics["paid_invoice_cents"] == {"001": 2000, "002": 550, "003": None}
    assert oracle.metrics["credit_cents"] == {"001": 200, "002": -50, "003": None}
    assert oracle.global_totals == {"paid_invoice_cents": 2550, "credit_cents": 150}
    assert oracle.passthrough == {
        "tier": {"001": "gold", "002": "silver", "003": "bronze"},
        "region": {"001": "us", "002": "eu", "003": "ap"},
    }
    # fan-out is the product across every child table: 001 has 2 invoices x 2 credits
    assert oracle.fanout == {"001": 4, "002": 2, "003": 1}
    assert oracle.child_rows["invoices"] == {"001": 2, "002": 2, "003": 0}


def test_filter_only_counts_matching_rows_and_null_is_not_zero():
    ingested = ingest_and_build(TINY_FILES, TINY_CONTRACT)
    oracle = build_oracle(ingested.tables, ingested.contract)
    # 002's void invoice (7.00) is excluded; 003 has no paid invoice -> None.
    assert oracle.metrics["paid_invoice_cents"]["002"] == 550
    assert oracle.metrics["paid_invoice_cents"]["003"] is None
    assert oracle.metrics["credit_cents"]["002"] == -50  # negative kept


def test_contract_errors_are_explicit():
    tables = ingest_tables(TINY_FILES)

    def bad(**overrides):
        contract = {**TINY_CONTRACT, **overrides}
        with pytest.raises(InvalidInput) as exc:
            parse_contract(contract, tables)
        return exc.value

    assert "unknown table" in bad(grain_table="nope").message
    assert "unknown column" in bad(grain_key="nope").message
    assert "1 or 2" in bad(metrics=[]).message
    three = [TINY_CONTRACT["metrics"][0]] * 3
    assert "1 or 2" in bad(metrics=three).message
    metric_on_grain = [{**TINY_CONTRACT["metrics"][0], "table": "accounts"}]
    assert "grain table" in bad(metrics=metric_on_grain).message
    dup_output = [TINY_CONTRACT["metrics"][0], {**TINY_CONTRACT["metrics"][1],
                                                "output_col": "paid_invoice_cents"}]
    assert "collides" in bad(metrics=dup_output).message
    assert "scale" in bad(metrics=[{**TINY_CONTRACT["metrics"][0], "scale": 0}]).message
    assert "passthrough" in bad(passthrough_cols=["a", "b", "c", "d"]).message
    assert "grain key" in bad(passthrough_cols=["account_id"]).message
    assert "detail" in bad(detail_tables=["x", "y", "z"]).message
    assert "unknown contract" in bad(unexpected=1).message
    with pytest.raises(InvalidInput):
        parse_contract("{not json", tables)


def test_contract_accepts_raw_unsanitized_names():
    tables = ingest_tables(
        {"Order Lines.csv": b"Order ID,Amount USD\n00042,10.00\n", "credits.csv": b"Order ID,Amt\n00042,1.00\n"}
    )
    contract = parse_contract(
        {
            "grain_table": "Order Lines",
            "grain_key": "Order ID",
            "metrics": [
                {"table": "credits", "key_col": "Order ID", "amount_col": "Amt",
                 "output_col": "Credit Cents"}
            ],
        },
        tables,
    )
    assert contract.grain_table == "order_lines"
    assert contract.grain_key == "order_id"
    assert contract.metrics[0].output_col == "credit_cents"


def test_duplicate_blank_and_bad_amounts_are_refused():
    contract = {
        "grain_table": "accounts", "grain_key": "account_id",
        "metrics": [{"table": "credits", "key_col": "account_id",
                     "amount_col": "amount_usd", "output_col": "credit_cents"}],
    }

    def build(accounts: bytes, credits: bytes):
        files = {"accounts.csv": accounts, "credits.csv": credits}
        ing = ingest_and_build(files, contract)
        return build_oracle(ing.tables, ing.contract)

    with pytest.raises(InvalidInput) as dup:
        build(b"account_id\nA1\nA1\n", b"account_id,amount_usd\nA1,1.00\n")
    assert "not unique" in dup.value.message
    with pytest.raises(InvalidInput):
        build(b"account_id,tier\n, gold\n", b"account_id,amount_usd\nA1,1.00\n")
    with pytest.raises(InvalidInput):
        build(b"account_id\nA1\n", b"account_id,amount_usd\nA1,1.005\n")  # > 2 decimals
    with pytest.raises(InvalidInput):
        build(b"account_id\nA1\n", b"account_id,amount_usd\nA1,abc\n")
    with pytest.raises(InvalidInput):
        build(b"account_id\nA1\n", b"account_id,amount_usd\nA1,\n")


def test_orphan_fact_rows_are_counted_not_summed():
    files = {
        "accounts.csv": b"account_id\nA1\n",
        "credits.csv": b"account_id,amount_usd\nA1,1.00\nZZ,9.00\n",
    }
    ing = ingest_and_build(files, {
        "grain_table": "accounts", "grain_key": "account_id",
        "metrics": [{"table": "credits", "key_col": "account_id",
                     "amount_col": "amount_usd", "output_col": "credit_cents"}],
    })
    oracle = build_oracle(ing.tables, ing.contract)
    assert oracle.orphan_rows == {"credits": 1}
    assert oracle.global_totals == {"credit_cents": 100}
    assert oracle.summary()["orphan_rows"] == {"credits": 1}


# ------------------------------------------------------------ benchmarks


@pytest.fixture(scope="module")
def benches():
    return {key: gb.generate(key) for key in gb.BENCHMARK_KEYS}


def test_three_benchmarks_are_deterministic_and_original(benches):
    for key, bench in benches.items():
        again = gb.generate(key)
        assert bench.files == again.files
        assert bench.contract == again.contract
        assert len(bench.files) == 4
        assert len(bench.presets) == 3
        assert set(bench.files) == {f"{name[:-4]}.csv" for name in bench.files}
        # zero-padded grain ids in the first data row
        first = next(iter(bench.files.values())).splitlines()[1].decode().split(",")
        assert any(cell.startswith("00000") for cell in first)


def test_benchmark_oracles_cover_every_trap(benches):
    saas = benches["saas_arr"]
    ing = ingest_and_build(saas.files, saas.contract)
    oracle = build_oracle(ing.tables, ing.contract)
    summary = oracle.summary()
    assert summary["keys"] == 600
    assert summary["global_totals"] == {
        "paid_invoice_cents": 84460601, "credit_cents": 6672199
    }
    assert summary["null_keys"] == {"paid_invoice_cents": 134, "credit_cents": 121}
    assert summary["fanout_rows"] == 6916 and summary["max_fanout"] == 48
    credits = ing.tables["credits"]
    amounts = [float(r[2]) for r in credits.rows]
    assert min(amounts) < 0  # negative adjustments kept
    assert ing.tables["accounts"].rows[0][0] == "000001"  # leading zeros

    roas = benches["ad_roas"]
    ing = ingest_and_build(roas.files, roas.contract)
    oracle = build_oracle(ing.tables, ing.contract)
    summary = oracle.summary()
    assert summary["global_totals"] == {
        "spend_cents": 53553816, "revenue_cents": 33109339
    }
    assert summary["null_keys"] == {"spend_cents": 0, "revenue_cents": 88}
    assert summary["fanout_rows"] == 8357

    claims = benches["health_claims"]
    ing = ingest_and_build(claims.files, claims.contract)
    oracle = build_oracle(ing.tables, ing.contract)
    summary = oracle.summary()
    assert summary["global_totals"] == {"approved_claim_cents": 28350598}
    assert summary["null_keys"] == {"approved_claim_cents": 272}
    # procedures resolve through encounters (one hop) to the patient grain key
    assert "procedures" in oracle.child_rows
    assert summary["max_fanout"] == 120 and summary["fanout_rows"] == 12965
    assert all(count >= 0 for count in oracle.child_rows["procedures"].values())


def test_benchmark_metadata_is_static_and_complete():
    meta = gb.metadata()
    assert [m["key"] for m in meta] == ["saas_arr", "ad_roas", "health_claims"]
    for m in meta:
        assert len(m["presets"]) == 3
        assert len(m["tables"]) == 4
        assert m["contract"]["grain_table"] in {t["name"] for t in m["tables"]}

def test_scaled_values_cannot_round_silently():
    from rowflow.general_oracle import _parse_scaled

    for amount in ("1.000000000000000000000000000000000001", "1e9999999", "1e-9999999"):
        with pytest.raises(InvalidInput):
            _parse_scaled(amount, 100, "table", "col", 1)
    assert _parse_scaled("0.0001220703125", 8192, "table", "col", 1) == 1
