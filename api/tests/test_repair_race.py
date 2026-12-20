"""Stage 1: 4-lane parallel Fireworks repair race, general routes and the
18-query benchmark harness. Every model call is mocked — no live calls."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from test_general_oracle import TINY_CONTRACT, TINY_FILES
from test_general_sql import BROKEN_COALESCE, GOOD

from rowflow import advisor, eval_race, general_benchmarks, main, repair_race, settings

LANE_MARKERS = [
    "CTE Pre-Aggregation Specialist",
    "Filter & NULL-Preservation Specialist",
    "Minimal-Diff Surgical Rewrite",
    "Derived-Table / Correlated Subquery Specialist",
]
MODELS = {
    LANE_MARKERS[0]: "deepseek-v4p1-flash-1214-ultrafast",
    LANE_MARKERS[1]: "glm-5p3",
    LANE_MARKERS[2]: "deepseek-v4p1-flash-1214-ultrafast",
    LANE_MARKERS[3]: "auto",
}
SERVED = {
    LANE_MARKERS[0]: "served-deepseek-a",
    LANE_MARKERS[1]: "served-glm",
    LANE_MARKERS[2]: "served-deepseek-b",
    LANE_MARKERS[3]: "served-auto",
}


def reply(sql: str, model: str) -> dict:
    content = json.dumps({"sql": sql, "explanation": "pre-aggregate then left join"})
    return {"model": model, "choices": [{"message": {"content": content}}]}


class RaceProvider:
    """Mock Fireworks endpoint: answers per lane (matched on the system
    prompt) and per round, and records every request body."""

    def __init__(self, answers: dict[str, object]):
        # answers: lane marker -> sql string | Exception | callable(round) -> sql | Exception
        self.answers = answers
        self.bodies: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        assert request.headers["authorization"] == "Bearer test-key-not-real"
        system = body["messages"][0]["content"]
        user = json.loads(body["messages"][1]["content"])
        marker = next(m for m in LANE_MARKERS if m in system)
        assert body["model"] == MODELS[marker]
        answer = self.answers.get(marker, BROKEN_COALESCE)
        if callable(answer):
            answer = answer(user["round"])
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        return httpx.Response(200, json=reply(answer, SERVED[marker]))


@pytest.fixture()
def tiny_run(client):
    main.general_store.clear()
    main.race_limiter.reset()
    response = client.post(
        "/api/general/runs",
        files=[("files", (n, v, "text/csv")) for n, v in TINY_FILES.items()],
        data={"contract": json.dumps(TINY_CONTRACT)},
    )
    assert response.status_code == 201, response.text
    run = main.general_store.get(response.json()["run_id"])
    yield run
    main.general_store.clear()
    main.race_limiter.reset()
    settings.configure(False)


@pytest.fixture(autouse=True)
def fake_key(monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")


def run_race(run, sql=BROKEN_COALESCE, provider=None, max_rounds=2):
    provider = provider or RaceProvider({})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider.handler)) as c:
            return await repair_race.race(run, sql, client=c, max_rounds=max_rounds)

    return asyncio.run(go()), provider


# ------------------------------------------------------------ the race


def test_four_lanes_run_in_parallel_and_lane_two_wins(tiny_run):
    provider = RaceProvider({LANE_MARKERS[1]: GOOD})
    out, _ = run_race(tiny_run, provider=provider)
    assert out.status == "verified"
    assert out.winning_lane == 2 and out.winning_round == 1
    assert out.final_sql == GOOD
    assert len(out.rounds) == 4
    assert sorted(r.lane for r in out.rounds) == [1, 2, 3, 4]
    by_lane = {r.lane: r for r in out.rounds}
    assert by_lane[2].passed is True and by_lane[2].mismatch_count == 0
    for lane in (1, 3, 4):
        r = by_lane[lane]
        assert r.passed is False and r.error is None
        assert r.mismatch_count == 1
        assert r.failed_checks == [
            "metric_per_key:paid_invoice_cents", "metric_per_key:credit_cents"
        ]
        assert r.sql == BROKEN_COALESCE
    assert by_lane[2].served_model == "served-glm"
    assert by_lane[2].model == "served-glm"
    assert by_lane[2].requested_model == "glm-5p3"
    assert by_lane[1].model == "served-deepseek-a"
    assert by_lane[4].requested_model == "auto"
    assert all(r.strategy == LANE_MARKERS[r.lane - 1] for r in out.rounds)
    assert all(r.elapsed_ms >= 0 and r.verify_ms >= 0 for r in out.rounds)
    assert out.sum_lane_ms == sum(r.elapsed_ms for r in out.rounds)
    assert out.wall_ms >= 0
    assert out.round1_passed_lanes == 1
    assert out.model == "served-glm"


def test_round_two_recovers_with_counterexample_feedback(tiny_run):
    def lane_three(round_no: int) -> str:
        return GOOD if round_no == 2 else BROKEN_COALESCE

    provider = RaceProvider({LANE_MARKERS[2]: lane_three})
    out, _ = run_race(tiny_run, provider=provider)
    assert out.status == "verified"
    assert out.winning_lane == 3 and out.winning_round == 2
    assert len(out.rounds) == 8
    assert [r.round for r in out.rounds] == [1, 1, 1, 1, 2, 2, 2, 2]
    assert len(provider.bodies) == 8
    # Every round-2 request carries the best round-1 candidate and its shapes.
    for body in provider.bodies[4:]:
        user = json.loads(body["messages"][1]["content"])
        assert user["round"] == 2
        assert user["previous_attempts"][0]["sql"] == BROKEN_COALESCE
        assert user["previous_attempts"][0]["failed_checks"] == [
            {"check": "metric_per_key:paid_invoice_cents", "mismatches": 1},
            {"check": "metric_per_key:credit_cents", "mismatches": 1},
        ]
        shapes = user["previous_attempts"][0]["counterexample_shapes"]
        assert shapes and shapes[0]["metrics"]["paid_invoice_cents"]["expected_is_null"] is True
        assert user["failing_checks"] and user["counterexample_shapes"]


def test_all_lanes_failing_two_rounds_is_reported_honestly(tiny_run):
    out, provider = run_race(tiny_run)
    assert out.status == "failed"
    assert out.final_sql is None and out.winning_lane is None
    assert len(out.rounds) == 8 and not any(r.passed for r in out.rounds)
    assert len(provider.bodies) == 8


def test_unsafe_lane_sql_is_refused_by_the_sandbox(tiny_run):
    provider = RaceProvider(
        {
            LANE_MARKERS[0]: "DROP TABLE accounts",
            LANE_MARKERS[1]: GOOD,
            LANE_MARKERS[2]: "SELECT * FROM read_csv('x.csv')",
        }
    )
    out, _ = run_race(tiny_run, provider=provider)
    assert out.status == "verified" and out.winning_lane == 2
    by_lane = {r.lane: r for r in out.rounds}
    assert by_lane[1].passed is False and by_lane[1].error.startswith("refused:")
    assert by_lane[1].failed_checks == []
    assert by_lane[1].sql == "DROP TABLE accounts"
    assert by_lane[3].error.startswith("refused:")
    # Nothing was mutated: the oracle still verifies the good query.
    from rowflow import general_sql

    assert general_sql.check_general_sql(tiny_run, GOOD)["passed"] is True


def test_privacy_payload_has_no_ids_rows_or_filenames(tiny_run):
    provider = RaceProvider({LANE_MARKERS[1]: GOOD})
    out, _ = run_race(tiny_run, provider=provider)
    assert out.status == "verified"
    raw = json.dumps(provider.bodies)
    for secret in ("001", "002", "003", "accounts.csv", "invoices.csv", ".csv",
                   "10.00", "7.00", "gold", "silver"):
        assert secret not in raw, secret
    body = provider.bodies[0]
    user = json.loads(body["messages"][1]["content"])
    assert set(user) == {
        "round", "lane_focus", "tables", "contract", "broken_sql",
        "failing_checks", "counterexample_shapes", "previous_attempts",
    }
    shape = user["counterexample_shapes"][0]
    assert set(shape) == {"result_rows", "child_row_counts", "metrics", "reason"}
    assert "grain_key" not in json.dumps(shape)
    metric_shape = shape["metrics"]["paid_invoice_cents"]
    assert set(metric_shape) == {
        "expected_units_rounded", "got_units_rounded", "expected_is_null",
        "got_is_null", "got_to_expected_ratio", "pattern",
    }
    assert metric_shape["expected_is_null"] is True
    assert metric_shape["got_units_rounded"] == 0
    assert "NULL" in metric_shape["pattern"]
    assert shape["child_row_counts"]["invoices"] == 0  # key 003 has no invoices
    # All four requested models were addressed, one per lane.
    assert sorted(b["model"] for b in provider.bodies) == sorted(MODELS.values())


def test_already_passing_sql_needs_no_call(tiny_run):
    out, provider = run_race(tiny_run, sql=GOOD)
    assert out.status == "verified" and out.rounds == [] and provider.bodies == []


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (httpx.Response(429, json={"error": "slow"}), "rate_limited"),
        (httpx.Response(401, json={"error": "bad key"}), "unavailable"),
        (httpx.Response(500, text="oops"), "error"),
        (httpx.ReadTimeout("slow"), "timeout"),
        (httpx.Response(200, json={"choices": [{"message": {"content": "no sql"}}]}), "invalid"),
    ],
)
def test_degraded_lanes_report_honestly(tiny_run, answer, status):
    provider = RaceProvider({m: answer for m in LANE_MARKERS})
    out, _ = run_race(tiny_run, provider=provider)
    assert out.status == status
    assert out.final_sql is None
    assert len(out.rounds) == 4 and all(r.error == status for r in out.rounds)
    assert len(provider.bodies) == 4  # no round 2 when no lane produced SQL


def test_without_key_no_call_is_made(tiny_run, monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: None)
    provider = RaceProvider({})
    out, _ = run_race(tiny_run, provider=provider)
    assert out.status == "unavailable" and out.rounds == [] and provider.bodies == []


# ---------------------------------------------------------- route + quota


def post_race(client, run_id, sql=GOOD, consent=True):
    return client.post(
        f"/api/general/runs/{run_id}/race-repair",
        json={"sql": sql, "consent": consent},
    )


def test_route_requires_consent_and_refuses_unsafe_sql(client, tiny_run):
    no_consent = post_race(client, tiny_run.id, consent=False)
    assert no_consent.status_code == 422
    assert no_consent.json()["detail"]["field"] == "consent"
    unsafe = post_race(client, tiny_run.id, sql="DROP TABLE accounts")
    assert unsafe.status_code == 422
    assert post_race(client, "nope").status_code == 404


def test_route_without_key_returns_unavailable(client, tiny_run, monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: None)
    response = post_race(client, tiny_run.id, sql=BROKEN_COALESCE)
    assert response.status_code == 200
    assert response.json()["status"] == "unavailable"


def test_route_quota_exhaustion(client, tiny_run, monkeypatch):
    calls = []

    async def fake_race(run, sql):
        calls.append(sql)
        return repair_race.RaceOut(status="verified", final_sql=GOOD, winning_lane=2, winning_round=1)

    monkeypatch.setattr(repair_race, "race", fake_race)
    monkeypatch.setattr(repair_race, "PER_RUN_LIMIT", 1)
    first = post_race(client, tiny_run.id, sql=BROKEN_COALESCE)
    assert first.json()["status"] == "verified"
    second = post_race(client, tiny_run.id, sql=BROKEN_COALESCE)
    assert second.json()["status"] == "rate_limited"
    assert len(calls) == 1


def test_quota_is_reserved_atomically_for_concurrent_requests(client, tiny_run, monkeypatch):
    calls = []

    async def slow_race(run, sql):
        calls.append(sql)
        await asyncio.sleep(0.05)
        return repair_race.RaceOut(status="verified", final_sql=GOOD)

    monkeypatch.setattr(repair_race, "race", slow_race)
    monkeypatch.setattr(repair_race, "PER_RUN_LIMIT", 1)

    async def two():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            body = {"sql": BROKEN_COALESCE, "consent": True}
            return await asyncio.gather(
                c.post(f"/api/general/runs/{tiny_run.id}/race-repair", json=body),
                c.post(f"/api/general/runs/{tiny_run.id}/race-repair", json=body),
            )

    a, b = asyncio.run(two())
    assert sorted([a.json()["status"], b.json()["status"]]) == ["rate_limited", "verified"]
    assert len(calls) == 1 and tiny_run.race_calls == 1


def test_public_demo_rate_limits_race_per_ip(client, tiny_run, monkeypatch):
    async def fake_race(run, sql):
        return repair_race.RaceOut(status="failed")

    monkeypatch.setattr(repair_race, "race", fake_race)
    monkeypatch.setattr(repair_race, "PER_RUN_LIMIT", 50)
    settings.configure(True)
    codes = [post_race(client, tiny_run.id, sql=BROKEN_COALESCE).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_route_records_verified_sql_for_export(client, tiny_run, monkeypatch):
    async def fake_race(run, sql):
        return repair_race.RaceOut(status="verified", final_sql=GOOD, winning_lane=2, winning_round=1)

    monkeypatch.setattr(repair_race, "race", fake_race)
    assert post_race(client, tiny_run.id, sql=BROKEN_COALESCE).json()["status"] == "verified"
    export = client.get(f"/api/general/runs/{tiny_run.id}/export")
    assert export.status_code == 200
    assert export.headers["content-type"] == "application/zip"


# ------------------------------------------------------------ eval_race


def test_eval_race_dry_run_confirms_18_failing_queries(capsys):
    queries = eval_race.all_queries()
    assert len(queries) == 18
    assert {q["domain"] for q in queries} == {"saas_arr", "ad_roas", "health_claims"}
    assert eval_race.main(["--dry-run"]) == 0
    assert "18 queries; all valid and failing" in capsys.readouterr().out


CANON = {
    "accounts": """WITH inv AS (SELECT account_id, SUM(CAST(amount_usd AS DECIMAL(18,2))*100) AS v FROM invoices WHERE status='paid' GROUP BY account_id),
