"""The public comparisons can be rerun without access to Fireworks."""

import json

import pytest

from rowflow import advisor, eval_repair, eval_replay


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected():
        raise AssertionError("Offline evaluation must not access a key")

    monkeypatch.setattr(advisor, "load_api_key", unexpected)


def test_stress_suite_requires_budget():
    with pytest.raises(SystemExit) as exc:
        eval_repair.main(["--stress"])
    assert exc.value.code == 2
    assert eval_repair.main(["--stress", "--dry-run"]) == 0
    assert len(eval_repair.STRESS) == 6
    assert not {q["key"] for q in eval_repair.STRESS} & {q["key"] for q in eval_repair.QUERIES}


def test_replay_reproduces_detection_and_saved_sql_coverage():
    results = eval_replay.replay()
    assert len(results) == 6
    for dataset in results:
        assert dataset["queries"] == 10
        assert dataset["total_detected"] == 6
        assert dataset["rowflow_detected"] == dataset["repair_passed"] == 10
    assert {q["query"] for q in results[0]["cases"] if not q["total_detected"]} == {
        "group_by_payment_id",
        "coalesce_zero",
        "inner_join_payments",
        "swapped_counts",
    }
    data = json.loads(eval_replay.RECEIPTS.read_text(encoding="utf-8"))
    path = eval_replay.RECEIPTS.parents[1] / "web" / "src" / "recordedRepair.json"
    assert eval_repair.recorded_from_eval(data) == json.loads(path.read_text(encoding="utf-8"))
