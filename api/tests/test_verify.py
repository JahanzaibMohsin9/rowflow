from __future__ import annotations

from contextlib import closing

from conftest import fx

from rowflow import engine
from rowflow.ingestion import ingest
from rowflow.reference import build_reference
from rowflow.strategies import STRATEGIES
from rowflow.verify import verify_result


def run_strategy(prefix: str, key: str):
    ing = ingest(
        fx(f"{prefix}_orders.csv"),
        fx(f"{prefix}_items.csv"),
        fx(f"{prefix}_payments.csv"),
    )
    ref = build_reference(ing)
    strategy = STRATEGIES[key]
    with closing(engine.open_db()) as db:
        engine.load(db, ing)
        rows = engine.query(db, strategy.sql)
        lineage = engine.query(db, strategy.lineage_sql) if strategy.lineage_sql else None
    return ref, strategy, rows, lineage


def by_name(checks):
    return {c.name: c for c in checks}


def test_grouped_strategy_passes_every_check_on_basic():
    ref, strategy, rows, lineage = run_strategy("basic", "group_children")
    checks = verify_result(strategy, rows, lineage, ref)
    assert all(c.passed for c in checks), [c for c in checks if not c.passed]


def test_naive_fails_amount_and_multiplicity_on_right_orders():
    ref, strategy, rows, lineage = run_strategy("basic", "naive_join")
    checks = by_name(verify_result(strategy, rows, lineage, ref))
    assert checks["order_set"].passed
    assert checks["one_row_per_order"].passed
    assert checks["item_count"].passed
    assert checks["payment_count"].passed
    amount = checks["amount_per_order"]
    assert not amount.passed
    # 00042 (2 items x 47878) and A-103 (3 items x 8900) are inflated.
    assert set(amount.sample_ids) == {"00042", "A-103"}
    assert amount.mismatch_count == 2
    multi = checks["payment_multiplicity"]
    assert not multi.passed
    assert multi.mismatch_count == 3  # 2 payments on 00042 + 1 on A-103
    assert not checks["global_cents"].passed


def test_distinct_fails_only_the_equal_amount_order():
    ref, strategy, rows, lineage = run_strategy("basic", "distinct_amounts")
    checks = by_name(verify_result(strategy, rows, lineage, ref))
    assert checks["order_set"].passed
    assert checks["payment_count"].passed
    amount = checks["amount_per_order"]
    assert not amount.passed
    assert amount.sample_ids == ("00042",)
    multi = checks["payment_multiplicity"]
    assert not multi.passed
    assert multi.sample_ids == ("00042",)
    assert not checks["global_cents"].passed


def test_clean_one_to_one_report_has_no_discrepancy():
    for key in ("naive_join", "distinct_amounts", "group_children"):
        ref, strategy, rows, lineage = run_strategy("clean", key)
        checks = verify_result(strategy, rows, lineage, ref)
        assert all(c.passed for c in checks), (key, [c for c in checks if not c.passed])


def test_missing_payment_is_null_and_explicit_zero_is_zero():
    ref, strategy, rows, lineage = run_strategy("missing_zero", "group_children")
    got = {row[0]: row[1] for row in rows}
    assert got["MZ-1"] == 0
    assert got["MZ-2"] is None
    checks = verify_result(strategy, rows, lineage, ref)
    assert all(c.passed for c in checks)


def test_offsetting_error_with_matching_grand_total_still_fails():
    """Swap the reported totals of two orders so the grand total is
    unchanged. The per-order check must fail on exactly those two IDs."""
    ref, strategy, rows, lineage = run_strategy("basic", "group_children")
    mutated = []
    for row in rows:
        if row[0] == "A-103":
            mutated.append((row[0], 9990, *row[2:]))  # was 8900, +1090
        elif row[0] == "B-7":
            mutated.append((row[0], 8900, *row[2:]))  # was 9990, -1090
        else:
            mutated.append(row)
    checks = by_name(verify_result(strategy, mutated, lineage, ref))
    assert checks["global_cents"].passed  # grand total preserved
    amount = checks["amount_per_order"]
    assert not amount.passed
    assert set(amount.sample_ids) == {"A-103", "B-7"}
    assert amount.mismatch_count == 2
    # Everything else about the broken output is still structurally fine.
    assert checks["order_set"].passed
    assert checks["payment_count"].passed


def test_missing_payment_turned_into_zero_fails():
    ref, strategy, rows, lineage = run_strategy("basic", "group_children")
    mutated = [(row[0], 0 if row[0] == "D-1" else row[1], *row[2:]) for row in rows]
    checks = by_name(verify_result(strategy, mutated, lineage, ref))
    amount = checks["amount_per_order"]
    assert not amount.passed
    assert amount.sample_ids == ("D-1",)


def test_dropped_order_fails_order_set_and_one_row():
    ref, strategy, rows, lineage = run_strategy("basic", "group_children")
    mutated = [row for row in rows if row[0] != "C-9"]
    checks = by_name(verify_result(strategy, mutated, lineage, ref))
    assert not checks["order_set"].passed
    assert checks["order_set"].sample_ids == ("C-9",)
    assert not checks["one_row_per_order"].passed


def test_duplicate_result_row_fails_one_row_per_order():
    ref, strategy, rows, lineage = run_strategy("basic", "group_children")
    mutated = [*rows, rows[0]]
    checks = by_name(verify_result(strategy, mutated, lineage, ref))
    assert not checks["one_row_per_order"].passed
    assert not checks["order_set"].passed
