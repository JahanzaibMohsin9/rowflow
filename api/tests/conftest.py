"""Shared test helpers: fixture loader and a client with a clean store."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def fx(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@pytest.fixture()
def client():
    from rowflow.main import app, store

    store.clear()
    with TestClient(app) as test_client:
        yield test_client
    store.clear()


def post_run(client: TestClient, prefix: str, **form: str) -> object:
    return client.post(
        "/api/runs",
        files={
            "orders": (f"{prefix}_orders.csv", fx(f"{prefix}_orders.csv"), "text/csv"),
            "items": (f"{prefix}_items.csv", fx(f"{prefix}_items.csv"), "text/csv"),
            "payments": (
                f"{prefix}_payments.csv",
                fx(f"{prefix}_payments.csv"),
                "text/csv",
            ),
        },
        data=form,
    )


def post_run_preview(client: TestClient, prefix: str, **form: str) -> object:
    return client.post(
        "/api/runs/preview",
        files={
            "orders": (f"{prefix}_orders.csv", fx(f"{prefix}_orders.csv"), "text/csv"),
            "items": (f"{prefix}_items.csv", fx(f"{prefix}_items.csv"), "text/csv"),
            "payments": (
                f"{prefix}_payments.csv",
                fx(f"{prefix}_payments.csv"),
                "text/csv",
            ),
        },
        data=form,
    )
