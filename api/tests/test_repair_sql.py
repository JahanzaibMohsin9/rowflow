"""Counterexample-guided SQL repair via Fireworks Nexus Auto (all mocked —
no live calls)."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from conftest import post_run

from rowflow import advisor, custom_sql, main, repair_sql

GOOD_SQL = """WITH pay AS (
  SELECT order_id, SUM(cents) AS paid_cents, COUNT(*) AS payment_count
  FROM payments GROUP BY order_id),
it AS (SELECT order_id, COUNT(*) AS item_count FROM items GROUP BY order_id)
SELECT o.order_id, pay.paid_cents, COALESCE(it.item_count, 0) AS item_count,
       COALESCE(pay.payment_count, 0) AS payment_count
FROM orders o
LEFT JOIN it ON it.order_id = o.order_id
LEFT JOIN pay ON pay.order_id = o.order_id"""

COALESCE_SQL = next(p["sql"] for p in custom_sql.PRESETS if p["key"] == "coalesce_zero")


def reply(sql: str, model: str = "accounts/fireworks/models/test-served") -> dict:
    content = json.dumps({"sql": sql, "explanation": "group children before joining"})
    return {"model": model, "choices": [{"message": {"content": content}}]}


class Provider:
    """Mock Fireworks endpoint: answers with the queued responses in order
    and records every request body."""

    def __init__(self, responses: list):
        self.responses = list(responses)
        self.bodies: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        assert request.headers["authorization"] == "Bearer test-key-not-real"
        item = self.responses.pop(0) if self.responses else reply(GOOD_SQL)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, httpx.Response):
            return item
        return httpx.Response(200, json=item)


def client_for(provider: Provider) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(provider.handler))


@pytest.fixture()
def basic_run(client):
    response = post_run(client, "basic")
    assert response.status_code == 201
    return main.store.get(response.json()["run_id"])


@pytest.fixture(autouse=True)
def fake_key(monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")


def run_repair(run, sql, provider, max_rounds=3):
    async def go():
        async with client_for(provider) as c:
            return await repair_sql.repair(run, sql, client=c, max_rounds=max_rounds)

    return asyncio.run(go())


# ------------------------------------------------------------- the loop


def test_round_one_pass_is_judged_by_the_oracle(basic_run):
    provider = Provider([reply(GOOD_SQL)])
    out = run_repair(basic_run, COALESCE_SQL, provider)
    assert out.status == "verified"
    assert out.final_sql == GOOD_SQL
    assert len(out.rounds) == 1
    r = out.rounds[0]
    assert (r.round, r.passed, r.mismatch_count, r.failed_checks) == (1, True, 0, [])
    assert r.model == "accounts/fireworks/models/test-served"
    assert r.sql == GOOD_SQL and r.elapsed_ms >= 0
    assert len(provider.bodies) == 1
    # And the returned SQL really passes the deterministic checker.
    assert custom_sql.check_custom_sql(basic_run, out.final_sql)["passed"] is True


def test_round_two_recovers_from_the_new_counterexample(basic_run):
    # Round 1: the model "fixes" SUM(DISTINCT) but still turns NULL into 0.
    provider = Provider([reply(COALESCE_SQL), reply(GOOD_SQL)])
    out = run_repair(basic_run, custom_sql.PRESETS[2]["sql"], provider)
    assert out.status == "verified"
    assert [r.passed for r in out.rounds] == [False, True]
    assert out.rounds[0].mismatch_count == 1  # D-1: 0 instead of NULL
    assert out.rounds[0].failed_checks == ["amount_per_order"]
    assert out.rounds[1].mismatch_count == 0
    # The second prompt carried the new failing check and anonymized shape.
    second = json.loads(provider.bodies[1]["messages"][1]["content"])
    assert second["round"] == 2
    assert second["failing_checks"] == [{"check": "amount_per_order", "mismatches": 1}]
    shape = second["counterexample_shapes"][0]
    assert shape["expected_is_null"] is True and shape["got_is_null"] is False
    assert shape["got_cents_rounded"] == 0
    assert "NULL" in shape["pattern"]
    assert second["previous_attempts"][0]["sql"] == COALESCE_SQL
    # Round 2 received the previous attempt's counterexample, not round 1's input.
    assert second["previous_attempts"][0]["counterexample_shapes"][0]["expected_is_null"] is True


def test_gives_up_honestly_after_max_rounds(basic_run):
    provider = Provider([reply(COALESCE_SQL)] * 3)
    out = run_repair(basic_run, custom_sql.PRESETS[0]["sql"], provider)
    assert out.status == "failed"
    assert out.final_sql is None
    assert len(out.rounds) == 3 and not any(r.passed for r in out.rounds)
    assert len(provider.bodies) == 3


def test_already_correct_sql_needs_no_call(basic_run):
    provider = Provider([])
    out = run_repair(basic_run, GOOD_SQL, provider)
    assert out.status == "verified" and out.rounds == [] and provider.bodies == []


# ------------------------------------------------------------ the sandbox


def test_unsafe_candidate_is_refused_by_the_sandbox_and_fed_back(basic_run):
    unsafe = "DROP TABLE payments"
    provider = Provider([reply(unsafe), reply("SELECT 1; DELETE FROM payments"), reply(GOOD_SQL)])
    out = run_repair(basic_run, COALESCE_SQL, provider)
    assert out.status == "verified"
    assert [r.passed for r in out.rounds] == [False, False, True]
    assert out.rounds[0].error and out.rounds[0].failed_checks == ["refused"]
    assert out.rounds[1].error and out.rounds[1].sql == "SELECT 1; DELETE FROM payments"
    # The refusal was fed back so the model can correct itself.
    second = json.loads(provider.bodies[1]["messages"][1]["content"])
    assert "refused" in second["previous_attempts"][0]
    # Nothing was mutated by the refused candidates.
    assert basic_run.db.execute("SELECT COUNT(*) FROM payments").fetchone() == (6,)
    assert custom_sql.check_custom_sql(basic_run, GOOD_SQL)["passed"] is True


def test_model_returning_file_function_is_refused(basic_run):
    provider = Provider([reply("SELECT * FROM read_csv('x.csv')"), reply(GOOD_SQL)])
    out = run_repair(basic_run, COALESCE_SQL, provider)
    assert out.rounds[0].error is not None and out.rounds[0].passed is False
    assert out.status == "verified"


def test_route_refuses_unsafe_sql_before_any_call(client, monkeypatch):
    run = post_run(client, "basic").json()
    called = []
    monkeypatch.setattr(repair_sql, "repair", lambda *a, **k: called.append(1))
    response = client.post(
        f"/api/runs/{run['run_id']}/repair-sql",
        json={"sql": "DROP TABLE orders", "consent": True},
    )
    assert response.status_code == 422
    assert called == []


# ---------------------------------------------------------------- privacy


def test_prompt_contains_only_schema_sql_checks_and_anonymized_shapes(basic_run):
    # SUM(DISTINCT) on basic: the one wrong order is 00042 (two equal payments).
    provider = Provider([reply(GOOD_SQL)])
    out = run_repair(basic_run, custom_sql.PRESETS[2]["sql"], provider)
    assert out.status == "verified"
    raw = json.dumps(provider.bodies)
    # No real order IDs, item IDs, payment IDs, file names or source columns.
    for secret in ("00042", "A-103", "B-7", "C-9", "D-1", ".csv", "orders.csv", "items.csv",
                   "payments.csv", "payment_value", "payment_sequential", "order_item_id"):
        assert secret not in raw, secret
    user = json.loads(provider.bodies[0]["messages"][1]["content"])
    assert set(user) == {
        "round", "tables", "contract", "broken_sql", "failing_checks",
        "counterexample_shapes", "previous_attempts",
    }
    assert user["broken_sql"] == custom_sql.PRESETS[2]["sql"]
    assert user["failing_checks"] == [
        {"check": "amount_per_order", "mismatches": 1},
        {"check": "global_cents", "mismatches": 1},
    ]
    shape = user["counterexample_shapes"][0]
    assert set(shape) == {
        "item_rows", "payment_records", "expected_cents_rounded", "got_cents_rounded",
        "expected_is_null", "got_is_null", "got_to_expected_ratio", "pattern",
    }
    assert shape["item_rows"] == 2 and shape["payment_records"] == 2
    assert shape["expected_cents_rounded"] == 47900  # 478.78 rounded to whole units
    assert shape["got_cents_rounded"] == 23900
    assert shape["got_to_expected_ratio"] == 0.5
    # Fixed schema only.
    assert [t["table"] for t in user["tables"]] == ["orders", "items", "payments"]
    assert provider.bodies[0]["model"] == "auto"


def test_shapes_never_exceed_three_and_hide_ids(basic_run):
    # Naive join on basic breaks 2 orders; craft a result with 5 mismatches.
    result = custom_sql.check_custom_sql(basic_run, custom_sql.PRESETS[3]["sql"])
    shapes = repair_sql.counterexample_shapes(basic_run, result, limit=3)
    assert len(shapes) == min(3, result["mismatch_total"])
    assert all("order_id" not in s for s in shapes)


def test_extract_sql_accepts_json_fence_and_bare_select():
    assert repair_sql.extract_sql('{"sql": "SELECT 1", "explanation": "x"}') == "SELECT 1"
    assert repair_sql.extract_sql("Here:\n```sql\nSELECT 2\n```") == "SELECT 2"
    assert repair_sql.extract_sql("SELECT 3 FROM orders") == "SELECT 3 FROM orders"
    assert repair_sql.extract_sql("I cannot help with that") is None


# ------------------------------------------------------- degraded modes


def test_without_a_key_no_call_is_made(basic_run, monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: None)
    provider = Provider([])
    out = run_repair(basic_run, COALESCE_SQL, provider)
    assert out.status == "unavailable" and out.rounds == [] and provider.bodies == []


@pytest.mark.parametrize(
    ("response", "status"),
    [
        (httpx.Response(429, json={"error": "slow down"}), "rate_limited"),
        (httpx.Response(401, json={"error": "bad key"}), "unavailable"),
        (httpx.Response(500, text="oops"), "error"),
        (httpx.Response(200, json={"choices": [{"message": {"content": "no sql here"}}]}), "invalid"),
        (httpx.Response(200, text="not json"), "invalid"),
        (httpx.ReadTimeout("slow"), "timeout"),
    ],
)
def test_provider_failures_degrade_gracefully(basic_run, response, status):
    provider = Provider([response])
    out = run_repair(basic_run, COALESCE_SQL, provider)
    assert out.status == status
    assert out.final_sql is None
    assert len(out.rounds) == 1 and out.rounds[0].error == status


# --------------------------------------------------------- route + quota


def test_route_requires_consent(client):
    run = post_run(client, "basic").json()
    response = client.post(
        f"/api/runs/{run['run_id']}/repair-sql", json={"sql": COALESCE_SQL}
    )
    assert response.status_code == 422
    assert response.json()["detail"]["field"] == "consent"


def test_route_without_key_returns_unavailable(client, monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: None)
    run = post_run(client, "basic").json()
    response = client.post(
        f"/api/runs/{run['run_id']}/repair-sql", json={"sql": COALESCE_SQL, "consent": True}
    )
    assert response.status_code == 200
    assert response.json()["status"] == "unavailable"


def test_route_quota_exhaustion(client, monkeypatch):
    calls = []

    async def fake_repair(run, sql):
        calls.append(sql)
        return repair_sql.RepairOut(status="verified", final_sql=GOOD_SQL)

    monkeypatch.setattr(repair_sql, "repair", fake_repair)
    monkeypatch.setattr(repair_sql, "PER_RUN_LIMIT", 2)
    run = post_run(client, "basic").json()
    url = f"/api/runs/{run['run_id']}/repair-sql"
    body = {"sql": COALESCE_SQL, "consent": True}
    assert client.post(url, json=body).json()["status"] == "verified"
    assert client.post(url, json=body).json()["status"] == "verified"
    third = client.post(url, json=body).json()
    assert third["status"] == "rate_limited"
    assert "limit reached" in third["note"]
    assert len(calls) == 2  # the exhausted request never reached the provider


def test_quota_is_reserved_atomically_for_concurrent_requests(client, monkeypatch):
    started = asyncio.Event()
    calls = []

    async def slow_repair(run, sql):
        calls.append(sql)
        started.set()
        await asyncio.sleep(0.05)
        return repair_sql.RepairOut(status="verified", final_sql=GOOD_SQL)

    monkeypatch.setattr(repair_sql, "repair", slow_repair)
    monkeypatch.setattr(repair_sql, "PER_RUN_LIMIT", 1)
    run = post_run(client, "basic").json()
    run_obj = main.store.get(run["run_id"])

    async def two_requests():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            body = {"sql": COALESCE_SQL, "consent": True}
            return await asyncio.gather(
                c.post(f"/api/runs/{run_obj.id}/repair-sql", json=body),
                c.post(f"/api/runs/{run_obj.id}/repair-sql", json=body),
            )

    first, second = asyncio.run(two_requests())
    statuses = sorted([first.json()["status"], second.json()["status"]])
    assert statuses == ["rate_limited", "verified"]
    assert len(calls) == 1
    assert run_obj.repair_calls == 1


def test_blocked_and_unknown_runs(client):
    orphan = post_run(client, "orphan").json()
    body = {"sql": COALESCE_SQL, "consent": True}
    assert client.post(f"/api/runs/{orphan['run_id']}/repair-sql", json=body).status_code == 409
    assert client.post("/api/runs/nope/repair-sql", json=body).status_code == 404


def test_public_demo_rate_limits_repair_per_ip(client, monkeypatch):
    from rowflow import settings

    settings.configure(True)
    main.repair_limiter.reset()
    try:
        monkeypatch.setattr(advisor, "load_api_key", lambda: None)
        run = post_run(client, "basic").json()
        body = {"sql": COALESCE_SQL, "consent": True}
        url = f"/api/runs/{run['run_id']}/repair-sql"
        codes = [client.post(url, json=body).status_code for _ in range(main.repair_limiter.limit + 1)]
        assert codes[:-1] == [200] * main.repair_limiter.limit
        assert codes[-1] == 429
    finally:
        settings.configure(False)
        main.repair_limiter.reset()


# ---------------------------------------------------- extract_sql hardening


def test_extract_sql_handles_think_blocks():
    reply = (
        "<think>Let me reason: the fan-out comes from joining items. "
        "Maybe SELECT * FROM wrong_table is tempting, but no.</think>\n"
        '{"sql": "SELECT a.account_id FROM accounts a;", "explanation": "left join"}'
    )
    assert repair_sql.extract_sql(reply) == "SELECT a.account_id FROM accounts a"
    # A <think> block that itself contains a fence is ignored.
    reply = "<think>```sql\nSELECT 0\n```</think>\n```sql\nSELECT 1\n```"
    assert repair_sql.extract_sql(reply) == "SELECT 1"
    # Unclosed <think> contributes nothing; only the answer before it is kept.
    assert repair_sql.extract_sql("SELECT 1 FROM accounts <think>SELECT 2") == "SELECT 1 FROM accounts"
    assert repair_sql.extract_sql("<think>only reasoning, cut off") is None


def test_extract_sql_prefers_sql_fence_among_many():
    reply = (
        "First a sketch:\n```python\nprint('not sql')\n```\n"
        "Another note:\n```\njust words\n```\n"
        "The fix:\n```SQL\nWITH x AS (SELECT 1 AS v)\nSELECT v FROM x;\n```\n"
        "Done. ```sql\nSELECT 999\n```"
    )
    assert repair_sql.extract_sql(reply) == "WITH x AS (SELECT 1 AS v)\nSELECT v FROM x"
    # Untagged fence containing a statement is used when no sql fence exists.
    assert repair_sql.extract_sql("Try:\n```\nSELECT 5 FROM t;\n```") == "SELECT 5 FROM t"


def test_extract_sql_finds_prose_wrapped_json_with_braces():
    reply = (
        "Sure! Here is the corrected query (note the {braces} in my prose):\n"
        '{"sql": "SELECT \'{\' AS brace, COUNT(*) FROM accounts GROUP BY 1;", '
        '"explanation": "fix {fan-out}"}\n'
        "Hope that helps."
    )
    assert (
        repair_sql.extract_sql(reply)
        == "SELECT '{' AS brace, COUNT(*) FROM accounts GROUP BY 1"
    )
    # Two JSON objects: the first with a usable sql wins; one without sql is skipped.
    reply = '{"note": "no sql here"} then {"sql": "SELECT 7 FROM t;", "explanation": "x"}'
    assert repair_sql.extract_sql(reply) == "SELECT 7 FROM t"


def test_extract_sql_strips_trailing_semicolons_and_keeps_inner_statements():
    assert repair_sql.extract_sql('{"sql": "SELECT 1;;;"}') == "SELECT 1"
    assert repair_sql.extract_sql("SELECT 1; DROP TABLE accounts;") == "SELECT 1; DROP TABLE accounts"
    assert repair_sql.extract_sql("```sql\nSELECT ';' AS s;\n```") == "SELECT ';' AS s"
    assert repair_sql.extract_sql('{"sql": "   ;  "}') is None
    assert repair_sql.extract_sql("") is None
    assert repair_sql.extract_sql("Here is the answer: nothing else.") is None
