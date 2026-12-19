"""Stdio JSON-RPC MCP server: subprocess integration tests (offline only)
plus in-process mocked live-race tests. No paid calls are ever made."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

from test_general_oracle import TINY_CONTRACT, TINY_FILES
from test_general_sql import GOOD as TINY_GOOD

from rowflow import advisor, general_benchmarks, mcp_server, repair_race

API_DIR = Path(__file__).resolve().parent.parent
ROOT = API_DIR.parent

CANON = {
    "saas_arr": """WITH inv AS (SELECT account_id, SUM(CAST(amount_usd AS DECIMAL(18,2))*100) AS v FROM invoices WHERE status='paid' GROUP BY account_id),
cr AS (SELECT account_id, SUM(CAST(amount_usd AS DECIMAL(18,2))*100) AS v FROM credits GROUP BY account_id)
SELECT a.account_id, a.tier, a.region, inv.v AS paid_invoice_cents, cr.v AS credit_cents
FROM accounts a LEFT JOIN inv ON inv.account_id=a.account_id LEFT JOIN cr ON cr.account_id=a.account_id""",
    "ad_roas": """WITH sp AS (SELECT campaign_id, SUM(CAST(spend_usd AS DECIMAL(18,2))*100) AS v FROM ad_spend GROUP BY campaign_id),
cv AS (SELECT campaign_id, SUM(CAST(revenue_usd AS DECIMAL(18,2))*100) AS v FROM conversions GROUP BY campaign_id)
SELECT c.campaign_id, c.channel, sp.v AS spend_cents, cv.v AS revenue_cents
FROM campaigns c LEFT JOIN sp ON sp.campaign_id=c.campaign_id LEFT JOIN cv ON cv.campaign_id=c.campaign_id""",
    "health_claims": """WITH cl AS (SELECT patient_id, SUM(CAST(paid_usd AS DECIMAL(18,2))*100) AS v FROM claims WHERE status='approved' GROUP BY patient_id)
