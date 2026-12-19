"""Upgrade 4: public-demo limits and single-process frontend serving."""

from __future__ import annotations

import io
import zipfile

import pytest
from conftest import post_run
from fastapi import FastAPI
from fastapi.testclient import TestClient

from rowflow import advisor, custom_sql, main, settings


@pytest.fixture()
def public_demo():
    settings.configure(True)
    try:
        yield
    finally:
        settings.configure(False)


def files(orders: bytes, items: bytes, payments: bytes):
    return {
        "orders": ("o.csv", orders, "text/csv"),
        "items": ("i.csv", items, "text/csv"),
        "payments": ("p.csv", payments, "text/csv"),
    }


# ------------------------------------------------------------ public demo


def test_config_reports_the_mode_without_secrets(client, public_demo):
    body = client.get("/api/config").json()
    assert body == {
        "public_demo": True,
        "advisor_enabled": False,
        "max_file_bytes": 2 * 1024 * 1024,
        "max_rows_per_table": 20_000,
    }


def test_local_mode_is_the_default(client):
    assert settings.env_flag("ROWFLOW_PUBLIC_DEMO") is False
    body = client.get("/api/config").json()
    assert body["public_demo"] is False
    assert body["max_file_bytes"] == 25 * 1024 * 1024


def test_public_demo_keeps_the_one_click_paths_working(client, public_demo):
    assert client.get("/api/sample").status_code == 200
    run = client.post("/api/runs/demo-benchmark")
    assert run.status_code == 201, run.text
    rid = run.json()["run_id"]
    compared = client.post(f"/api/runs/{rid}/compare", json={"strategies": ["group_children"]})
    assert compared.json()["results"][0]["passed"] is True
    sql = custom_sql.PRESETS[2]["sql"]
    assert client.post(f"/api/runs/{rid}/check-sql", json={"sql": sql}).status_code == 200
    export = client.get(f"/api/runs/{rid}/export", params={"strategy": "group_children"})
    assert export.status_code == 200
    assert "repaired.sql" in zipfile.ZipFile(io.BytesIO(export.content)).namelist()
    assert post_run(client, "basic").status_code == 201  # small uploads still work


def test_public_demo_refuses_a_file_over_the_cap(client, public_demo):
    big = b"order_id\n" + b"".join(b"%07d\n" % n for n in range(400_000))  # ~3.2 MB
    response = client.post(
        "/api/runs", files=files(big, b"order_id,item_id\n", b"order_id,payment_id,amount\n")
    )
    assert response.status_code == 413
    assert response.json()["detail"]["error"] == "too_large"
    assert "2 MiB" in response.json()["detail"]["message"]


def test_public_demo_refuses_too_many_rows(client, public_demo):
    orders = b"order_id\n" + b"".join(b"O%d\n" % n for n in range(20_001))
    response = client.post(
        "/api/runs",
        files=files(orders, b"order_id,item_id\n", b"order_id,payment_id,amount\n"),
    )
    assert response.status_code == 413
    assert "20000 rows" in response.json()["detail"]["message"]


def test_oversized_body_is_refused_from_its_content_length(client, public_demo):
    response = client.post(
        "/api/runs",
        content=b"x" * (7 * 1024 * 1024),
        headers={"content-type": "multipart/form-data; boundary=zzz"},
    )
    assert response.status_code == 413
    assert response.json()["detail"]["limit_bytes"] == 2 * 1024 * 1024


def test_public_demo_never_calls_the_model(client, public_demo, monkeypatch):
    async def must_not_run(*args, **kwargs):
        raise AssertionError("provider must not be called in the public demo")

    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    monkeypatch.setattr(main.advisor, "request_advice", must_not_run)
    rid = post_run(client, "basic").json()["run_id"]
    body = client.post(
        f"/api/runs/{rid}/compare", json={"strategies": ["group_children"], "advice": True}
    ).json()
    assert body["advisory"]["status"] == "unavailable"
    assert "public demo" in body["advisory"]["note"]


def test_configure_restores_local_limits():
    settings.configure(True)
    settings.configure(False)
    from rowflow import ingestion, reference

    assert ingestion.MAX_ROWS_PER_TABLE == 250_000
    assert reference.MAX_EXPANDED_JOIN_ROWS == 2_000_000
    assert settings.PUBLIC_DEMO is False


# ------------------------------------------------------- frontend serving


@pytest.fixture()
def spa(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>RowFlow</title>", encoding="utf-8")
    (dist / "assets" / "app-123.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("do not serve", encoding="utf-8")
    application = FastAPI()

    @application.get("/api/health")
    def health():
        return {"status": "ok"}

    main.mount_frontend(application, dist)
    return TestClient(application)


def test_spa_serves_index_assets_and_client_routes(spa):
    index = spa.get("/")
    assert index.status_code == 200
    assert "<title>RowFlow</title>" in index.text
    assert index.headers["cache-control"] == "no-cache"
    asset = spa.get("/assets/app-123.js")
    assert asset.text == "console.log(1)"
    assert "immutable" in asset.headers["cache-control"]
    assert "<title>RowFlow</title>" in spa.get("/runs/some/client/route").text


def test_api_routes_win_and_unknown_api_paths_stay_json(spa):
    assert spa.get("/api/health").json() == {"status": "ok"}
    missing = spa.get("/api/nope")
    assert missing.status_code == 404
    assert missing.json()["detail"]["error"] == "not_found"


def test_spa_never_serves_files_outside_the_build(spa):
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/assets/../../secret.txt"):
        response = spa.get(path)
        assert "do not serve" not in response.text


def test_main_app_serves_the_built_frontend_when_present(client):
    if settings.static_dir() is None:
        pytest.skip("web/dist not built")
    response = client.get("/")
    assert response.status_code == 200
    assert "<div id=\"root\">" in response.text
    assert client.get("/api/health").json() == {"status": "ok"}
