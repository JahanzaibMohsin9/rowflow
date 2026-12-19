"""RowFlow MCP server — zero dependencies, JSON-RPC 2.0 over stdio.

    uv run --locked --project api python -m rowflow.mcp_server

Speaks newline-delimited JSON-RPC 2.0 (initialize, notifications/initialized,
ping, tools/list, tools/call). Logs go to stderr only; stdout carries one
JSON-RPC message per line. Four read-safe tools, all offline unless the
caller explicitly asks for a live race:

- rowflow_list_benchmarks: built-in payment + general multi-domain
  benchmarks, contracts and broken SQL presets.
- rowflow_check_sql: verify SQL against a built-in domain or arbitrary local
  CSV paths + contract, using the independent pre-join Python oracle and the
  read-only DuckDB rollback sandbox.
- rowflow_race_repair: the 4-lane Fireworks repair race only when
  allow_live=true AND FIREWORKS_API_KEY is configured; otherwise the
  clearly labelled offline recorded race receipt for built-in presets.
- rowflow_export_bundle: writes repaired.sql, assert_conservation.sql and
  reconciliation_report.json to an explicit zip path ONLY when the SQL
  passes every conservation check.

No tool mutates user files except rowflow_export_bundle writing the single
explicitly requested output path.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__, advisor, general_benchmarks, general_runs, general_sql, repair_race
from .errors import RowFlowError

SERVER_NAME = "rowflow"
PROTOCOL_VERSION = "2025-06-18"
RECORDED_RACE = Path(__file__).resolve().parents[2] / "web" / "src" / "recordedRace.json"
DOMAINS = list(general_benchmarks.BENCHMARK_KEYS)
MAX_MISMATCHES = 10

PAYMENT_BENCHMARK = {
    "key": "payments_2000_usd",
    "label": "2,000-order USD payments benchmark",
    "tables": {
        "orders": ["order_id"],
        "items": ["order_id", "item_id"],
        "payments": ["order_id", "payment_id", "cents"],
    },
    "contract": (
        "one row per order; paid_cents = SUM(payments.cents) or NULL when there are no "
        "payment records (never 0); item_count = item rows; payment_count = payment records"
    ),
    "known_figures": {
        "orders": 2000,
        "source_cents": 50470459,
        "original_join_difference_cents": 115442919,
    },
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "rowflow_list_benchmarks",
        "description": (
            "List RowFlow's built-in benchmarks: the payment-mode schema and the three "
            "original multi-domain conservation domains (saas_arr, ad_roas, health_claims) "
            "with their tables, contracts and broken SQL presets. Offline, read-only."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "rowflow_check_sql",
        "description": (
            "Verify a read-only SELECT key-by-key against RowFlow's independent pre-join "
            "Python oracle in a sandboxed DuckDB rollback transaction. Pass `domain` for a "
            "built-in domain, or `contract` + `tables` ([{name, path}]) for arbitrary local "
            "CSVs. Returns pass/fail, failing checks, drift per metric and worst keys. "
            "100% offline; never writes files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "Read-only SELECT / WITH query"},
                "domain": {"type": "string", "enum": DOMAINS},
                "preset": {
                    "type": "string",
                    "description": "Built-in broken preset key (uses its SQL when sql is empty)",
                },
                "contract": {
                    "type": ["object", "string"],
                    "description": "Conservation contract JSON (with `tables`)",
                },
                "tables": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"name": {"type": "string"}, "path": {"type": "string"}},
                        "required": ["name", "path"],
                    },
                    "description": "Local CSV files (name = table name, no .csv suffix)",
                },
                "max_mismatches": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
            },
            "required": ["sql"],
            "additionalProperties": False,
        },
    },
    {
        "name": "rowflow_race_repair",
        "description": (
            "Run the 4-lane parallel Fireworks repair race (each lane's SQL judged only by "
            "the local oracle) when allow_live=true AND FIREWORKS_API_KEY is configured. "
            "Default allow_live=false returns the clearly labelled offline recorded race "
            "receipt for a built-in preset and never calls a model."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "Broken SQL to repair"},
                "domain": {"type": "string", "enum": DOMAINS},
                "preset": {"type": "string", "description": "Preset key to match/use"},
                "allow_live": {
                    "type": "boolean",
                    "default": False,
                    "description": "Explicit opt-in to paid Fireworks calls (default false)",
                },
                "max_rounds": {"type": "integer", "minimum": 1, "maximum": 2, "default": 2},
            },
            "required": ["domain"],
            "additionalProperties": False,
        },
    },
    {
        "name": "rowflow_export_bundle",
        "description": (
            "Export repaired.sql, assert_conservation.sql and reconciliation_report.json to "
            "the explicit output_path zip ONLY if the SQL passes every conservation check "
            "on the chosen domain or CSV tables. Otherwise writes nothing and reports why."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string"},
                "output_path": {"type": "string", "description": "Target .zip path"},
                "domain": {"type": "string", "enum": DOMAINS},
                "contract": {"type": ["object", "string"]},
                "tables": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"name": {"type": "string"}, "path": {"type": "string"}},
                        "required": ["name", "path"],
                    },
                },
            },
            "required": ["sql", "output_path"],
            "additionalProperties": False,
        },
    },
]


class ToolError(Exception):
    """A tool-level failure reported to the client as isError content."""


def _build_run(args: dict[str, Any]) -> general_runs.GeneralRun:
    domain = args.get("domain")
    if domain:
        if domain not in general_benchmarks.BENCHMARK_KEYS:
            raise ToolError(f"unknown domain {domain!r}; expected one of {DOMAINS}")
        bench = general_benchmarks.generate(domain)
        return general_runs.build_general_run(bench.files, bench.contract)
    contract = args.get("contract")
    tables = args.get("tables")
    if contract is None or not tables:
        raise ToolError("provide either `domain` or both `contract` and `tables`")
    if not isinstance(tables, list):
        raise ToolError("`tables` must be a list of {name, path}")
    files: dict[str, bytes] = {}
    for entry in tables:
        if not isinstance(entry, dict) or not entry.get("name") or not entry.get("path"):
            raise ToolError("each table needs a name and a path")
        path = Path(str(entry["path"]))
        if not path.is_file():
            raise ToolError(f"table file not found: {path}")
        files[f"{entry['name']}.csv"] = path.read_bytes()
    try:
        return general_runs.build_general_run(files, contract)
    except RowFlowError as exc:
        raise ToolError(exc.message) from None


def _check(run: general_runs.GeneralRun, sql: str, limit: int = MAX_MISMATCHES) -> dict[str, Any]:
    try:
        result = general_sql.check_general_sql(run, sql)
    except RowFlowError as exc:
        raise ToolError(exc.message) from None
    mismatches = result["mismatches"][:limit]
    return {
        "passed": result["passed"],
        "grain_key": result["grain_key"],
        "mismatch_total": result["mismatch_total"],
        "rows_returned": result["rows_returned"],
        "elapsed_ms": result["elapsed_ms"],
        "failed_checks": [
            {"check": c["name"], "mismatches": c["mismatch_count"], "sample": c["sample_ids"]}
            for c in result["checks"]
            if not c["passed"]
        ],
        "checks": [{"check": c["name"], "passed": c["passed"]} for c in result["checks"]],
        "totals": result["totals"],
        "worst_mismatches": [
            {
                "grain_key": m["grain_key"],
                "reason": m["reason"],
                "metrics": m["metrics"],
                "passthrough": m["passthrough"],
            }
            for m in mismatches
        ],
    }


def _preset_for(args: dict[str, Any], domain: str) -> dict[str, str] | None:
    bench = general_benchmarks.generate(domain)
    preset_key = args.get("preset")
    if preset_key:
        return next((dict(p) for p in bench.presets if p["key"] == preset_key), None)
    sql = (args.get("sql") or "").strip()
    return next((dict(p) for p in bench.presets if p["sql"].strip() == sql), None)


def _load_recorded() -> dict[str, Any]:
    try:
        return json.loads(RECORDED_RACE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"generated_at": None, "source": "recorded_replay", "presets": {}}


def tool_list_benchmarks(_: dict[str, Any]) -> dict[str, Any]:
    return {"payment": PAYMENT_BENCHMARK, "general": general_benchmarks.metadata()}


def tool_check_sql(args: dict[str, Any]) -> dict[str, Any]:
    sql = str(args.get("sql") or "")
    if not sql.strip() and args.get("domain") and args.get("preset"):
        preset = _preset_for(args, str(args["domain"]))
        if preset is None:
            raise ToolError("unknown preset for that domain")
        sql = preset["sql"]
    if not sql.strip():
        raise ToolError("`sql` is required")
    limit = int(args.get("max_mismatches") or MAX_MISMATCHES)
    run = _build_run(args)
    try:
        return _check(run, sql, limit)
    finally:
        run.close()


def tool_race_repair(args: dict[str, Any]) -> dict[str, Any]:
    domain = str(args.get("domain") or "")
    if domain not in general_benchmarks.BENCHMARK_KEYS:
        raise ToolError(f"unknown domain {domain!r}; expected one of {DOMAINS}")
    preset = _preset_for(args, domain)
    sql = str(args.get("sql") or (preset["sql"] if preset else ""))
    if not sql.strip():
        raise ToolError("`sql` is required")

    if not bool(args.get("allow_live", False)):
        recorded = _load_recorded()
        entry = None
        if preset is not None:
            entry = recorded.get("presets", {}).get(domain, {}).get(preset["key"])
        if entry is None:
            raise ToolError(
                "offline mode returns recorded receipts only for built-in presets; "
                "pass allow_live=true to run the live race"
            )
        return {
            "source": "recorded_replay",
            "live": False,
            "note": (
                "Offline recorded replay measured earlier on the bundled benchmarks; "
                "not a live call. Pass allow_live=true to race live (paid)."
            ),
            "generated_at": recorded.get("generated_at"),
            "domain": domain,
            "preset": preset["key"] if preset else None,
            "initial_mismatch_count": entry.get("initial_mismatch_count"),
            "race": entry.get("race"),
        }

    if advisor.load_api_key() is None:
        return {
            "source": "live",
            "status": "unavailable",
            "note": "No FIREWORKS_API_KEY configured; nothing was called.",
            "final_sql": None,
            "rounds": [],
        }
    bench = general_benchmarks.generate(domain)
    run = general_runs.build_general_run(bench.files, bench.contract)
    try:
        max_rounds = max(1, min(2, int(args.get("max_rounds") or repair_race.MAX_ROUNDS)))
        out = asyncio.run(repair_race.race(run, sql, max_rounds=max_rounds))
        return {"source": "live", "domain": domain, "race": out.model_dump()}
    finally:
        run.close()


def tool_export_bundle(args: dict[str, Any]) -> dict[str, Any]:
    sql = str(args.get("sql") or "")
    output = args.get("output_path")
    if not sql.strip():
        raise ToolError("`sql` is required")
    if not output or not str(output).strip():
        raise ToolError("`output_path` is required (explicit target .zip path)")
    run = _build_run(args)
    try:
        result = _check(run, sql, limit=5)
        if not result["passed"]:
            raise ToolError(
                "SQL did not pass every conservation check; nothing was written. "
                f"Failed checks: {[c['check'] for c in result['failed_checks']]}"
            )
        filename, blob = general_sql.build_general_export(run, sql)
        target = Path(str(output))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
        return {
            "written": str(target),
            "bundle_name": filename,
            "bytes": len(blob),
            "passed": True,
            "totals": result["totals"],
            "files": ["repaired.sql", "assert_conservation.sql", "reconciliation_report.json"],
        }
    finally:
        run.close()


HANDLERS = {
    "rowflow_list_benchmarks": tool_list_benchmarks,
    "rowflow_check_sql": tool_check_sql,
    "rowflow_race_repair": tool_race_repair,
    "rowflow_export_bundle": tool_export_bundle,
}


def call_tool(name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
    """Execute one tool and return the MCP tools/call result object."""
    handler = HANDLERS.get(name)
    if handler is None:
        return {
            "content": [{"type": "text", "text": json.dumps({"error": f"unknown tool: {name}"})}],
            "isError": True,
        }
    try:
        payload = handler(arguments or {})
        return {"content": [{"type": "text", "text": json.dumps(payload, default=str)}]}
    except ToolError as exc:
        return {
            "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
            "isError": True,
        }
    except Exception as exc:  # noqa: BLE001 - never crash the stdio loop
        return {
            "content": [
                {"type": "text", "text": json.dumps({"error": f"{type(exc).__name__}: {exc}"})}
            ],
            "isError": True,
        }


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def handle_message(message: Any) -> dict[str, Any] | None:
    """Handle one JSON-RPC message. Returns a response dict, or None for
    notifications (messages without an id)."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(None, -32600, "Invalid Request")
    method = message.get("method")
    msg_id = message.get("id")
    is_notification = "id" not in message
    params = message.get("params") or {}

    if method == "notifications/initialized" or method == "initialized":
        return None
    if method == "initialize":
        requested = params.get("protocolVersion") if isinstance(params, dict) else None
        result = {
            "protocolVersion": requested if isinstance(requested, str) and requested else PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": __version__},
        }
        return None if is_notification else {"jsonrpc": "2.0", "id": msg_id, "result": result}
    if method == "ping":
        return None if is_notification else {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return None if is_notification else {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        if not isinstance(params, dict) or not isinstance(params.get("name"), str):
            return _error(msg_id, -32602, "Invalid params: tool name required")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return _error(msg_id, -32602, "Invalid params: arguments must be an object")
        result = call_tool(params["name"], arguments)
        return None if is_notification else {"jsonrpc": "2.0", "id": msg_id, "result": result}
    if is_notification:
        return None
    return _error(msg_id, -32601, f"Method not found: {method}")


def _write(response: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(response, default=str) + "\n")
    sys.stdout.flush()


def serve(stdin: Any = None, stdout: Any = None) -> int:
    """Run the newline-delimited JSON-RPC loop until EOF."""
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    for line in in_stream:
        text = line.strip()
        if not text:
            continue
        try:
            message = json.loads(text)
        except json.JSONDecodeError:
            out_stream.write(json.dumps(_error(None, -32700, "Parse error")) + "\n")
            out_stream.flush()
            continue
        response = handle_message(message)
        if response is not None:
            out_stream.write(json.dumps(response, default=str) + "\n")
            out_stream.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    return serve()


if __name__ == "__main__":
    raise SystemExit(main())
