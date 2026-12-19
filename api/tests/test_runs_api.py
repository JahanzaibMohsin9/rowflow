from __future__ import annotations

from conftest import post_run, post_run_preview

from rowflow import ingestion, main
from rowflow import reference as reference_mod


def create(client, prefix="basic", **form):
    response = post_run(client, prefix, **form)
    assert response.status_code == 201, response.text
    return response.json()


def checks_by_name(report):
    return {c["name"]: c for c in report["checks"]}


def test_create_run_returns_counts_source_and_baseline(client):
    data = create(client)
    assert data["metric"] == "payments_per_order"
    assert data["currency"] == "BRL"
    assert data["counts"] == {
        "orders": 5,
        "items": 7,
        "payments": 6,
        "estimated_joined_rows": 11,
    }
    assert data["source"]["payment_records"] == 6
    assert data["source"]["payment_cents"] == 70368
    assert data["source"]["orders_without_items"] == 1
    assert data["source"]["orders_without_payments"] == 1
    assert data["source"]["orders_with_equal_payment_amounts"] == 1
    assert data["blocked"] is None
    baseline = data["baseline"]
    assert baseline["strategy"] == "naive_join"
    assert baseline["provenance"] == "built_in"
    assert baseline["totals"]["reported_cents"] == 136046
    assert baseline["totals"]["difference_cents"] == 65678
    assert baseline["passed"] is False
    assert [s["key"] for s in data["strategies"]] == [
        "naive_join",
        "distinct_amounts",
        "group_children",
    ]
    kinds = {w["kind"]: w for w in data["warnings"]}
    assert kinds["orders_without_items"]["sample"] == ["C-9"]
    assert kinds["orders_without_payments"]["sample"] == ["D-1"]
    assert kinds["equal_payment_amounts"]["sample"] == ["00042"]
    assert "SELECT" in baseline["sql"]


def test_orders_listing_filters_and_ordering(client):
    run_id = create(client)["run_id"]
    page = client.get(
        f"/api/runs/{run_id}/orders",
        params={"strategy": "naive_join", "filter": "changed"},
    ).json()
    assert page["total"] == 2
    assert page["mismatch_count"] == 2
    assert [o["order_id"] for o in page["orders"]] == ["00042", "A-103"]
    first = page["orders"][0]
    assert first["source_cents"] == 47878
    assert first["reported_cents"] == 95756
    assert first["difference_cents"] == 47878
    assert first["equal_amounts"] is True
    assert first["items"] == 2 and first["payments"] == 2
    assert first["key"] != "00042"  # opaque key, not the source ID

    equal = client.get(
        f"/api/runs/{run_id}/orders",
        params={"strategy": "naive_join", "filter": "equal_payments"},
    ).json()
    assert [o["order_id"] for o in equal["orders"]] == ["00042"]

    missing = client.get(
        f"/api/runs/{run_id}/orders",
        params={"strategy": "naive_join", "filter": "missing"},
    ).json()
    # Missing covers BOTH no item rows (C-9) and no payment records (D-1).
    assert [o["order_id"] for o in missing["orders"]] == ["C-9", "D-1"]
    d1 = next(o for o in missing["orders"] if o["order_id"] == "D-1")
    assert d1["source_cents"] is None
    assert d1["reported_cents"] is None
    assert d1["missing_payments"] is True


def test_orders_listing_pagination_with_cursor(client):
    run_id = create(client)["run_id"]
    first = client.get(
        f"/api/runs/{run_id}/orders",
        params={"strategy": "naive_join", "filter": "changed", "limit": 1},
    ).json()
    assert len(first["orders"]) == 1
    assert first["orders"][0]["order_id"] == "00042"
    assert first["next_cursor"]
    second = client.get(
        f"/api/runs/{run_id}/orders",
        params={
            "strategy": "naive_join",
            "filter": "changed",
            "limit": 1,
            "cursor": first["next_cursor"],
        },
    ).json()
    assert [o["order_id"] for o in second["orders"]] == ["A-103"]
    assert second["next_cursor"] is None


def test_bad_cursor_and_bad_strategy_rejected(client):
    run_id = create(client)["run_id"]
    bad = client.get(
        f"/api/runs/{run_id}/orders", params={"cursor": "!!!not-a-cursor"}
    )
    assert bad.status_code == 422
    bad_strategy = client.get(
        f"/api/runs/{run_id}/orders", params={"strategy": "drop_table"}
    )
    assert bad_strategy.status_code == 422


