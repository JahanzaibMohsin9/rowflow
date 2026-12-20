"""The public comparisons can be rerun without access to Fireworks."""

import json

import pytest

from rowflow import advisor, custom_sql, eval_race, eval_repair, eval_replay, replay_race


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


def test_recorded_lane_counts_and_winners_replay_offline():
    data = json.loads(replay_race.RECEIPT.read_text(encoding="utf8"))
    path = replay_race.RECEIPT.parents[1] / "web" / "src" / "recordedRace.json"
    ui = json.loads(path.read_text(encoding="utf8"))
    assert eval_race.recorded_from_eval(data) == ui
    assert ui["benchmark"]["lane_passes"] == [11, 18, 12, 18]
    assert replay_race.replay(613) == (18, 18, 18)


def test_swapped_payment_preset_matches_original_request_and_saved_answer():
    root = eval_replay.RECEIPTS.parents[1]
    ui = json.loads((root / "web/src/shiftedPayments.json").read_text(encoding="utf8"))
    stress = json.loads((root / "docs/repair-stress.json").read_text(encoding="utf8"))
    assert ui["generated_at"] == stress["generated_at"]
    case = next(c for c in eval_repair.STRESS if c["key"] == ui["preset"]["key"])
    receipt = next(c for c in stress["queries"] if c["key"] == case["key"])
    assert ui["preset"]["sql"] == case["sql"]
    assert ui["repair"]["final_sql"] == receipt["final_sql"]
    assert ui["repair"]["rounds"] == receipt["rounds"]
    run, _ = eval_repair._benchmark_run()
    try:
        tested = custom_sql.check_custom_sql(run, case["sql"])
        assert tested["mismatch_total"] == ui["initial_mismatch_count"] == 1952
        assert [c["name"] for c in tested["checks"] if not c["passed"]] == ["amount_per_order"]
        assert custom_sql.check_custom_sql(run, ui["repair"]["final_sql"])["passed"]
    finally:
        run.close()
