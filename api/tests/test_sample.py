import asyncio

from httpx import ASGITransport, AsyncClient

from rowflow.main import app


def request(method, path, **kwargs):
    async def send():
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(send())


def test_sample_reconciles_by_order():
    response = request("GET", "/api/sample")
    assert response.status_code == 200
    sample = response.json()
    assert sample["synthetic"] is True
    orders = {order["id"]: order for order in sample["orders"]}
    assert len(orders) == len(sample["orders"]) == 5
    assert orders["RF-1042"]["results"] == {
        "joined": 95756,
        "distinct": 23939,
        "grouped": 47878,
    }
    assert orders["RF-1043"]["results"]["joined"] == 26700
    assert orders["RF-1044"]["results"]["distinct"] == 9990
    assert orders["RF-1045"]["items"] == 0
    assert orders["RF-1045"]["results"]["grouped"] == 3600
    assert orders["RF-1046"]["results"]["grouped"] is None
    assert all(o["expected"] == o["results"]["grouped"] for o in orders.values())


def test_no_arbitrary_query_endpoint():
    assert request("POST", "/api/sample", json={"sql": "SELECT 1"}).status_code == 405
    assert request("GET", "/api/health").json() == {"status": "ok"}
