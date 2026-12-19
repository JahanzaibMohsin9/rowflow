"""Console entry point: `rowflow <command> ...`.

    rowflow check ...          payment-mode conservation check
    rowflow check-general ...  any-table contract check (or --preset)
    rowflow replay ...         replay a payment or general export bundle
    rowflow evaluate ...       timings and mismatch counts on fixtures
    rowflow benchmark --out D  write the 2,000-order USD benchmark CSVs
    rowflow mcp                stdio MCP server (JSON-RPC 2.0)

Every command is also available as `python -m rowflow.<module>`; this entry
point only dispatches, so behaviour and exit codes are identical.
"""

from __future__ import annotations

import sys

from . import benchmark, check, check_general, evaluate, mcp_server, replay

USAGE = """usage: rowflow <command> [options]

commands:
  check          payment-mode conservation check (orders / items / payments)
  check-general  any-table contract check (--contract/--table or --preset)
  replay         replay a payment or general export zip in a fresh DuckDB
  evaluate       timings and mismatch counts on the bundled fixtures
  benchmark      write the 2,000-order USD benchmark CSVs (--out DIR)
  mcp            zero-dependency stdio MCP server (JSON-RPC 2.0)

Run `rowflow <command> --help` for the options of each command.
"""


def _dispatch(name: str, argv: list[str]) -> int:
    if name == "check":
        return int(check.main(argv) or 0)
    if name == "check-general":
        return int(check_general.main(argv) or 0)
    if name == "replay":
        return int(replay.main(argv) or 0)
    if name == "evaluate":
        evaluate.main(argv)
        return 0
    if name == "benchmark":
        return int(benchmark.main(argv) or 0)
    if name == "mcp":
        return int(mcp_server.main(argv) or 0)
    raise KeyError(name)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print(USAGE, end="")
        return 0
    name, rest = args[0], args[1:]
    try:
        return _dispatch(name, rest)
    except KeyError:
        print(f"rowflow: unknown command {name!r}\n\n{USAGE}", file=sys.stderr, end="")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
