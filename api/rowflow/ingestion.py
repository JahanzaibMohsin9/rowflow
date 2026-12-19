"""Bounded CSV ingestion.

Exactly three UTF-8 CSVs with headers: orders(order_id),
items(order_id, item_id), payments(order_id, payment_id, amount).
Extra columns (Olist and generic exports have many) are discarded
immediately. IDs are preserved literally: leading zeros, case and
internal spacing survive. Filenames are never used as paths.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from io import StringIO
from typing import Any

from .errors import InvalidInput, TooLarge
from .money import AmountError, parse_cents

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_ROWS_PER_TABLE = 250_000
MAX_FIELD_BYTES = 1024 * 1024
MAX_EXPANDED_JOIN_ROWS = 2_000_000

ROLES = ("orders", "items", "payments")

# Accepted source column names per required field. Used for auto-detection
# and for validating an explicit mapping; nothing is guessed beyond these.
CANDIDATES: dict[str, dict[str, tuple[str, ...]]] = {
    "orders": {"order_id": ("order_id",)},
    "items": {
        "order_id": ("order_id",),
        "item_id": ("order_item_id", "item_id"),
    },
    "payments": {
        "order_id": ("order_id",),
        "payment_id": ("payment_sequential", "payment_id"),
        "amount": ("payment_value", "payment_amount", "amount"),
    },
}

csv.field_size_limit(MAX_FIELD_BYTES)


@dataclass(frozen=True, slots=True)
class OrderRow:
    row: int  # 1-based data row number within the source CSV
    order_id: str


@dataclass(frozen=True, slots=True)
class ItemRow:
    row: int
    order_id: str
    item_id: str


@dataclass(frozen=True, slots=True)
class PaymentRow:
    row: int
    order_id: str
    payment_id: str
    cents: int


@dataclass(frozen=True, slots=True)
class Ingested:
    orders: tuple[OrderRow, ...]
    items: tuple[ItemRow, ...]
    payments: tuple[PaymentRow, ...]
    mapping: dict[str, dict[str, str]]


def read_bounded(content: bytes, role: str) -> str:
    """Decode one uploaded file as UTF-8 (BOM tolerated) within the size cap."""
    if len(content) > MAX_FILE_BYTES:
        raise TooLarge(
            f"{role} file exceeds the {MAX_FILE_BYTES // (1024 * 1024)} MiB limit",
            file=role,
            limit_bytes=MAX_FILE_BYTES,
        )
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InvalidInput(f"{role} file must be UTF-8 text", file=role) from None


def _resolve_mapping(
    role: str, names: list[str], explicit: dict[str, str] | None
) -> dict[str, str]:
    """Map each required field to one source column. Explicit wins; otherwise
    exact (case-insensitive) candidate matching. Zero or several matches fail."""
    fields = CANDIDATES[role]

    if explicit is not None:
        unknown = sorted(set(explicit) - set(fields))
        if unknown:
            raise InvalidInput(
                f"unknown {role} mapping field(s)",
                file=role,
                fields=unknown,
                expected=sorted(fields),
            )
        missing = sorted(set(fields) - set(explicit))
        if missing:
            raise InvalidInput(
                f"{role} mapping is incomplete",
                file=role,
                fields=missing,
            )
        seen: dict[str, str] = {}
        for field, source in explicit.items():
            if source not in names:
                raise InvalidInput(
                    f"mapped column not found in {role} header",
                    file=role,
                    field=field,
                    column=source,
                    available=names,
                )
            if source in seen:
                raise InvalidInput(
                    "two fields map to the same column",
                    file=role,
                    column=source,
                )
            seen[source] = field
        return dict(explicit)

    resolved: dict[str, str] = {}
    for field, candidates in fields.items():
        wanted = {c.lower() for c in candidates}
        matches = sorted({name for name in names if name and name.lower() in wanted})
        if not matches:
            raise InvalidInput(
                f"{role} file is missing a required column",
                file=role,
                field=field,
                expected=list(candidates),
                available=names,
            )
        if len(matches) > 1:
            raise InvalidInput(
                f"ambiguous column for {role}.{field}",
                file=role,
                field=field,
                column=matches[0],
                also_matched=matches,
            )
        resolved[field] = matches[0]
    return resolved


def _dup_or_none(names: list[str]) -> str | None:
    seen: set[str] = set()
    for name in names:
        if name and name in seen:
            return name
        seen.add(name)
    return None


def _cell(row: list[str], index: int) -> str:
    return row[index] if index < len(row) else ""


def _key(value: str, role: str, field: str, column: str, row_no: int) -> str:
    if not value.strip():
        raise InvalidInput(
            f"{role}.{field} is blank",
            file=role,
            row=row_no,
            column=column,
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise InvalidInput(
            f"{role}.{field} contains control characters",
            file=role,
            row=row_no,
            column=column,
        )
    return value


def _read_header(content: bytes, role: str) -> tuple[list[str], Any]:
    text = read_bounded(content, role)
    reader = csv.reader(StringIO(text, newline=""))
    try:
        header = next(reader, None)
    except csv.Error as exc:
        raise TooLarge(f"{role} file has an oversized field: {exc}", file=role) from None
    if header is None:
        raise InvalidInput(f"{role} file has no header row", file=role)
    names = [h.strip() for h in header]
    dup = _dup_or_none(names)
    if dup:
        raise InvalidInput("duplicate column name", file=role, column=dup)
    return names, reader


def parse_orders(
    content: bytes, explicit: dict[str, str] | None
) -> tuple[dict[str, str], list[OrderRow]]:
    names, reader = _read_header(content, "orders")
    mapping = _resolve_mapping("orders", names, explicit)
    idx = names.index(mapping["order_id"])
    out: list[OrderRow] = []
    try:
        for row_no, row in enumerate(reader, start=1):
            if not any(cell.strip() for cell in row):
                continue
            if len(out) >= MAX_ROWS_PER_TABLE:
                raise TooLarge(
                    f"orders file exceeds {MAX_ROWS_PER_TABLE} rows",
                    file="orders",
                    limit_rows=MAX_ROWS_PER_TABLE,
                )
            out.append(
                OrderRow(
                    row_no,
                    _key(_cell(row, idx), "orders", "order_id", mapping["order_id"], row_no),
                )
            )
    except csv.Error as exc:
        raise TooLarge(f"orders file has an oversized field: {exc}", file="orders") from None
    if not out:
        raise InvalidInput(
            "orders file has no data rows; there is nothing to reconcile",
            file="orders",
        )
    return mapping, out


def parse_items(
    content: bytes, explicit: dict[str, str] | None
) -> tuple[dict[str, str], list[ItemRow]]:
    names, reader = _read_header(content, "items")
    mapping = _resolve_mapping("items", names, explicit)
    oid = names.index(mapping["order_id"])
    iid = names.index(mapping["item_id"])
    out: list[ItemRow] = []
    try:
        for row_no, row in enumerate(reader, start=1):
            if not any(cell.strip() for cell in row):
                continue
            if len(out) >= MAX_ROWS_PER_TABLE:
                raise TooLarge(
                    f"items file exceeds {MAX_ROWS_PER_TABLE} rows",
                    file="items",
                    limit_rows=MAX_ROWS_PER_TABLE,
                )
            out.append(
                ItemRow(
                    row_no,
                    _key(_cell(row, oid), "items", "order_id", mapping["order_id"], row_no),
                    _key(_cell(row, iid), "items", "item_id", mapping["item_id"], row_no),
                )
            )
    except csv.Error as exc:
        raise TooLarge(f"items file has an oversized field: {exc}", file="items") from None
    return mapping, out


def parse_payments(
    content: bytes, explicit: dict[str, str] | None
) -> tuple[dict[str, str], list[PaymentRow]]:
    names, reader = _read_header(content, "payments")
    mapping = _resolve_mapping("payments", names, explicit)
    oid = names.index(mapping["order_id"])
    pid = names.index(mapping["payment_id"])
    amt = names.index(mapping["amount"])
    out: list[PaymentRow] = []
    try:
        for row_no, row in enumerate(reader, start=1):
            if not any(cell.strip() for cell in row):
                continue
            if len(out) >= MAX_ROWS_PER_TABLE:
                raise TooLarge(
                    f"payments file exceeds {MAX_ROWS_PER_TABLE} rows",
                    file="payments",
                    limit_rows=MAX_ROWS_PER_TABLE,
                )
            amount = _cell(row, amt)
            try:
                cents = parse_cents(amount)
            except AmountError as exc:
                raise InvalidInput(
                    str(exc),
                    file="payments",
                    row=row_no,
                    column=mapping["amount"],
                ) from None
            out.append(
                PaymentRow(
                    row_no,
                    _key(
                        _cell(row, oid), "payments", "order_id", mapping["order_id"], row_no
                    ),
                    _key(
                        _cell(row, pid),
                        "payments",
                        "payment_id",
                        mapping["payment_id"],
                        row_no,
                    ),
                    cents,
                )
            )
    except csv.Error as exc:
        raise TooLarge(
            f"payments file has an oversized field: {exc}", file="payments"
        ) from None
    return mapping, out


def _explicit_mapping(mapping_json: str | None) -> dict[str, dict[str, str] | None]:
    if not mapping_json:
        return {role: None for role in ROLES}
    try:
        raw: Any = json.loads(mapping_json)
    except json.JSONDecodeError:
        raise InvalidInput("mapping must be a JSON object") from None
    if not isinstance(raw, dict) or set(raw) - set(ROLES):
        raise InvalidInput(
            "mapping keys must be orders, items and payments",
            expected=list(ROLES),
        )
    out: dict[str, dict[str, str] | None] = {}
    for role in ROLES:
        value = raw.get(role)
        if value is None:
            out[role] = None
            continue
        if not isinstance(value, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in value.items()
        ):
            raise InvalidInput(
                f"{role} mapping must map field names to column names", file=role
            )
        out[role] = dict(value)
    return out


def ingest(
    orders_csv: bytes,
    items_csv: bytes,
    payments_csv: bytes,
    mapping_json: str | None = None,
) -> Ingested:
    """Parse the three uploads. Structural problems raise InvalidInput (422)
    or TooLarge (413) with safe row/column hints; no raw cell contents."""
    explicit = _explicit_mapping(mapping_json)
    orders_map, orders = parse_orders(orders_csv, explicit["orders"])
    items_map, items = parse_items(items_csv, explicit["items"])
    payments_map, payments = parse_payments(payments_csv, explicit["payments"])
    return Ingested(
        orders=tuple(orders),
        items=tuple(items),
        payments=tuple(payments),
        mapping={"orders": orders_map, "items": items_map, "payments": payments_map},
    )


def preview_mapping(
    orders_csv: bytes,
    items_csv: bytes,
    payments_csv: bytes,
    mapping_json: str | None = None,
) -> dict[str, dict[str, str]]:
    """Resolve the column mapping from headers only, before any analysis.
    No data rows are parsed, kept or executed."""
    explicit = _explicit_mapping(mapping_json)
    mapping: dict[str, dict[str, str]] = {}
    for role, content in (
        ("orders", orders_csv),
        ("items", items_csv),
        ("payments", payments_csv),
    ):
        names, _reader = _read_header(content, role)
        mapping[role] = _resolve_mapping(role, names, explicit[role])
    return mapping


def preview_columns(
    orders_csv: bytes,
    items_csv: bytes,
    payments_csv: bytes,
) -> dict[str, Any]:
    """Header-only detection for the interactive importer. Unlike
    preview_mapping, a missing or ambiguous column does not fail: the field
    maps to None and is reported as an issue with its candidate columns, so
    the user can choose. Structural header problems (no header, duplicate
    names, invalid UTF-8) still raise."""
    headers: dict[str, list[str]] = {}
    mapping: dict[str, dict[str, str | None]] = {}
    issues: list[dict[str, Any]] = []
    for role, content in (
        ("orders", orders_csv),
        ("items", items_csv),
        ("payments", payments_csv),
    ):
        names, _reader = _read_header(content, role)
        headers[role] = [n for n in names if n]
        mapping[role] = {}
        for field, candidates in CANDIDATES[role].items():
            wanted = {c.lower() for c in candidates}
            matches = sorted({n for n in names if n and n.lower() in wanted})
            if len(matches) == 1:
                mapping[role][field] = matches[0]
                continue
            mapping[role][field] = None
            issues.append(
                {
                    "file": role,
                    "field": field,
                    "problem": "ambiguous" if matches else "missing",
                    "candidates": matches,
                }
            )
    return {"mapping": mapping, "headers": headers, "issues": issues}