cr AS (SELECT account_id, SUM(CAST(amount_usd AS DECIMAL(18,2))*100) AS v FROM credits GROUP BY account_id)
SELECT a.account_id, a.tier, a.region, inv.v AS paid_invoice_cents, cr.v AS credit_cents
FROM accounts a LEFT JOIN inv ON inv.account_id=a.account_id LEFT JOIN cr ON cr.account_id=a.account_id""",
    "campaigns": """WITH sp AS (SELECT campaign_id, SUM(CAST(spend_usd AS DECIMAL(18,2))*100) AS v FROM ad_spend GROUP BY campaign_id),
cv AS (SELECT campaign_id, SUM(CAST(revenue_usd AS DECIMAL(18,2))*100) AS v FROM conversions GROUP BY campaign_id)
SELECT c.campaign_id, c.channel, sp.v AS spend_cents, cv.v AS revenue_cents
FROM campaigns c LEFT JOIN sp ON sp.campaign_id=c.campaign_id LEFT JOIN cv ON cv.campaign_id=c.campaign_id""",
    "patients": """WITH cl AS (SELECT patient_id, SUM(CAST(paid_usd AS DECIMAL(18,2))*100) AS v FROM claims WHERE status='approved' GROUP BY patient_id)
SELECT p.patient_id, p.plan_code, cl.v AS approved_claim_cents
FROM patients p LEFT JOIN cl ON cl.patient_id=p.patient_id""",
}


class EvalProvider:
    def __init__(self):
        self.calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        body = json.loads(request.content)
        user = json.loads(body["messages"][1]["content"])
        grain = user["contract"]["grain_table"]
        return httpx.Response(200, json=reply(CANON[grain], "served-eval"))


def test_evaluate_mocked_measures_single_shot_vs_race(monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    provider = EvalProvider()

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider.handler)) as c:
            return await eval_race.evaluate(client=c, pause=0)

    results = asyncio.run(go())
    s = results["summary"]
    assert s["queries"] == 18 and s["completed"] == 18
    assert s["single_shot_passed"] == 18 and s["race_passed"] == 18
    assert s["false_passes"] == 0
    assert s["total_model_calls"] == 72  # 4 lanes x 18 queries, one round
    assert s["served_models"] == {"served-eval": 72}
    assert s["median_wall_ms"] is not None and s["median_sequential_ms"] is not None
    # Fastest passing lane wins, so any lane can win; every query has one winner.
    assert sum(s["lanes_won"].values()) == 18
    assert set(s["lanes_won"]) <= {"lane1", "lane2", "lane3", "lane4"}
    for q in results["queries"]:
        passing = [r for r in q["rounds"] if r["passed"]]
        fastest = min(passing, key=lambda r: (r["elapsed_ms"], r["lane"]))
        assert q["winning_lane"] == fastest["lane"]
    assert provider.calls == 72

    recorded = eval_race.recorded_from_eval(results)
    assert recorded["source"] == "recorded_replay"
    assert set(recorded["presets"]) == {"saas_arr", "ad_roas", "health_claims"}
    assert all(len(recorded["presets"][d]) == 3 for d in recorded["presets"])
    assert recorded["presets"]["saas_arr"]["saas_coalesce_zero"]["initial_mismatch_count"] == 235


def test_evaluate_respects_the_call_budget(monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    provider = EvalProvider()

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider.handler)) as c:
            return await eval_race.evaluate(client=c, call_budget=6, pause=0)

    results = asyncio.run(go())
    s = results["summary"]
    assert s["total_model_calls"] == 4
    assert s["completed"] == 1 and s["queries"] == 18
    assert sum(1 for q in results["queries"] if q["status"] == "skipped_budget") == 17
    recorded = eval_race.recorded_from_eval(results)
    assert recorded["presets"]["saas_arr"].keys() == {"saas_where_on_left_join"}


def test_eval_race_without_key_exits_2(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(advisor, "load_api_key", lambda: None)
    assert eval_race.main(["--out", str(tmp_path / "x.json")]) == 2
    assert not (tmp_path / "x.json").exists()
    assert "nothing was called" in capsys.readouterr().err


def test_benchmark_metadata_is_available_through_eval_module():
    assert general_benchmarks.BENCHMARK_KEYS == ("saas_arr", "ad_roas", "health_claims")


# --------------------------------------------------- Stage 1.5: winner + timeout


def test_fastest_passing_lane_wins_not_lowest_index():
    from rowflow.repair_race import LaneReceipt, pick_winner

    def r(lane: int, passed: bool, elapsed: int) -> LaneReceipt:
        return LaneReceipt(
            round=1, lane=lane, strategy=f"s{lane}", requested_model="m",
            elapsed_ms=elapsed, passed=passed,
        )

    # Lane 1 passes slowly, lane 3 passes fastest: lane 3 must win.
    receipts = [r(1, True, 900), r(2, False, 100), r(3, True, 300), r(4, False, 50)]
    winner = pick_winner(receipts)
    assert winner is not None and winner.lane == 3 and winner.elapsed_ms == 300
    # Tie on elapsed goes to the lower lane number.
    assert pick_winner([r(1, True, 500), r(4, True, 500)]).lane == 1
    assert pick_winner([r(1, False, 10), r(2, False, 20)]) is None


def test_race_records_first_pass_ms_and_picks_fastest_passing_lane(tiny_run):
    # Lanes 1 and 2 both pass; the winner is whichever passing lane was faster.
    provider = RaceProvider({LANE_MARKERS[0]: GOOD, LANE_MARKERS[1]: GOOD})
    out, _ = run_race(tiny_run, provider=provider)
    assert out.status == "verified"
    passing = [r for r in out.rounds if r.passed]
    assert len(passing) == 2
    fastest = min(passing, key=lambda r: (r.elapsed_ms, r.lane))
    assert out.winning_lane == fastest.lane
    assert out.first_pass_ms == fastest.elapsed_ms
    assert out.first_pass_ms is not None and out.first_pass_ms <= out.sum_lane_ms


def test_shared_client_is_one_pool_and_timeout_is_configurable():
    import httpx

    from rowflow import repair_race

    assert repair_race.LANE_TIMEOUT_S == 25.0
    client = repair_race.shared_client(7.5)
    try:
        assert isinstance(client, httpx.AsyncClient)
        assert client.timeout.read == 7.5
        assert client.timeout.connect == 7.5
    finally:
        asyncio.run(client.aclose())


def test_evaluate_honours_timeout_and_records_it(monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    provider = EvalProvider()

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider.handler)) as c:
            return await eval_race.evaluate(client=c, call_budget=4, timeout=30.0, pause=0)

    results = asyncio.run(go())
    assert results["lane_timeout_seconds"] == 30.0
    assert results["query_pause_seconds"] == 0
    first = results["queries"][0]
    assert first["first_pass_ms"] is not None
    assert results["summary"]["median_first_pass_ms"] is not None


def test_eval_race_cli_accepts_timeout_and_pause(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(advisor, "load_api_key", lambda: None)
    # Options parse cleanly; without a key the command exits 2 before any call.
    code = eval_race.main([
        "--timeout", "30", "--pause", "0.25", "--call-budget", "80",
        "--out", str(tmp_path / "r.json"), "--recorded", str(tmp_path / "rec.json"),
    ])
    assert code == 2
    assert "nothing was called" in capsys.readouterr().err


def test_recorded_receipt_model_is_the_winning_lane_not_the_first_passing():
    results = {
        "generated_at": "2026-12-20T00:00:00Z",
        "queries": [
            {
                "domain": "saas_arr", "key": "saas_where_on_left_join",
                "initial_mismatch_count": 409, "status": "verified",
                "final_sql": "SELECT 1", "winning_lane": 4, "winning_round": 1,
                "wall_ms": 1902, "sum_lane_ms": 6000, "first_pass_ms": 1591,
                "round1_passed_lanes": 2,
                "rounds": [
                    {"round": 1, "lane": 2, "model": "served-glm", "passed": True,
                     "elapsed_ms": 1768, "served_model": "glm-5p3", "requested_model": "glm-5p3",
                     "strategy": "s2", "verify_ms": 1, "mismatch_count": 0,
                     "failed_checks": [], "sql": "SELECT 2", "error": None},
                    {"round": 1, "lane": 4, "model": "served-deepseek", "passed": True,
                     "elapsed_ms": 1591, "served_model": "deepseek", "requested_model": "auto",
                     "strategy": "s4", "verify_ms": 1, "mismatch_count": 0,
                     "failed_checks": [], "sql": "SELECT 1", "error": None},
                ],
            }
        ],
    }
    rec = eval_race.recorded_from_eval(results)
    entry = rec["presets"]["saas_arr"]["saas_where_on_left_join"]["race"]
    assert entry["model"] == "served-deepseek"
    assert entry["winning_lane"] == 4 and entry["first_pass_ms"] == 1591