def test_order_trace_shows_source_rows_pairs_and_plans(client):
    run_id = create(client)["run_id"]
    page = client.get(
        f"/api/runs/{run_id}/orders",
        params={"strategy": "naive_join", "filter": "equal_payments"},
    ).json()
    key = page["orders"][0]["key"]
    trace = client.get(f"/api/runs/{run_id}/orders/{key}").json()
    assert trace["order_id"] == "00042"
    src = trace["source"]
    assert src["orders_csv_row"] == 1
    assert src["item_csv_rows"] == [1, 2]
    assert src["payment_csv_rows"] == [1, 2]
    assert src["item_ids"] == ["1", "2"]
    assert src["paid_cents"] == 47878
    assert trace["join"]["pair_count"] == 4
    assert trace["join"]["truncated"] is False
    assert len(trace["join"]["pairs"]) == 4
    plans = {p["strategy"]: p for p in trace["plans"]}
    assert plans["naive_join"]["reported_cents"] == 95756
    assert plans["distinct_amounts"]["reported_cents"] == 23939
    assert plans["group_children"]["reported_cents"] == 47878
    naive_copies = plans["naive_join"]["payment_copies"]
    assert [c["copies"] for c in naive_copies] == [2, 2]
    distinct_copies = plans["distinct_amounts"]["payment_copies"]
    assert [c["copies"] for c in distinct_copies] == [1, 0]
    grouped_copies = plans["group_children"]["payment_copies"]
    assert [c["copies"] for c in grouped_copies] == [1, 1]


def test_unknown_order_key_returns_422(client):
    run_id = create(client)["run_id"]
    response = client.get(f"/api/runs/{run_id}/orders/deadbeefdeadbeef")
    assert response.status_code == 422


