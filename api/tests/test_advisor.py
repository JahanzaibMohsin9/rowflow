"""Advisor tests. Every provider response is a mocked transport — no
network call is ever made and no key is required."""

from __future__ import annotations

import asyncio

import httpx
from conftest import fx, post_run

from rowflow import advisor
from rowflow.ingestion import ingest
from rowflow.reference import build_reference


def basic_reference():
    return build_reference(
        ingest(fx("basic_orders.csv"), fx("basic_items.csv"), fx("basic_payments.csv"))
    )


def run_with(handler) -> advisor.Advisory:
    transport = httpx.MockTransport(handler)
    async def go():
        async with httpx.AsyncClient(transport=transport) as client:
            return await advisor.request_advice(basic_reference(), client=client)
    return asyncio.run(go())


def provider_reply(content: str, model: str = "accounts/fireworks/models/test"):
    body = {"model": model, "choices": [{"message": {"content": content}}]}
    return httpx.Response(200, json=body)


def test_no_key_returns_builtin_only(monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: None)
    result = asyncio.run(advisor.request_advice(basic_reference()))
    assert result.status == "unavailable"
    assert result.note == "Built-in checks only"
    assert result.plan is None


def test_valid_reply_is_accepted(monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = request.content.decode()
        captured["auth"] = request.headers.get("authorization", "")
        return provider_reply(
            '{"plan":"group_children","reason":"Each payment repeats for every matching item.","review":false}'
        )

    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    result = run_with(handler)
    assert result.status == "ok"
    assert result.plan == "group_children"
    assert result.review is False
    assert result.model == "accounts/fireworks/models/test"
    assert captured["url"] == advisor.API_URL
    assert "auto" in captured["body"]
    assert captured["auth"].startswith("Bearer ")


def test_prompt_never_contains_source_ids(monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = request.content.decode()
        return provider_reply('{"plan":"group_children","reason":"ok","review":false}')

    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    run_with(handler)
    for secret in ("00042", "A-103", "B-7", "C-9", "D-1", "order_id", "payment_value"):
        assert secret not in captured["body"]


def test_wrong_plan_is_returned_but_never_trusted(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return provider_reply('{"plan":"distinct_amounts","reason":"Use DISTINCT.","review":false}')

    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    result = run_with(handler)
    assert result.status == "ok"
    assert result.plan == "distinct_amounts"  # the suggestion itself


def test_malformed_and_unsafe_replies_are_rejected(monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    bad_replies = [
        "not json at all",
        '{"plan":"raw_sql","reason":"x","review":false}',
        '{"plan":"payments_only","reason":"x","review":false}',  # no template exists
        '{"plan":"group_children","reason":"x","review":false,"sql":"DROP TABLE"}',
        '{"plan":"group_children","reason":"```sql SELECT * FROM orders```","review":false}',
        '{"plan":"group_children","reason":"<b>bold</b>","review":false}',
        '{"plan":"group_children","reason":"' + "x" * 300 + '","review":false}',
        '{"plan":"group_children","review":false}',
    ]
    for reply in bad_replies:
        result = run_with(lambda request, r=reply: provider_reply(r))
        assert result.status == "invalid", reply
        assert result.plan is None


def test_timeout_and_provider_errors_degrade_cleanly(monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")

    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    assert run_with(timeout).status == "timeout"
    assert run_with(lambda request: httpx.Response(429)).status == "unavailable"
    assert run_with(lambda request: httpx.Response(401)).status == "unavailable"
    assert run_with(lambda request: httpx.Response(500)).status == "error"


def test_compare_without_key_still_verifies_locally(client, monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: None)
    run = post_run(client, "basic").json()
    response = client.post(
        f"/api/runs/{run['run_id']}/compare",
        json={"strategies": ["distinct_amounts", "group_children"], "advice": True},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["advisory"]["status"] == "unavailable"
    assert body["advisory"]["note"] == "Built-in checks only"
    results = {r["strategy"]: r for r in body["results"]}
    assert results["group_children"]["passed"] is True
    assert results["distinct_amounts"]["passed"] is False


def test_compare_runs_model_suggested_plan_locally(client, monkeypatch):
    from rowflow import main

    async def fake_advice(ref, **_):
        return advisor.Advisory(
            status="ok",
            plan="group_children",
            reason="Group each child before joining.",
            review=False,
            model="accounts/fireworks/models/test",
            elapsed_ms=42,
        )

    monkeypatch.setattr(main.advisor, "request_advice", fake_advice)
    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    run = post_run(client, "basic").json()
    response = client.post(
        f"/api/runs/{run['run_id']}/compare",
        json={"strategies": ["distinct_amounts"], "advice": True},
    )
    body = response.json()
    assert body["advisory"]["status"] == "ok"
    assert body["advisory"]["executed"] is True
    results = {r["strategy"]: r for r in body["results"]}
    assert results["group_children"]["provenance"] == "model_suggested"
    assert results["group_children"]["passed"] is True  # verified locally
    assert results["distinct_amounts"]["provenance"] == "built_in"


def test_ask_user_executes_nothing(client, monkeypatch):
    from rowflow import main

    async def fake_advice(ref, **_):
        return advisor.Advisory(
            status="ok",
            plan="ask_user",
            reason="Counts are ambiguous; confirm the intended grain.",
            review=True,
            model="accounts/fireworks/models/test",
            elapsed_ms=30,
        )

    monkeypatch.setattr(main.advisor, "request_advice", fake_advice)
    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    run = post_run(client, "basic").json()
    response = client.post(
        f"/api/runs/{run['run_id']}/compare",
        json={"strategies": ["naive_join"], "advice": True},
    )
    body = response.json()
    advisory = body["advisory"]
    assert advisory["needs_clarification"] is True
    assert advisory["executed"] is False
    assert "clarification" in advisory["note"]
    assert [r["strategy"] for r in body["results"]] == ["naive_join"]


def test_per_run_quota_blocks_extra_calls(client, monkeypatch):
    from rowflow import main

    calls = {"n": 0}

    async def counting_advice(ref, **_):
        calls["n"] += 1
        return advisor.Advisory(status="ok", plan="group_children", reason="r", review=False)

    monkeypatch.setattr(main.advisor, "request_advice", counting_advice)
    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    run = post_run(client, "basic").json()
    for _ in range(advisor.PER_RUN_LIMIT):
        response = client.post(
            f"/api/runs/{run['run_id']}/compare",
            json={"strategies": ["naive_join"], "advice": True},
        )
        assert response.json()["advisory"]["status"] == "ok"
    assert calls["n"] == advisor.PER_RUN_LIMIT
    response = client.post(
        f"/api/runs/{run['run_id']}/compare",
        json={"strategies": ["naive_join"], "advice": True},
    )
    assert response.json()["advisory"]["status"] == "rate_limited"
    assert calls["n"] == advisor.PER_RUN_LIMIT  # no extra provider call


def test_simultaneous_advice_cannot_overspend(client, monkeypatch):
    """Two concurrent compare requests with a quota of one: exactly one
    provider call may happen in total."""
    from httpx import ASGITransport, AsyncClient

    from rowflow import main

    calls = {"n": 0}

    async def slow_advice(ref, **_):
        calls["n"] += 1
        await asyncio.sleep(0.2)
        return advisor.Advisory(status="ok", plan="group_children", reason="r", review=False)

    monkeypatch.setattr(main.advisor, "request_advice", slow_advice)
    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    monkeypatch.setattr(main.advisor, "PER_RUN_LIMIT", 1)
    run = post_run(client, "basic").json()

    async def two_at_once():
        transport = ASGITransport(app=main.app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            payload = {"strategies": ["naive_join"], "advice": True}
            first = c.post(f"/api/runs/{run['run_id']}/compare", json=payload)
            second = c.post(f"/api/runs/{run['run_id']}/compare", json=payload)
            responses = await asyncio.gather(first, second)
        return [r.json()["advisory"]["status"] for r in responses]

    statuses = asyncio.run(two_at_once())
    assert calls["n"] == 1  # the reserved quota allowed exactly one call
    assert sorted(statuses) == ["ok", "rate_limited"]