SELECT p.patient_id, p.plan_code, cl.v AS approved_claim_cents
FROM patients p LEFT JOIN cl ON cl.patient_id=p.patient_id""",
}


def preset_sql(domain: str, key: str) -> str:
    return next(p["sql"] for p in general_benchmarks.generate(domain).presets if p["key"] == key)


def mcp_session(messages: list[dict | str], timeout: int = 180):
    env = {**os.environ, "FIREWORKS_API_KEY": ""}
    lines = [m if isinstance(m, str) else json.dumps(m) for m in messages]
    proc = subprocess.Popen(
        [sys.executable, "-m", "rowflow.mcp_server"],
        cwd=API_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", env=env,
    )
    out, err = proc.communicate("\n".join(lines) + "\n", timeout=timeout)
    responses = [json.loads(line) for line in out.splitlines() if line.strip()]
    return proc.returncode, responses, err


def req(msg_id: int, method: str, params: dict | None = None) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}


def call(msg_id: int, name: str, arguments: dict) -> dict:
    return req(msg_id, "tools/call", {"name": name, "arguments": arguments})


def tool_payload(response: dict) -> tuple[dict, bool]:
    result = response["result"]
    return json.loads(result["content"][0]["text"]), bool(result.get("isError"))


def test_initialize_ping_tools_list_and_notifications():
    code, responses, err = mcp_session(
        [
            req(1, "initialize", {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1"},
            }),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            req(2, "ping"),
            req(3, "tools/list"),
        ]
    )
    assert code == 0, err
    # notifications/initialized produces no response
    assert [r["id"] for r in responses] == [1, 2, 3]
    init = responses[0]["result"]
    assert init["protocolVersion"] == "2025-06-18"
    assert init["serverInfo"]["name"] == "rowflow"
    assert "tools" in init["capabilities"]
    assert responses[1]["result"] == {}
    tools = responses[2]["result"]["tools"]
    assert [t["name"] for t in tools] == [
        "rowflow_list_benchmarks", "rowflow_check_sql",
        "rowflow_race_repair", "rowflow_export_bundle",
    ]
    by_name = {t["name"]: t for t in tools}
    assert by_name["rowflow_check_sql"]["inputSchema"]["required"] == ["sql"]
    assert by_name["rowflow_race_repair"]["inputSchema"]["properties"]["allow_live"]["default"] is False
    assert by_name["rowflow_export_bundle"]["inputSchema"]["required"] == ["sql", "output_path"]
    assert all(t["description"] for t in tools)


def test_unknown_method_parse_error_and_unknown_tool():
    code, responses, _ = mcp_session(
        [
            req(1, "does/not/exist"),
            "{not valid json",
            call(2, "rowflow_nope", {}),
        ]
    )
    assert code == 0
    assert responses[0]["error"]["code"] == -32601
    assert responses[1]["error"]["code"] == -32700 and responses[1]["id"] is None
    payload, is_error = tool_payload(responses[2])
    assert is_error and "unknown tool" in payload["error"]


def test_list_benchmarks_returns_payment_and_three_domains():
    code, responses, _ = mcp_session([call(1, "rowflow_list_benchmarks", {})])
    assert code == 0
    payload, is_error = tool_payload(responses[0])
    assert not is_error
    assert payload["payment"]["key"] == "payments_2000_usd"
    assert [d["key"] for d in payload["general"]] == ["saas_arr", "ad_roas", "health_claims"]
    for domain in payload["general"]:
        assert len(domain["presets"]) == 3
        assert domain["contract"]["grain_key"]


def test_check_sql_passes_valid_query_and_catches_broken_ones():
    broken = preset_sql("saas_arr", "saas_coalesce_zero")
    fanout = preset_sql("ad_roas", "roas_double_fanout")
    code, responses, _ = mcp_session(
        [
            call(1, "rowflow_check_sql", {"domain": "saas_arr", "sql": CANON["saas_arr"]}),
            call(2, "rowflow_check_sql", {"domain": "saas_arr", "sql": broken}),
            call(3, "rowflow_check_sql", {"domain": "ad_roas", "sql": fanout, "max_mismatches": 3}),
        ]
    )
    assert code == 0
    good, err1 = tool_payload(responses[0])
    assert not err1 and good["passed"] is True and good["mismatch_total"] == 0
    assert good["failed_checks"] == []
    assert good["totals"]["paid_invoice_cents"]["difference"] == 0

    coal, err2 = tool_payload(responses[1])
    assert not err2 and coal["passed"] is False
    assert coal["totals"]["paid_invoice_cents"]["difference"] == 0  # $0.00 drift
    assert "metric_per_key:paid_invoice_cents" in [c["check"] for c in coal["failed_checks"]]
    assert coal["worst_mismatches"]
    assert "NULL" in coal["worst_mismatches"][0]["reason"]

    fan, err3 = tool_payload(responses[2])
    assert not err3 and fan["passed"] is False
    assert fan["totals"]["spend_cents"]["difference"] > 0
    assert len(fan["worst_mismatches"]) == 3  # max_mismatches respected


def test_check_sql_with_arbitrary_csv_files_and_contract(tmp_path):
    tables = []
    for name, content in TINY_FILES.items():
        path = tmp_path / name
        path.write_bytes(content)
        tables.append({"name": name[:-4], "path": str(path)})
    broken = TINY_GOOD.replace("COALESCE", "COALESCE")  # sanity: GOOD passes
    coalesce = """WITH inv AS (
  SELECT account_id, SUM(CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS v
  FROM invoices WHERE status = 'paid' GROUP BY account_id
),
cr AS (
  SELECT account_id, SUM(CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS v
  FROM credits GROUP BY account_id
)
SELECT a.account_id, a.tier, a.region,
       COALESCE(inv.v, 0) AS paid_invoice_cents, COALESCE(cr.v, 0) AS credit_cents
FROM accounts a LEFT JOIN inv ON inv.account_id = a.account_id
LEFT JOIN cr ON cr.account_id = a.account_id"""
    code, responses, _ = mcp_session(
        [
            call(1, "rowflow_check_sql", {"sql": broken, "contract": TINY_CONTRACT, "tables": tables}),
            call(2, "rowflow_check_sql", {"sql": coalesce, "contract": TINY_CONTRACT, "tables": tables}),
            call(3, "rowflow_check_sql", {"sql": broken}),  # neither domain nor contract/tables
        ]
    )
    assert code == 0
    good, err1 = tool_payload(responses[0])
    assert not err1 and good["passed"] is True and good["grain_key"] == "account_id"
    bad, err2 = tool_payload(responses[1])
    assert not err2 and bad["passed"] is False and bad["worst_mismatches"][0]["grain_key"] == "003"
    _, err3 = tool_payload(responses[2])
    assert err3


def test_unsafe_ddl_and_dml_are_refused_without_touching_tables():
    code, responses, _ = mcp_session(
        [
            call(1, "rowflow_check_sql", {"domain": "saas_arr", "sql": "DROP TABLE accounts"}),
            call(2, "rowflow_check_sql", {"domain": "saas_arr", "sql": "DELETE FROM invoices"}),
            call(3, "rowflow_check_sql", {
                "domain": "saas_arr",
                "sql": "SELECT * FROM read_csv('C:/Windows/win.ini')",
            }),
            call(4, "rowflow_check_sql", {"domain": "saas_arr", "sql": CANON["saas_arr"]}),
        ]
    )
    assert code == 0
    for i in range(3):
        payload, is_error = tool_payload(responses[i])
        assert is_error, payload
        assert "error" in payload
    good, err = tool_payload(responses[3])
    assert not err and good["passed"] is True


def test_offline_race_returns_labelled_recorded_replay():
    sql = preset_sql("saas_arr", "saas_where_on_left_join")
    code, responses, _ = mcp_session(
        [
            call(1, "rowflow_race_repair", {"domain": "saas_arr", "sql": sql}),
            call(2, "rowflow_race_repair", {"domain": "saas_arr", "sql": sql, "allow_live": False}),
            call(3, "rowflow_race_repair", {"domain": "saas_arr", "sql": CANON["saas_arr"]}),
        ]
    )
    assert code == 0
    payload, is_error = tool_payload(responses[0])
    assert not is_error
    assert payload["source"] == "recorded_replay" and payload["live"] is False
    assert "not a live call" in payload["note"]
    assert payload["preset"] == "saas_where_on_left_join"
    assert payload["race"]["status"] == "verified"
    assert payload["race"]["final_sql"]
    assert len(payload["race"]["rounds"]) == 4
    assert payload["initial_mismatch_count"] == 409
    payload2, _ = tool_payload(responses[1])
    assert payload2["source"] == "recorded_replay"
    # A non-preset SQL has no recorded receipt: offline mode refuses to invent one.
    payload3, is_error3 = tool_payload(responses[2])
    assert is_error3 and "allow_live=true" in payload3["error"]


def test_export_bundle_writes_only_when_verified(tmp_path):
    target = tmp_path / "out" / "bundle.zip"
    broken_target = tmp_path / "out" / "broken.zip"
    code, responses, _ = mcp_session(
        [
            call(1, "rowflow_export_bundle", {
                "domain": "health_claims", "sql": CANON["health_claims"], "output_path": str(target),
            }),
            call(2, "rowflow_export_bundle", {
                "domain": "health_claims",
                "sql": preset_sql("health_claims", "claims_multi_hop_fanout"),
                "output_path": str(broken_target),
            }),
        ]
    )
    assert code == 0
    payload, is_error = tool_payload(responses[0])
    assert not is_error and payload["passed"] is True
    assert target.is_file()
    with zipfile.ZipFile(target) as bundle:
        assert set(bundle.namelist()) == {
            "repaired.sql", "assert_conservation.sql", "reconciliation_report.json"
        }
        report = json.loads(bundle.read("reconciliation_report.json"))
        assert report["kind"] == "general_conservation"
    bad, is_error2 = tool_payload(responses[1])
    assert is_error2 and "nothing was written" in bad["error"]
    assert not broken_target.exists()


def test_mcp_json_config_points_at_the_stdio_server():
    config = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))
    server = config["mcpServers"]["rowflow"]
    assert server["command"] == "uv"
    assert "rowflow.mcp_server" in server["args"]


# ------------------------------------------------- mocked live race (in-process)


def test_live_race_path_is_used_only_with_explicit_allow_live(monkeypatch):
    captured = {}

    async def fake_race(run, sql, max_rounds=2, **kwargs):
        captured["sql"] = sql
        captured["max_rounds"] = max_rounds
        return repair_race.RaceOut(
            status="verified",
            note="Lane 2 verified by the oracle in round 1",
            final_sql=CANON["saas_arr"],
            winning_lane=2, winning_round=1, wall_ms=1200, sum_lane_ms=4000,
            first_pass_ms=900, model="served-glm",
            rounds=[repair_race.LaneReceipt(
                round=1, lane=2, strategy="Filter & NULL-Preservation Specialist",
                model="served-glm", requested_model="glm-5p3", served_model="served-glm",
                elapsed_ms=900, passed=True, mismatch_count=0, sql=CANON["saas_arr"],
            )],
        )

    monkeypatch.setattr(advisor, "load_api_key", lambda: "test-key-not-real")
    monkeypatch.setattr(repair_race, "race", fake_race)
    sql = preset_sql("saas_arr", "saas_where_on_left_join")

    result = mcp_server.call_tool("rowflow_race_repair".replace("repair", "repair"), {})
    assert result["isError"]  # unknown tool name stays an error

    live = mcp_server.call_tool(
        "rowflow_race_repair", {"domain": "saas_arr", "sql": sql, "allow_live": True}
    )
    payload = json.loads(live["content"][0]["text"])
    assert payload["source"] == "live"
    assert payload["race"]["status"] == "verified"
    assert payload["race"]["winning_lane"] == 2
    assert captured["sql"] == sql and captured["max_rounds"] == 2

    # Default (allow_live absent) never reaches the provider.
    captured.clear()
    offline = mcp_server.call_tool("rowflow_race_repair", {"domain": "saas_arr", "sql": sql})
    offline_payload = json.loads(offline["content"][0]["text"])
    assert offline_payload["source"] == "recorded_replay"
    assert captured == {}


def test_allow_live_without_a_key_makes_no_call(monkeypatch):
    monkeypatch.setattr(advisor, "load_api_key", lambda: None)

    async def must_not_run(*args, **kwargs):
        raise AssertionError("provider must not be called without a key")

    monkeypatch.setattr(repair_race, "race", must_not_run)
    result = mcp_server.call_tool(
        "rowflow_race_repair",
        {"domain": "ad_roas", "sql": preset_sql("ad_roas", "roas_double_fanout"), "allow_live": True},
    )
    payload = json.loads(result["content"][0]["text"])
    assert payload["status"] == "unavailable" and payload["rounds"] == []
