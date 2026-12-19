from __future__ import annotations

from pathlib import Path

from rowflow.evaluate import DEFAULT_DATA, measure


def test_evaluate_measures_the_basic_fixtures():
    result = measure(DEFAULT_DATA, warm_runs=1)
    assert result["input"]["orders"] == 5
    assert result["input"]["items"] == 7
    assert result["input"]["payments"] == 6
    assert result["input"]["estimated_joined_rows"] == 11
    assert result["input"]["source_paid_cents"] == 70368
    strategies = result["strategies"]
    assert set(strategies) == {"naive_join", "distinct_amounts", "group_children"}
    assert strategies["naive_join"]["passed"] is False
    assert strategies["naive_join"]["difference_cents"] == 65678
    assert strategies["distinct_amounts"]["difference_cents"] == -23939
    assert strategies["group_children"]["passed"] is True
    assert strategies["group_children"]["difference_cents"] == 0
    assert strategies["group_children"]["warm_median_ms"] is not None
    assert "not measured" in result["model_latency_ms"]


def test_evaluate_accepts_a_plain_data_directory(tmp_path: Path):
    for role in ("orders", "items", "payments"):
        src = DEFAULT_DATA / f"clean_{role}.csv"
        (tmp_path / f"{role}.csv").write_bytes(src.read_bytes())
    result = measure(tmp_path, warm_runs=1)
    assert result["input"]["orders"] == 2
    assert all(s["passed"] for s in result["strategies"].values())
