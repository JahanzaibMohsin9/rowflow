"""Reusable composite action files and its Markdown summary formatter."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from rowflow import general_benchmarks, general_runs, general_sql

ROOT = Path(__file__).resolve().parents[2]


def load_summary():
    spec = importlib.util.spec_from_file_location(
        "action_summary", ROOT / ".github" / "action-summary.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_action_manifest_is_composite_and_exposes_both_modes():
    text = (ROOT / "action.yml").read_text(encoding="utf-8")
    assert "using: composite" in text
    for name in ("orders:", "items:", "payments:", "preset:", "contract:", "tables:", "query:"):
        assert name in text, name
    assert "rowflow.cli" in text
    assert ".github/action-summary.py" in text
    assert "GITHUB_STEP_SUMMARY" in (ROOT / ".github" / "action-summary.py").read_text(encoding="utf-8")


def test_action_preset_branch_forwards_optional_query():
    text = (ROOT / "action.yml").read_text(encoding="utf-8")
    start = text.index('if [ -n "$RF_PRESET" ]; then')
    end = text.index("else", start)
    preset_branch = text[start:end]
    assert '--preset "$RF_PRESET"' in preset_branch
    assert '--query "$RF_QUERY"' in preset_branch


def test_summary_formatter_renders_payment_general_and_presets():
    summary = load_summary()
    payment = summary.render(
        {
            "passed": False, "target": "naive_join", "source_cents": 70368,
            "reported_cents": 136046, "difference_cents": 65678, "mismatch_total": 2,
            "failed_checks": ["amount_per_order"],
            "mismatches": [{
                "order_id": "00042", "source_cents": 47878, "reported_cents": 95756,
                "difference_cents": 47878, "reason": "payment total differs",
            }],
        },
        "payment",
    )
    assert "**Result:** FAIL · mode `payment` · target `naive_join`" in payment
    assert "| Drift (cents) | +65,678 |" in payment
    assert "| `00042` | 47,878 | 95,756 | +47,878 | payment total differs |" in payment

    general = summary.render(
        {
            "passed": True, "target": "query", "grain_keys": 600, "mismatch_total": 0,
            "failed_checks": [], "mismatches": [], "export": "/tmp/out.zip",
            "totals": {"credit_cents": {"expected": 6672199, "reported": 6672199, "difference": 0}},
        },
        "general",
    )
    assert "**Result:** PASS · mode `general` · target `query`" in general
    assert "| `credit_cents` | 6,672,199 | 6,672,199 | 0 |" in general
    assert "Verified bundle written to `/tmp/out.zip`." in general

    presets = summary.render(
        {"passed": True, "target": "presets", "presets": [
            {"preset": "saas_coalesce_zero", "passed": False, "mismatch_total": 235,
             "failed_checks": ["metric_per_key:paid_invoice_cents"]},
        ]},
        "general",
    )
    assert "| `saas_coalesce_zero` | yes | 235 | metric_per_key:paid_invoice_cents |" in presets


def test_ci_contract_fixture_matches_the_saas_domain_and_verifies():
    contract = json.loads((ROOT / ".github" / "ci-contract.json").read_text(encoding="utf-8"))
    bench = general_benchmarks.generate("saas_arr")
    assert contract == bench.contract
    run = general_runs.build_general_run(bench.files, contract)
    try:
        good = """WITH inv AS (SELECT account_id, SUM(CAST(amount_usd AS DECIMAL(18,2))*100) AS v FROM invoices WHERE status='paid' GROUP BY account_id),
cr AS (SELECT account_id, SUM(CAST(amount_usd AS DECIMAL(18,2))*100) AS v FROM credits GROUP BY account_id)
SELECT a.account_id, a.tier, a.region, inv.v AS paid_invoice_cents, cr.v AS credit_cents
FROM accounts a LEFT JOIN inv ON inv.account_id=a.account_id LEFT JOIN cr ON cr.account_id=a.account_id"""
        assert general_sql.check_general_sql(run, good)["passed"] is True
    finally:
        run.close()


def test_ci_workflow_runs_selftest_with_action_and_mcp_smoke():
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    for needle in ("selftest:", "eval_race --dry-run", "rowflow.mcp_server", "uses: ./",
                   "check-general --preset saas_arr", "--break-one", "action-drift"):
        assert needle in text, needle
