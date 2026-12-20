"""Any-table conservation: arbitrary 2–4 CSV tables, a user-declared
contract, and an independent pre-join Python oracle.

Nothing here touches the orders/items/payments engine. Tables are parsed
into raw text rows (leading zeros survive), table and column names are
sanitized to safe SQL identifiers, and the oracle computes every expected
value straight from the raw rows BEFORE any join exists:

- the exact grain key set;
- for each declared metric, the exact per-key integer sum (scaled by
  `scale`, Decimal arithmetic, optional `filter_col == filter_value`), or
  NULL when the key has no matching fact rows — never 0; negatives kept;
- the exact passthrough column values per key;
- per-key child fan-out multiplicity for the detail and fact tables.

Limits honour the active deployment mode (`settings.LIMITS`).
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from decimal import Decimal, Inexact, InvalidOperation, localcontext
from typing import Any

from . import settings
from .errors import InvalidInput, TooLarge
from .ingestion import MAX_FIELD_BYTES

MAX_TABLES = 4
MIN_TABLES = 2
MAX_METRICS = 2
MAX_PASSTHROUGH = 3
MAX_DETAIL_TABLES = 2

_RESERVED = frozenset(
    [
        "all", "and", "as", "asc", "between", "by", "case", "cast", "check", "column",
        "constraint", "create", "cross", "current_date", "current_time", "default",
        "delete", "desc", "distinct", "drop", "else", "end", "exists", "false", "fetch",
        "filter", "for", "foreign", "from", "full", "grant", "group", "having", "in",
        "index", "inner", "insert", "intersect", "into", "is", "join", "left", "like",
        "limit", "natural", "not", "null", "offset", "on", "or", "order", "outer",
        "primary", "references", "right", "rollback", "select", "set", "table", "then",
        "to", "transaction", "true", "union", "unique", "update", "using", "values",
        "view", "when", "where", "window", "with",
    ]
)


def safe_ident(raw: str, kind: str = "column") -> str:
    """Sanitize a user-supplied table or column name to a safe SQL
    identifier: lowercase ASCII word characters, starting with a letter,
    never a reserved word, at most 48 characters."""
    if not isinstance(raw, str):
        raise InvalidInput(f"{kind} name must be text")
    text = re.sub(r"[^a-z0-9_]+", "_", raw.strip().lower())
    text = re.sub(r"_+", "_", text).strip("_")
    if not text:
        raise InvalidInput(f"{kind} name is empty after sanitizing", column=raw)
    if text[0].isdigit():
        text = ("t_" if kind == "table" else "c_") + text
    if text in _RESERVED:
        text += "_t" if kind == "table" else "_c"
    return text[:48]


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[str, ...]
    original_columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]

    def index(self) -> dict[str, int]:
        return {c: i for i, c in enumerate(self.columns)}


@dataclass(frozen=True)
class MetricSpec:
    table: str
    key_col: str
    amount_col: str
    output_col: str
    filter_col: str | None = None
    filter_value: str | None = None
    scale: int = 100

    def as_dict(self) -> dict[str, Any]:
        return {
            "table": self.table,
            "key_col": self.key_col,
            "amount_col": self.amount_col,
            "output_col": self.output_col,
            "filter_col": self.filter_col,
            "filter_value": self.filter_value,
            "scale": self.scale,
        }


@dataclass(frozen=True)
class Contract:
    grain_table: str
    grain_key: str
    metrics: tuple[MetricSpec, ...]
    passthrough_cols: tuple[str, ...] = ()
    detail_tables: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "grain_table": self.grain_table,
            "grain_key": self.grain_key,
            "metrics": [m.as_dict() for m in self.metrics],
            "passthrough_cols": list(self.passthrough_cols),
            "detail_tables": list(self.detail_tables),
        }


@dataclass(frozen=True)
class GeneralIngested:
    tables: dict[str, Table]
    contract: Contract


@dataclass(frozen=True)
class GeneralOracle:
    grain_key: str
    keys: tuple[str, ...]
    metric_specs: tuple[MetricSpec, ...]
    metrics: dict[str, dict[str, int | None]]  # output_col -> key -> total
    passthrough: dict[str, dict[str, str]]  # col -> key -> value
    fanout: dict[str, int]  # key -> expected joined rows (product of children)
    child_rows: dict[str, dict[str, int]]  # table -> key -> row count
    counts: dict[str, int]  # table -> rows
    orphan_rows: dict[str, int]  # table -> rows whose key is not in the grain
    global_totals: dict[str, int]

    def summary(self) -> dict[str, Any]:
        return {
            "grain_key": self.grain_key,
            "keys": len(self.keys),
            "tables": dict(self.counts),
            "global_totals": dict(self.global_totals),
            "null_keys": {
                m.output_col: sum(1 for v in self.metrics[m.output_col].values() if v is None)
                for m in self.metric_specs
            },
            "fanout_rows": sum(self.fanout.values()),
            "max_fanout": max(self.fanout.values(), default=0),
            "orphan_rows": {k: v for k, v in self.orphan_rows.items() if v},
        }


def parse_table(name: str, content: bytes) -> Table:
    """Parse one bounded UTF-8 CSV into raw text rows. Column names are
    sanitized; cell text is kept verbatim (no numeric coercion)."""
    limit = settings.LIMITS["max_file_bytes"]
    if len(content) > limit:
        raise TooLarge(
            f"{name} file exceeds the {limit / (1024 * 1024):g} MiB limit",
            file=name,
            limit_bytes=limit,
        )
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InvalidInput(f"{name} file must be UTF-8 text", file=name) from None
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = next(reader, None)
    except csv.Error as exc:
        raise InvalidInput(f"{name} header could not be parsed: {exc}", file=name) from None
    if header is None:
        raise InvalidInput(f"{name} file has no header row", file=name)
    original = [h.strip() for h in header]
    if not any(original):
        raise InvalidInput(f"{name} file has no header row", file=name)
    columns = tuple(safe_ident(h, "column") for h in original)
    seen: set[str] = set()
    for col, orig in zip(columns, original, strict=True):
        if col in seen:
            raise InvalidInput(
                "duplicate column name after sanitizing",
                file=name,
                column=orig,
            )
        seen.add(col)

    rows: list[tuple[str, ...]] = []
    row_limit = settings.LIMITS["max_rows_per_table"]
    try:
        for row_no, row in enumerate(reader, start=1):
            if not any(cell.strip() for cell in row):
                continue
            if len(rows) >= row_limit:
                raise TooLarge(
                    f"{name} file exceeds {row_limit} rows",
                    file=name,
                    limit_rows=row_limit,
                )
            for cell in row:
                if len(cell) > MAX_FIELD_BYTES:
                    raise TooLarge(f"{name} has an oversized field", file=name, row=row_no)
            if len(row) < len(columns):
                row = row + [""] * (len(columns) - len(row))
            rows.append(tuple(row[: len(columns)]))
    except csv.Error as exc:
        raise InvalidInput(f"{name} could not be parsed: {exc}", file=name) from None
    return Table(name=name, columns=columns, original_columns=tuple(original), rows=tuple(rows))


def table_name_for(filename: str) -> str:
    stem = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if stem.lower().endswith(".csv"):
        stem = stem[:-4]
    return safe_ident(stem, "table")


def ingest_tables(files: dict[str, bytes]) -> dict[str, Table]:
    """files: filename -> bytes. 2 to 4 CSV files; the sanitized file stem
    is the table name."""
    if not (MIN_TABLES <= len(files) <= MAX_TABLES):
        raise InvalidInput(
            f"provide {MIN_TABLES} to {MAX_TABLES} CSV files",
            field="files",
            count=len(files),
        )
    tables: dict[str, Table] = {}
    for filename, content in files.items():
        name = table_name_for(filename)
        if name in tables:
            raise InvalidInput(
                "two files map to the same table name", field="files", column=name
            )
        tables[name] = parse_table(name, content)
    return tables


def _need_table(tables: dict[str, Table], raw: Any, field: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise InvalidInput(f"{field} must name a table", field=field)
    name = raw.strip()
    if name not in tables:
        name = safe_ident(name, "table")
    if name not in tables:
        raise InvalidInput(
            f"{field} refers to an unknown table", field=field, column=str(raw),
            available=sorted(tables),
        )
    return name


def _need_column(table: Table, raw: Any, field: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise InvalidInput(f"{field} must name a column", field=field)
    name = raw.strip()
    if name not in table.columns:
        name = safe_ident(name, "column")
    if name not in table.columns:
        raise InvalidInput(
            f"{field} refers to an unknown column",
            field=field, column=str(raw), file=table.name, available=list(table.columns),
        )
    return name


def parse_contract(raw: str | dict[str, Any], tables: dict[str, Table]) -> Contract:
    import json

    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise InvalidInput("contract must be a JSON object", field="contract") from None
    else:
        data = raw
    if not isinstance(data, dict):
        raise InvalidInput("contract must be a JSON object", field="contract")
    allowed = {"grain_table", "grain_key", "metrics", "passthrough_cols", "detail_tables"}
    extra = sorted(set(data) - allowed)
    if extra:
        raise InvalidInput(
            "unknown contract field(s)", field="contract", fields=extra, expected=sorted(allowed)
        )

    grain_table = _need_table(tables, data.get("grain_table"), "grain_table")
    grain = tables[grain_table]
    grain_key = _need_column(grain, data.get("grain_key"), "grain_key")

    raw_metrics = data.get("metrics")
    if not isinstance(raw_metrics, list) or not (1 <= len(raw_metrics) <= MAX_METRICS):
        raise InvalidInput(
            f"metrics must list 1 or {MAX_METRICS} conserved measures", field="metrics"
        )
    metrics: list[MetricSpec] = []
    metric_tables: set[str] = set()
    outputs: set[str] = {grain_key}
    for i, m in enumerate(raw_metrics):
        if not isinstance(m, dict):
            raise InvalidInput("each metric must be an object", field=f"metrics[{i}]")
        m_allowed = {
            "table", "key_col", "amount_col", "output_col",
            "filter_col", "filter_value", "scale",
        }
        m_extra = sorted(set(m) - m_allowed)
        if m_extra:
            raise InvalidInput(
                "unknown metric field(s)", field=f"metrics[{i}]", fields=m_extra
            )
        table_name = _need_table(tables, m.get("table"), f"metrics[{i}].table")
        table = tables[table_name]
        if table_name == grain_table:
            raise InvalidInput(
                "a metric table must not be the grain table", field=f"metrics[{i}].table"
            )
        key_col = _need_column(table, m.get("key_col"), f"metrics[{i}].key_col")
        amount_col = _need_column(table, m.get("amount_col"), f"metrics[{i}].amount_col")
        if not isinstance(m.get("output_col"), str) or not m["output_col"].strip():
            raise InvalidInput(f"metrics[{i}].output_col is required", field=f"metrics[{i}]")
        output_col = safe_ident(m["output_col"], "column")
        if output_col in outputs:
            raise InvalidInput(
                "output_col collides with another output column",
                field=f"metrics[{i}].output_col", column=output_col,
            )
        outputs.add(output_col)
        filter_col = filter_value = None
        if m.get("filter_col") is not None:
            filter_col = _need_column(table, m["filter_col"], f"metrics[{i}].filter_col")
            if not isinstance(m.get("filter_value"), str):
                raise InvalidInput(
                    f"metrics[{i}].filter_value must be text when filter_col is set",
                    field=f"metrics[{i}].filter_value",
                )
            filter_value = m["filter_value"]
        scale = m.get("scale", 100)
        if isinstance(scale, bool) or not isinstance(scale, int) or not (1 <= scale <= 10_000):
            raise InvalidInput(
                f"metrics[{i}].scale must be an integer between 1 and 10000",
                field=f"metrics[{i}].scale",
            )
        metrics.append(
            MetricSpec(
                table=table_name, key_col=key_col, amount_col=amount_col,
                output_col=output_col, filter_col=filter_col,
                filter_value=filter_value, scale=scale,
            )
        )
        metric_tables.add(table_name)

    raw_pass = data.get("passthrough_cols") or []
    if not isinstance(raw_pass, list) or len(raw_pass) > MAX_PASSTHROUGH:
        raise InvalidInput(
            f"passthrough_cols must be a list of at most {MAX_PASSTHROUGH} columns",
            field="passthrough_cols",
        )
    passthrough: list[str] = []
    for i, col in enumerate(raw_pass):
        name = _need_column(grain, col, f"passthrough_cols[{i}]")
        if name in outputs and name != grain_key:
            raise InvalidInput(
                "passthrough column collides with a metric output",
                field="passthrough_cols", column=name,
            )
        if name == grain_key or name in passthrough:
            raise InvalidInput(
                "passthrough column repeats the grain key or another column",
                field="passthrough_cols", column=name,
            )
        passthrough.append(name)

    raw_detail = data.get("detail_tables") or []
    if not isinstance(raw_detail, list) or len(raw_detail) > MAX_DETAIL_TABLES:
        raise InvalidInput(
            f"detail_tables must be a list of at most {MAX_DETAIL_TABLES} tables",
            field="detail_tables",
        )
    detail: list[str] = []
    for i, t in enumerate(raw_detail):
        name = _need_table(tables, t, f"detail_tables[{i}]")
        if name == grain_table or name in metric_tables or name in detail:
            raise InvalidInput(
                "detail table repeats the grain table, a metric table or another detail table",
                field="detail_tables", column=name,
            )
        detail.append(name)

    return Contract(
        grain_table=grain_table, grain_key=grain_key, metrics=tuple(metrics),
        passthrough_cols=tuple(passthrough), detail_tables=tuple(detail),
    )


def _parse_scaled(text: str, scale: int, table: str, column: str, row_no: int) -> int:
    raw = (text or "").strip()
    if raw == "":
        raise InvalidInput(
            "empty amount", file=table, column=column, row=row_no
        )
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise InvalidInput(
            "amount is not a decimal number", file=table, column=column, row=row_no
        ) from None
    if not value.is_finite():
        raise InvalidInput(
            "amount must be finite", file=table, column=column, row=row_no
        )
    # Reject excess precision before Decimal context rounding could erase it.
    if value and value.adjusted() > 18:
        raise InvalidInput("amount is too large", file=table, column=column, row=row_no)
    if not value:
        return 0
    # 2**13 is the largest power of two allowed by scale <= 10,000.
    # A representable finite decimal therefore has at most 13 fractional digits.
    with localcontext() as ctx:
        ctx.prec = 38
        ctx.clear_flags()
        scaled = value * scale
        inexact = ctx.flags[Inexact]
    if inexact or scaled != scaled.to_integral_value():
        raise InvalidInput(
            f"amount has more precision than scale {scale} allows",
            file=table, column=column, row=row_no,
        )
    if abs(scaled) > 10**18:
        raise InvalidInput("amount is too large", file=table, column=column, row=row_no)
    return int(scaled)


def _child_rows_per_key(
    tables: dict[str, Table], grain: Table, contract: Contract, table_name: str
) -> dict[str, int] | None:
    """Rows of one child table per grain key. Direct when the child carries
    the grain key; otherwise one hop through a parent table that carries
    both the grain key and the child's first column (e.g. procedures via
    encounters). None when the table cannot be mapped to the grain."""
    table = tables[table_name]
    counts: dict[str, int] = {}
    if contract.grain_key in table.columns:
        idx = table.index()[contract.grain_key]
        for row in table.rows:
            key = row[idx]
            counts[key] = counts.get(key, 0) + 1
        return counts
    fk = table.columns[0]
    fk_idx = 0
    for parent_name in [contract.grain_table, *contract.detail_tables]:
        parent = tables[parent_name]
        if parent is table or contract.grain_key not in parent.columns:
            continue
        if fk not in parent.columns:
            continue
        p_key = parent.index()[contract.grain_key]
        p_fk = parent.index()[fk]
        fk_to_keys: dict[str, list[str]] = {}
        for prow in parent.rows:
            fk_to_keys.setdefault(prow[p_fk], []).append(prow[p_key])
        for row in table.rows:
            for key in fk_to_keys.get(row[fk_idx], []):
                counts[key] = counts.get(key, 0) + 1
        return counts
    return None


def build_oracle(tables: dict[str, Table], contract: Contract) -> GeneralOracle:
    """The independent pre-join reference. Pure Python over raw rows."""
    grain = tables[contract.grain_table]
    gidx = grain.index()
    key_i = gidx[contract.grain_key]

    grain_rows: dict[str, tuple[str, ...]] = {}
    for row_no, row in enumerate(grain.rows, start=1):
        key = row[key_i]
        if not key.strip():
            raise InvalidInput(
                "grain key is blank", file=grain.name, column=contract.grain_key, row=row_no
            )
        if key in grain_rows:
            raise InvalidInput(
                "grain key is not unique", file=grain.name, column=contract.grain_key, row=row_no
            )
        grain_rows[key] = row
    keys = tuple(sorted(grain_rows))

    metrics: dict[str, dict[str, int | None]] = {}
    global_totals: dict[str, int] = {}
    orphan_rows: dict[str, int] = {}
    for spec in contract.metrics:
        table = tables[spec.table]
        idx = table.index()
        k_i, a_i = idx[spec.key_col], idx[spec.amount_col]
        f_i = idx[spec.filter_col] if spec.filter_col else None
        sums: dict[str, int] = {}
        for row_no, row in enumerate(table.rows, start=1):
            key = row[k_i]
            if key not in grain_rows:
                orphan_rows[spec.table] = orphan_rows.get(spec.table, 0) + 1
                continue
            if f_i is not None and row[f_i] != spec.filter_value:
                continue
            value = _parse_scaled(row[a_i], spec.scale, spec.table, spec.amount_col, row_no)
            sums[key] = sums.get(key, 0) + value
        totals = {key: sums.get(key) for key in keys}
        metrics[spec.output_col] = totals
        global_totals[spec.output_col] = sum(v for v in totals.values() if v is not None)

    passthrough: dict[str, dict[str, str]] = {}
    for col in contract.passthrough_cols:
        i = gidx[col]
        passthrough[col] = {key: grain_rows[key][i] for key in keys}

    child_tables: list[str] = []
    for name in [*(m.table for m in contract.metrics), *contract.detail_tables]:
        if name not in child_tables:
            child_tables.append(name)
    child_rows: dict[str, dict[str, int]] = {}
    for name in child_tables:
        counts = _child_rows_per_key(tables, grain, contract, name)
        if counts is not None:
            child_rows[name] = {key: counts.get(key, 0) for key in keys}
    fanout: dict[str, int] = {}
    for key in keys:
        product = 1
        for name in child_rows:
            product *= max(1, child_rows[name][key])
        fanout[key] = product
    expanded = sum(fanout.values())
    limit_rows = settings.LIMITS["max_expanded_join_rows"]
    if expanded > limit_rows:
        raise TooLarge(
            f"the joined tables would expand to {expanded:,} rows, above the limit",
            limit_rows=limit_rows,
        )

    return GeneralOracle(
        grain_key=contract.grain_key,
        keys=keys,
        metric_specs=contract.metrics,
        metrics=metrics,
        passthrough=passthrough,
        fanout=fanout,
        child_rows=child_rows,
        counts={name: len(t.rows) for name, t in tables.items()},
        orphan_rows=orphan_rows,
        global_totals=global_totals,
    )


def ingest_and_build(
    files: dict[str, bytes], contract_raw: str | dict[str, Any]
) -> GeneralIngested:
    tables = ingest_tables(files)
    contract = parse_contract(contract_raw, tables)
    return GeneralIngested(tables=tables, contract=contract)
