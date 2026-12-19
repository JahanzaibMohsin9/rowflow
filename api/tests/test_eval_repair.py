"""Repair benchmark harness with a mocked provider (no live calls)."""

from __future__ import annotations

import asyncio
import json

import httpx
from test_repair_sql import COALESCE_SQL, GOOD_SQL, Provider, reply

from rowflow import advisor, eval_repair, repair_sql


def test_dry_run_confirms_all_ten_queries_are_valid_and_failing(capsys):
    assert len(eval_repair.QUERIES) == 10
    assert eval_repair.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "10 queries; all valid and failing" in out


def test_evaluate_measures_round1_vs_guided_with_a_mocked_provider(monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    # Every query's first call returns the correct SQL → round 1 passes for all.
    provider = Provider([reply(GOOD_SQL) for _ in range(10)])

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider.handler)) as c:
            return await eval_repair.evaluate(client=c)

    results = asyncio.run(go())
    s = results["summary"]
    assert s["completed"] == 10
    assert s["round1_passed"] == 10 and s["guided_passed"] == 10
    assert s["total_model_calls"] == 10
    assert s["served_models"] == {"accounts/fireworks/models/test-served": 10}
    assert results["benchmark"]["orders"] == 2000
    assert results["benchmark"]["source_cents"] == 50470459
    assert all(q["initial_mismatch_count"] > 0 for q in results["queries"])

    recorded = eval_repair.recorded_from_eval(results)
    assert recorded["source"] == "recorded_replay"
    assert set(recorded["presets"]) == set(eval_repair.PRESET_KEYS)
    assert "recorded" in recorded["note"]
    assert recorded["presets"]["sum_distinct"]["initial_mismatch_count"] == 230
    assert recorded["presets"]["sum_distinct"]["repair"]["status"] == "verified"


def test_guided_beats_round1_when_first_attempt_is_still_broken(monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    # First query needs two rounds (COALESCE still wrong → then correct); the
    # rest pass immediately. Budget of 12 caps calls at 12.
    provider = Provider([reply(COALESCE_SQL), reply(GOOD_SQL)] + [reply(GOOD_SQL)] * 9)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider.handler)) as c:
            return await eval_repair.evaluate(client=c, call_budget=12)

    results = asyncio.run(go())
    s = results["summary"]
    first = results["queries"][0]
    assert first["round1_passed"] is False and first["guided_passed"] is True
    assert [r["passed"] for r in first["rounds"]] == [False, True]
    assert s["round1_passed"] == 9 and s["guided_passed"] == 10
    assert s["round1_pass_rate"] == 0.9 and s["guided_pass_rate"] == 1.0
    assert s["total_model_calls"] == 11


def test_call_budget_stops_further_calls(monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    provider = Provider([reply(GOOD_SQL)] * 3)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider.handler)) as c:
            return await eval_repair.evaluate(client=c, call_budget=2)

    results = asyncio.run(go())
    assert results["summary"]["total_model_calls"] == 2
    statuses = [q["status"] for q in results["queries"]]
    assert statuses.count("skipped_budget") == 8
    assert results["summary"]["completed"] == 2


def test_without_key_main_exits_2_and_makes_no_calls(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(advisor, "load_api_key", lambda: None)
    out = tmp_path / "eval.json"
    assert eval_repair.main(["--out", str(out)]) == 2
    assert not out.exists()
    assert "nothing was called" in capsys.readouterr().err


def test_recorded_from_eval_is_valid_json_serializable():
    monkeypatch_results = {
        "generated_at": "2026-12-20T00:00:00Z",
        "benchmark": {"orders": 2000},
        "queries": [
            {"key": "inner_join", "initial_mismatch_count": 89, "status": "verified",
             "final_sql": "SELECT 1", "rounds": [{"round": 1, "model": "m", "elapsed_ms": 5,
             "passed": True, "mismatch_count": 0, "failed_checks": [], "sql": "SELECT 1",
             "error": None}]},
        ],
    }
    rec = eval_repair.recorded_from_eval(monkeypatch_results)
    assert json.loads(json.dumps(rec))["presets"]["inner_join"]["repair"]["model"] == "m"
    assert repair_sql.MODEL == "auto"
