"""Format a RowFlow --json result as a Markdown reconciliation summary for
$GITHUB_STEP_SUMMARY (and stdout). Pure standard library."""

from __future__ import annotations

import json
import os
import sys


def _n(value) -> str:
    if value is None:
        return "NULL"
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return str(value)


def _signed(value) -> str:
    if value is None:
        return "—"
    try:
        n = int(value)
    except (TypeError, ValueError):
        return str(value)
    return ("+" if n > 0 else "") + f"{n:,}"


def render(result: dict, mode: str) -> str:
    lines: list[str] = ["## RowFlow reconciliation summary", ""]
    passed = bool(result.get("passed"))
    target = result.get("target", "")
    lines.append(
        f"**Result:** {'PASS' if passed else 'FAIL'} · mode `{mode}` · target `{target}`"
    )
    lines.append("")
    if mode == "general" and target == "presets":
        lines.append("| Broken preset | Caught | Mismatched keys | Failed checks |")
        lines.append("|---|---|---:|---|")
        for p in result.get("presets", []):
            lines.append(
                f"| `{p['preset']}` | {'yes' if not p['passed'] else 'NO (unexpected pass)'} "
                f"| {_n(p.get('mismatch_total'))} | {', '.join(p.get('failed_checks', [])) or '—'} |"
            )
    elif mode == "general":
        lines.append("| Metric | Oracle expected | Reported | Drift |")
        lines.append("|---|---:|---:|---:|")
        for name, t in result.get("totals", {}).items():
            lines.append(
                f"| `{name}` | {_n(t.get('expected'))} | {_n(t.get('reported'))} "
                f"| {_signed(t.get('difference'))} |"
            )
        lines.append("")
        lines.append(
            f"Grain keys: {_n(result.get('grain_keys'))} · offending keys: "
            f"{_n(result.get('mismatch_total'))} · failed checks: "
            f"{', '.join(result.get('failed_checks', [])) or 'none'}"
        )
        worst = result.get("mismatches", [])[:5]
        if worst:
            lines.append("")
            lines.append("| Worst key | Reason | Metrics (oracle → got, drift) |")
            lines.append("|---|---|---|")
            for m in worst:
                bits = "; ".join(
                    f"{name}: {_n(v.get('expected'))} → {_n(v.get('got'))} "
                    f"({_signed(v.get('difference'))})"
                    for name, v in m.get("metrics", {}).items()
                )
                lines.append(f"| `{m.get('grain_key')}` | {m.get('reason')} | {bits} |")
    else:
        lines.append("| Measure | Value |")
        lines.append("|---|---:|")
        lines.append(f"| Source total (cents) | {_n(result.get('source_cents'))} |")
        lines.append(f"| Reported total (cents) | {_n(result.get('reported_cents'))} |")
        lines.append(f"| Drift (cents) | {_signed(result.get('difference_cents'))} |")
        lines.append(f"| Offending orders | {_n(result.get('mismatch_total'))} |")
        lines.append(
            f"| Failed checks | {', '.join(result.get('failed_checks', [])) or 'none'} |"
        )
        worst = result.get("mismatches", [])[:5]
        if worst:
            lines.append("")
            lines.append("| Order | Source | Reported | Drift | Reason |")
            lines.append("|---|---:|---:|---:|---|")
            for m in worst:
                lines.append(
                    f"| `{m.get('order_id')}` | {_n(m.get('source_cents'))} "
                    f"| {_n(m.get('reported_cents'))} | {_signed(m.get('difference_cents'))} "
                    f"| {m.get('reason')} |"
                )
    if result.get("export"):
        lines.append("")
        lines.append(f"Verified bundle written to `{result['export']}`.")
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(argv) < 2:
        print("usage: action-summary.py <result.json> <mode>", file=sys.stderr)
        return 2
    path, mode = argv[0], argv[1]
    try:
        result = json.loads(open(path, encoding="utf-8").read())
    except (OSError, json.JSONDecodeError) as exc:
        print(f"RowFlow summary unavailable: {exc}", file=sys.stderr)
        return 0
    text = render(result, mode)
    sys.stdout.write(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