def test_compare_grouped_passes_and_distinct_fails_on_equal_amounts(client):
    run_id = create(client)["run_id"]
    response = client.post(
        f"/api/runs/{run_id}/compare",
        json={"strategies": ["distinct_amounts", "group_children"]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["advisory"] is None
    results = {r["strategy"]: r for r in body["results"]}
    assert results["group_children"]["passed"] is True
    assert results["group_children"]["totals"]["reported_cents"] == 70368
    assert results["group_children"]["totals"]["difference_cents"] == 0
    distinct = results["distinct_amounts"]
    assert distinct["passed"] is False
    assert checks_by_name(distinct)["amount_per_order"]["sample_ids"] == ["00042"]
    assert distinct["totals"]["reported_cents"] == 46429
    assert distinct["totals"]["difference_cents"] == -23939
    assert distinct["elapsed_ms"] >= 0
    # The baseline error stays available for comparison.
    naive = client.get(
        f"/api/runs/{run_id}/orders", params={"strategy": "naive_join", "filter": "all"}
    ).json()
    assert naive["mismatch_count"] == 2


def test_compare_rejects_unknown_strategy(client):
    run_id = create(client)["run_id"]
    response = client.post(
        f"/api/runs/{run_id}/compare", json={"strategies": ["raw_sql"]}
    )
    assert response.status_code == 422


def test_clean_run_passes_all_strategies(client):
    run_id = create(client, "clean")["run_id"]
    body = client.post(
        f"/api/runs/{run_id}/compare",
        json={"strategies": ["naive_join", "distinct_amounts", "group_children"]},
    ).json()
    for result in body["results"]:
        assert result["passed"] is True, result
        assert result["totals"]["difference_cents"] == 0


def test_missing_payment_stays_null_and_zero_stays_zero(client):
    data = create(client, "missing_zero")
    assert data["source"]["payment_cents"] == 0
    assert data["source"]["orders_without_payments"] == 1
    run_id = data["run_id"]
    page = client.get(
        f"/api/runs/{run_id}/orders", params={"strategy": "group_children"}
    ).json()
    rows = {o["order_id"]: o for o in page["orders"]}
    assert rows["MZ-1"]["reported_cents"] == 0
    assert rows["MZ-2"]["reported_cents"] is None
    assert rows["MZ-2"]["missing_payments"] is True
    assert page["mismatch_count"] == 0
    body = client.post(
        f"/api/runs/{run_id}/compare",
        json={"strategies": ["naive_join", "distinct_amounts", "group_children"]},
    ).json()
    assert all(r["passed"] for r in body["results"])


def test_orphan_child_blocks_verification_but_exposes_evidence(client):
    data = create(client, "orphan")
    assert data["blocked"] == "orphan_children"
    warning = next(w for w in data["warnings"] if w["kind"] == "orphan_children")
    assert warning["count"] == 1
    assert warning["payment_count"] == 1
    assert any("GHOST-9" in s for s in warning["sample"])
    response = client.post(
        f"/api/runs/{data['run_id']}/compare",
        json={"strategies": ["group_children"]},
    )
    assert response.status_code == 409
    assert response.json()["detail"]["error"] == "run_blocked"


def test_duplicate_payment_identity_returns_422_with_rows(client):
    response = post_run(client, "dup_payment")
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["error"] == "invalid_input"
    assert detail["file"] == "payments"
    assert detail["row"] == 2
    assert detail["first_seen_row"] == 1
    assert "DP-1" not in response.text  # no raw cell contents in errors


def test_bad_amount_returns_422_with_location(client):
    response = post_run(client, "bad_amount")
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["file"] == "payments"
    assert detail["row"] == 1
    assert detail["column"] == "payment_value"
    assert "12.345" not in response.text


def test_blank_key_returns_422_with_row(client):
    response = post_run(client, "blank_key")
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["file"] == "items"
    assert detail["row"] == 2


def test_unsupported_metric_and_currency_rejected(client):
    assert post_run(client, "basic", metric="revenue").status_code == 422
    # USD/EUR/GBP are now supported (see test_currency_and_benchmark.py);
    # anything outside the supported list is still refused.
    response = post_run(client, "basic", currency="JPY")
    assert response.status_code == 422
    assert response.json()["detail"]["expected"] == ["BRL", "USD", "EUR", "GBP"]


def test_expansion_limit_returns_413(client, monkeypatch):
    monkeypatch.setattr(reference_mod, "MAX_EXPANDED_JOIN_ROWS", 5)
    response = post_run(client, "basic")
    assert response.status_code == 413
    assert response.json()["detail"]["error"] == "too_large"


def test_row_limit_returns_413(client, monkeypatch):
    monkeypatch.setattr(ingestion, "MAX_ROWS_PER_TABLE", 3)
    response = post_run(client, "basic")
    assert response.status_code == 413


def test_file_size_limit_returns_413(client, monkeypatch):
    monkeypatch.setattr(main, "MAX_FILE_BYTES", 10)
    response = post_run(client, "basic")
    assert response.status_code == 413
    assert response.json()["detail"]["error"] == "too_large"


def test_delete_run_discards_and_cleans_up(client):
    run_id = create(client)["run_id"]
    assert client.delete(f"/api/runs/{run_id}").status_code == 204
    assert client.get(f"/api/runs/{run_id}/orders").status_code == 404
    assert client.delete(f"/api/runs/{run_id}").status_code == 404


def test_unknown_run_returns_404(client):
    assert client.get("/api/runs/doesnotexist/orders").status_code == 404
    response = client.post(
        "/api/runs/doesnotexist/compare", json={"strategies": ["group_children"]}
    )
    assert response.status_code == 404


def test_expired_run_returns_410(client):
    run_id = create(client)["run_id"]
    main.store.ttl_seconds = -1
    try:
        response = client.get(f"/api/runs/{run_id}/orders")
        assert response.status_code == 410
        assert response.json()["detail"]["error"] == "run_expired"
    finally:
        main.store.ttl_seconds = 30 * 60


def test_explicit_mapping_accepted_through_upload(client):
    mapping = (
        '{"orders": {"order_id": "order_id"},'
        ' "items": {"order_id": "order_id", "item_id": "order_item_id"},'
        ' "payments": {"order_id": "order_id", "payment_id": "payment_sequential",'
        ' "amount": "payment_value"}}'
    )
    data = create(client, mapping=mapping)
    assert data["mapping"]["payments"]["amount"] == "payment_value"


def test_preview_reports_mapping_without_creating_a_run(client):
    from rowflow import main

    before = len(main.store)
    response = post_run_preview(client, "basic")
    assert response.status_code == 200
    assert response.json()["mapping"] == {
        "orders": {"order_id": "order_id"},
        "items": {"order_id": "order_id", "item_id": "order_item_id"},
        "payments": {
            "order_id": "order_id",
            "payment_id": "payment_sequential",
            "amount": "payment_value",
        },
    }
    assert len(main.store) == before


def test_search_is_server_side_before_pagination(client):
    run_id = create(client)["run_id"]
    # Under group_children every order has zero difference, so the default
    # "changed" filter is empty; search must still find the order.
    client.post(
        f"/api/runs/{run_id}/compare", json={"strategies": ["group_children"]}
    )
    page = client.get(
        f"/api/runs/{run_id}/orders",
        params={"strategy": "group_children", "filter": "changed", "search": "0004"},
    ).json()
    assert page["total"] == 0  # filter still applies
    page = client.get(
        f"/api/runs/{run_id}/orders",
        params={"strategy": "group_children", "filter": "all", "search": "0004"},
    ).json()
    assert [o["order_id"] for o in page["orders"]] == ["00042"]
    assert page["search"] == "0004"
    assert page["mismatch_count"] == 0  # global count for the strategy
    # Case-insensitive substring match.
    page = client.get(
        f"/api/runs/{run_id}/orders",
        params={"strategy": "naive_join", "filter": "all", "search": "a-1"},
    ).json()
    assert [o["order_id"] for o in page["orders"]] == ["A-103"]


def test_search_paginates_with_cursor(client):
    run_id = create(client, "clean")["run_id"]
    first = client.get(
        f"/api/runs/{run_id}/orders",
        params={"strategy": "naive_join", "filter": "all", "search": "cl-", "limit": 1},
    ).json()
    assert first["total"] == 2 and len(first["orders"]) == 1
    assert first["next_cursor"]
    second = client.get(
        f"/api/runs/{run_id}/orders",
        params={
            "strategy": "naive_join",
            "filter": "all",
            "search": "cl-",
            "limit": 1,
            "cursor": first["next_cursor"],
        },
    ).json()
    assert len(second["orders"]) == 1
    assert second["orders"][0]["order_id"] != first["orders"][0]["order_id"]
    assert second["next_cursor"] is None


def test_missing_filter_covers_missing_items_and_missing_payments(client):
    run_id = create(client)["run_id"]
    page = client.get(
        f"/api/runs/{run_id}/orders",
        params={"strategy": "naive_join", "filter": "missing"},
    ).json()
    ids = {o["order_id"] for o in page["orders"]}
    assert ids == {"C-9", "D-1"}  # C-9 has no items, D-1 has no payments
    assert page["total"] == 2
    # The mismatch count is the strategy-wide count, not the filtered count.
    assert page["mismatch_count"] == 2


def test_filtered_total_is_distinct_from_mismatch_count(client):
    run_id = create(client)["run_id"]
    page = client.get(
        f"/api/runs/{run_id}/orders",
        params={"strategy": "naive_join", "filter": "equal_payments"},
    ).json()
    assert page["total"] == 1  # only 00042 matches the filter
    assert page["mismatch_count"] == 2  # 00042 and A-103 are mismatched overall


def test_trace_bounds_pairs_for_high_multiplicity_order(client):
    rows_items = "\n".join(f"HM-1,{i}" for i in range(1, 21))
    rows_payments = "\n".join(f"HM-1,{i},{i}.00" for i in range(1, 26))
    response = client.post(
        "/api/runs",
        files={
            "orders": ("o.csv", b"order_id\nHM-1\n", "text/csv"),
            "items": (
                "i.csv",
                f"order_id,item_id\n{rows_items}\n".encode(),
                "text/csv",
            ),
            "payments": (
                "p.csv",
                f"order_id,payment_id,amount\n{rows_payments}\n".encode(),
                "text/csv",
            ),
        },
    )
    assert response.status_code == 201, response.text
    run_id = response.json()["run_id"]
    key = client.get(f"/api/runs/{run_id}/orders").json()["orders"][0]["key"]
    trace = client.get(f"/api/runs/{run_id}/orders/{key}").json()
    assert trace["join"]["pair_count"] == 500  # 20 items x 25 payments
    assert len(trace["join"]["pairs"]) == 400  # bounded
    assert trace["join"]["truncated"] is True
    assert trace["source"]["paid_cents"] == 32500  # 1..25 BRL in cents


def test_trace_reuses_cached_strategy_rows(client, monkeypatch):
    from rowflow import reports as reports_mod

    run_id = create(client)["run_id"]
    client.post(
        f"/api/runs/{run_id}/compare",
        json={"strategies": ["distinct_amounts", "group_children"]},
    )
    key = client.get(f"/api/runs/{run_id}/orders").json()["orders"][0]["key"]
    # After the compare, every strategy's rows are cached on the run: a
    # trace must not re-run any full scan.
    def boom(*args, **kwargs):
        raise AssertionError("trace re-ran a strategy query")

    monkeypatch.setattr(reports_mod, "query", boom)
    trace = client.get(f"/api/runs/{run_id}/orders/{key}")
    assert trace.status_code == 200
    assert len(trace.json()["plans"]) == 3


def test_preview_rejects_ambiguous_mapping_without_creating_a_run(client):
    from rowflow import main

    before = len(main.store)
    response = client.post(
        "/api/runs/preview",
        files={
            "orders": ("o.csv", b"order_id\nX-1\n", "text/csv"),
            "items": ("i.csv", b"order_id,order_item_id,item_id\nX-1,1,1\n", "text/csv"),
            "payments": (
                "p.csv",
                b"order_id,payment_sequential,payment_value\nX-1,1,1.00\n",
                "text/csv",
            ),
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"]["error"] == "invalid_input"
    assert len(main.store) == before
