"""Upgrade 3: rowflow.check, rowflow.replay and rowflow.benchmark CLIs."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from conftest import FIXTURES
from test_general_oracle import TINY_CONTRACT, TINY_FILES
from test_general_sql import BROKEN_COALESCE
from test_general_sql import GOOD as TINY_GOOD

from rowflow import benchmark, check, check_general, cli, custom_sql, replay
from rowflow.strategies import STRATEGIES

API_DIR = Path(__file__).resolve().parent.parent


def fixture_args(prefix: str = "basic") -> list[str]:
    return [
        "--orders", str(FIXTURES / f"{prefix}_orders.csv"),
        "--items", str(FIXTURES / f"{prefix}_items.csv"),
        "--payments", str(FIXTURES / f"{prefix}_payments.csv"),
    ]


def copy_fixture(prefix: str, folder: Path, names=("orders", "items", "payments")) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for role, name in zip(("orders", "items", "payments"), names, strict=True):
        shutil.copy(FIXTURES / f"{prefix}_{role}.csv", folder / f"{name}.csv")
    return folder


@pytest.fixture()
def basic_export(tmp_path) -> Path:
    bundle = tmp_path / "export.zip"
    assert check.main([*fixture_args(), "--export", str(bundle)]) == 0
    return bundle


# ------------------------------------------------------------------ check


def test_check_passes_on_group_children_and_writes_export(tmp_path, capsys):
    bundle = tmp_path / "out" / "export.zip"
    code = check.main([*fixture_args(), "--export", str(bundle)])
    out = capsys.readouterr().out
    assert code == 0
    assert "PASS" in out
    assert "source   R$ 703.68" in out
    assert "baseline original join +R$ 656.78 · 2 orders wrong" in out
    assert set(zipfile.ZipFile(bundle).namelist()) >= {"repaired.sql", "assert_conservation.sql"}


def test_check_fails_with_offending_ids_and_exact_diffs(capsys):
    code = check.main([*fixture_args(), "--strategy", "naive_join"])
    out = capsys.readouterr().out
    assert code == 1
    assert "FAIL     2 offending order(s)" in out
    lines = [line for line in out.splitlines() if line.startswith("  ")]
    assert lines[0].startswith("  00042\tsource R$ 478.78\treported R$ 957.56\tdiff +R$ 478.78")
    assert lines[1].startswith("  A-103\tsource R$ 89.00\treported R$ 267.00\tdiff +R$ 178.00")


def test_check_query_names_the_unpaid_order_hidden_by_coalesce(tmp_path, capsys):
    sql = tmp_path / "report.sql"
    preset = next(p for p in custom_sql.PRESETS if p["key"] == "coalesce_zero")
    sql.write_text(preset["sql"], encoding="utf-8")
    code = check.main([*fixture_args(), "--query", str(sql), "--json"])
    summary = json.loads(capsys.readouterr().out)
    assert code == 1
    assert summary["target"] == "query"
    assert summary["difference_cents"] == 0  # the grand total looks right…
    assert summary["failed_checks"] == ["amount_per_order"]  # …but D-1 is wrong
    assert summary["mismatches"][0]["order_id"] == "D-1"
    assert summary["mismatches"][0]["source_cents"] is None
    assert summary["mismatches"][0]["reported_cents"] == 0


def test_check_query_passes_for_a_correct_report(tmp_path):
    sql = tmp_path / "ok.sql"
    sql.write_text(STRATEGIES["group_children"].sql, encoding="utf-8")
    assert check.main([*fixture_args(), "--query", str(sql)]) == 0


def test_check_refuses_a_dangerous_query_as_an_input_error(tmp_path, capsys):
    sql = tmp_path / "bad.sql"
    sql.write_text("DROP TABLE payments", encoding="utf-8")
    assert check.main([*fixture_args(), "--query", str(sql)]) == 2
    assert "only a read-only SELECT" in capsys.readouterr().err


def test_check_on_orphans_fails_and_on_invalid_input_errors(capsys):
    assert check.main(fixture_args("orphan")) == 1
    assert "child rows reference orders" in capsys.readouterr().out
    assert check.main(fixture_args("bad_amount")) == 2
    assert capsys.readouterr().err.startswith("error: ")


def test_check_benchmark_in_usd(tmp_path, capsys):
    folder = tmp_path / "bench"
    assert benchmark.main(["--out", str(folder)]) == 0
    capsys.readouterr()
    args = [
        "--orders", str(folder / "orders.csv"),
        "--items", str(folder / "items.csv"),
        "--payments", str(folder / "payments.csv"),
        "--currency", "USD",
    ]
    assert check.main([*args, "--strategy", "distinct_amounts", "--json"]) == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["source_cents"] == 50470459
    assert summary["difference_cents"] == -2816127
    assert summary["mismatch_total"] == 230


def test_check_export_cannot_combine_with_query(tmp_path):
    with pytest.raises(SystemExit) as exc:
        check.main([*fixture_args(), "--query", "x.sql", "--export", str(tmp_path / "e.zip")])
    assert exc.value.code == 2


# ----------------------------------------------------------------- replay


def test_replay_passes_on_the_real_fixture_files(basic_export, tmp_path, capsys):
    folder = copy_fixture("basic", tmp_path / "csv")  # BOM, padded header, extras
    code = replay.main([str(basic_export), str(folder)])
    out = capsys.readouterr().out
    assert code == 0
    assert "loaded   5 orders · 7 item rows · 6 payment records" in out
    assert "PASS (0 failures)" in out


def test_replay_break_one_is_caught_live(basic_export, tmp_path, capsys):
    folder = copy_fixture("basic", tmp_path / "csv")
    code = replay.main([str(basic_export), str(folder), "--break-one"])
    out = capsys.readouterr().out
    assert code == 1
    assert "changed order 00042 from R$ 478.78 to R$ 478.79" in out
    assert "FAIL (1 failure)" in out
    assert "  00042\tpayment total differs from the source records" in out


def test_replay_accepts_other_file_names(basic_export, tmp_path, capsys):
    folder = copy_fixture("basic", tmp_path / "csv", names=("o", "i", "p"))
    code = replay.main(
        [str(basic_export), str(folder), "--orders", "o.csv", "--items", "i.csv",
         "--payments", "p.csv", "--json"]
    )
    summary = json.loads(capsys.readouterr().out)
    assert code == 0
    assert summary["counts"] == {"orders": 5, "items": 7, "payments": 6}
    assert summary["source_cents"] == summary["reported_cents"] == 70368


def test_replay_catches_a_broken_repair_query_in_the_bundle(basic_export, tmp_path, capsys):
    # Swap the exported view for the naive join: the assertion must name
    # exactly the inflated orders.
    with zipfile.ZipFile(basic_export) as original:
        files = {name: original.read(name) for name in original.namelist()}
    repaired = files["repaired.sql"].decode()
    head = repaired.split("CREATE VIEW reported AS\n")[0]
    files["repaired.sql"] = (
        head + "CREATE VIEW reported AS\n" + STRATEGIES["naive_join"].sql + ";\n"
    ).encode()
    broken = tmp_path / "broken.zip"
    with zipfile.ZipFile(broken, "w") as out:
        for name, data in files.items():
            out.writestr(name, data)
    folder = copy_fixture("basic", tmp_path / "csv")
    assert replay.main([str(broken), str(folder), "--json"]) == 1
    failures = json.loads(capsys.readouterr().out)["failures"]
    assert {f["order_id"] for f in failures} == {"00042", "A-103"}


def test_replay_benchmark_end_to_end(tmp_path, capsys):
    folder = tmp_path / "bench"
    benchmark.main(["--out", str(folder)])
    bundle = folder / "export.zip"
    assert check.main([
        "--orders", str(folder / "orders.csv"), "--items", str(folder / "items.csv"),
        "--payments", str(folder / "payments.csv"), "--currency", "USD",
        "--export", str(bundle),
    ]) == 0
    capsys.readouterr()
    assert replay.main([str(bundle), str(folder)]) == 0
    out = capsys.readouterr().out
    assert "source   $504,704.59" in out and "PASS (0 failures)" in out
    assert replay.main([str(bundle), str(folder), "--break-one"]) == 1
    broken = capsys.readouterr().out
    assert "0000001" in broken and "reported $504,704.60" in broken


def test_replay_input_errors_exit_2(basic_export, tmp_path, capsys):
    folder = copy_fixture("basic", tmp_path / "csv")
    assert replay.main([str(tmp_path / "missing.zip"), str(folder)]) == 2
    assert replay.main([str(basic_export), str(tmp_path / "empty")]) == 2
    not_zip = tmp_path / "x.zip"
    not_zip.write_bytes(b"not a zip")
    assert replay.main([str(not_zip), str(folder)]) == 2
    empty = io.BytesIO()
    with zipfile.ZipFile(empty, "w") as z:
        z.writestr("readme.txt", "nothing")
    (tmp_path / "e.zip").write_bytes(empty.getvalue())
    assert replay.main([str(tmp_path / "e.zip"), str(folder)]) == 2
    assert "error:" in capsys.readouterr().err


# -------------------------------------------------------------- entrypoints


def test_benchmark_cli_writes_the_same_bytes(tmp_path):
    assert benchmark.main(["--out", str(tmp_path)]) == 0
    data = benchmark.generate()
    assert (tmp_path / "orders.csv").read_bytes() == data.orders_csv
    assert (tmp_path / "payments.csv").read_bytes() == data.payments_csv


def test_modules_run_with_python_dash_m_and_return_exit_codes(tmp_path):
    ok = subprocess.run(
        [sys.executable, "-m", "rowflow.check", *fixture_args()],
        cwd=API_DIR, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert ok.returncode == 0, ok.stderr
    bad = subprocess.run(
        [sys.executable, "-m", "rowflow.check", *fixture_args(), "--strategy", "naive_join"],
        cwd=API_DIR, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert bad.returncode == 1
    assert "00042" in bad.stdout
    usage = subprocess.run(
        [sys.executable, "-m", "rowflow.replay"],
        cwd=API_DIR, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert usage.returncode == 2


# --------------------------------------------- general-mode CLI and replay


def write_tiny(tmp_path: Path):
    paths = {}
    for name, content in TINY_FILES.items():
        path = tmp_path / name
        path.write_bytes(content)
        paths[name[:-4]] = path
    contract = tmp_path / "contract.json"
    contract.write_text(json.dumps(TINY_CONTRACT), encoding="utf-8")
    query = tmp_path / "report.sql"
    query.write_text(TINY_GOOD, encoding="utf-8")
    broken = tmp_path / "broken.sql"
    broken.write_text(BROKEN_COALESCE, encoding="utf-8")
    return paths, contract, query, broken


def table_args(paths: dict[str, Path]) -> list[str]:
    args: list[str] = []
    for name, path in paths.items():
        args += ["--table", f"{name}={path}"]
    return args


def test_check_general_preset_catches_every_broken_preset(capsys):
    assert check_general.main(["--preset", "saas_arr", "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["target"] == "presets" and summary["passed"] is True
    assert [p["preset"] for p in summary["presets"]] == [
        "saas_where_on_left_join", "saas_sum_distinct_credits", "saas_coalesce_zero"
    ]
    assert all(p["passed"] is False for p in summary["presets"])
    assert check_general.main(["--preset", "ad_roas"]) == 0
    out = capsys.readouterr().out
    assert "caught" in out and "PASS" in out and "roas_double_fanout" in out


def test_check_general_contract_tables_pass_export_then_replay(tmp_path, capsys):
    paths, contract, query, _broken = write_tiny(tmp_path)
    bundle = tmp_path / "general.zip"
    code = check_general.main([
        "--contract", str(contract), *table_args(paths), "--query", str(query),
        "--export", str(bundle),
    ])
    out = capsys.readouterr().out
    assert code == 0 and "PASS" in out and "paid_invoice_cents: reported 2,550" in out
    assert bundle.is_file()

    # replay auto-detects the general bundle
    assert replay.main([str(bundle), str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "PASS (0 failures)" in out
    assert "accounts 3" in out and "paid_invoice_cents=2550" in out

    # --break-one mutates the first non-NULL metric value: key 001, paid_invoice_cents 2000 -> 2001
    assert replay.main([str(bundle), str(tmp_path), "--break-one", "--json"]) == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["mode"] == "general"
    assert summary["broken"] == {"grain_key": "001", "metric": "paid_invoice_cents", "was": 2000}
    assert {"key": "001", "failure": "paid_invoice_cents differs from the source records"} in summary["failures"]
    assert summary["passed"] is False


def test_check_general_broken_query_reports_keys_and_drift(tmp_path, capsys):
    paths, contract, _, broken = write_tiny(tmp_path)
    code = check_general.main([
        "--contract", str(contract), *table_args(paths), "--query", str(broken), "--json",
    ])
    summary = json.loads(capsys.readouterr().out)
    assert code == 1 and summary["passed"] is False
    assert summary["mismatch_total"] == 1
    assert summary["totals"]["paid_invoice_cents"]["difference"] == 0  # balanced grand total
    assert summary["failed_checks"] == [
        "metric_per_key:paid_invoice_cents", "metric_per_key:credit_cents"
    ]
    assert summary["mismatches"][0]["grain_key"] == "003"
    # text output
    assert check_general.main([
        "--contract", str(contract), *table_args(paths), "--query", str(broken),
    ]) == 1
    out = capsys.readouterr().out
    assert "FAIL     1 offending key(s)" in out and "003" in out


def test_check_general_input_errors_exit_2(tmp_path, capsys):
    _, contract, query, _ = write_tiny(tmp_path)
    assert check_general.main(["--contract", str(contract), "--query", str(query)]) == 2  # no tables
    assert check_general.main([
        "--contract", str(contract), "--table", f"accounts={tmp_path / 'missing.csv'}",
        "--query", str(query),
    ]) == 2
    assert check_general.main([
        "--preset", "saas_arr", "--contract", str(contract), "--query", str(query),
    ]) == 2
    assert check_general.main(["--preset", "saas_arr", "--export", str(tmp_path / "x.zip")]) == 0
    capsys.readouterr()


def test_rowflow_console_entry_point_dispatches(tmp_path, capsys):
    import os

    assert cli.main(["--help"]) == 0
    assert "check-general" in capsys.readouterr().out
    assert cli.main(["check-general", "--preset", "health_claims"]) == 0
    assert "claims_multi_hop_fanout" in capsys.readouterr().out
    assert cli.main(["benchmark", "--out", str(tmp_path / "bench")]) == 0
    assert (tmp_path / "bench" / "orders.csv").is_file()
    assert cli.main(["nope"]) == 2
    capsys.readouterr()

    script = Path(sys.executable).parent / ("rowflow.exe" if os.name == "nt" else "rowflow")
    if script.is_file():
        done = subprocess.run(
            [str(script), "replay", "--help"], capture_output=True, text=True,
            encoding="utf-8", check=False,
        )
        assert done.returncode == 0 and "export.zip" in done.stdout


def test_replay_still_replays_payment_bundles_unchanged(tmp_path, capsys):
    bundle = tmp_path / "export.zip"
    assert check.main([*fixture_args(), "--export", str(bundle)]) == 0
    folder = copy_fixture("basic", tmp_path / "csv")
    capsys.readouterr()
    assert replay.main([str(bundle), str(folder), "--break-one"]) == 1
    out = capsys.readouterr().out
    assert "00042\tpayment total differs from the source records" in out
    assert "--break-one: froze the report and changed order 00042" in out
