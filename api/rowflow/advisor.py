"""Optional live advisor (Fireworks Nexus Auto). OFF unless the request
explicitly asks for advice AND a FIREWORKS_API_KEY is configured.

Privacy: the request body carries only a fixed structural summary — role
aliases, key multiplicities, missingness and equal-amount counts. No order
ids, no rows, no column names, no file names, no user SQL.

Trust: a model can only SELECT a prewritten template. It can never write
SQL, and it can never approve a result — local deterministic checks decide
that. Without a key, on error, on timeout or on a malformed response the
app answers "Built-in checks only" and stays fully useful.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .reference import Reference

API_URL = "https://api.fireworks.ai/inference/v1/chat/completions"
MODEL = "auto"
TIMEOUT_SECONDS = 8.0
MAX_RESPONSE_BYTES = 64 * 1024
PER_RUN_LIMIT = 3
REASON_MAX = 200

# Only plans that map to a prewritten template, or a request for human
# clarification. There is no payments-only template, so it is not offered.
PLAN_KEYS = ("group_children", "distinct_amounts", "ask_user")
EXECUTABLE_PLANS = ("group_children", "distinct_amounts")
FORBIDDEN_IN_REASON = ("<", "```", "select ", "insert ", "update ", "drop ", "http://", "https://")

SYSTEM_PROMPT = (
    "You advise on SQL fan-out bugs in an order report that joins an order "
    "table to two child tables (items and payments) and sums payments once "
    "per order. You see only structural counts. Choose one repair plan. "
    "Respond with a single JSON object, nothing else, exactly this shape: "
    '{"plan": "group_children" | "distinct_amounts" | "ask_user", '
    '"reason": "one short plain-text sentence", "review": false}. '
    "Use ask_user when the counts do not support a confident choice. "
    "The reason must be plain text: no HTML, no code, no SQL, no URLs."
)


class AdvicePlan(BaseModel):
    """Strict response contract. Extra keys are forbidden."""

    model_config = ConfigDict(extra="forbid")

    plan: str = Field(pattern="^(group_children|distinct_amounts|ask_user)$")
    reason: str = Field(min_length=1, max_length=REASON_MAX)
    review: bool


class Advisory(BaseModel):
    status: str  # ok | unavailable | invalid | timeout | error | rate_limited
    note: str = "Built-in checks only"
    model: str | None = None
    plan: str | None = None
    reason: str | None = None
    review: bool = False
    executed: bool = False  # the proposed template ran locally and was verified
    needs_clarification: bool = False  # the model asked the analyst instead of proposing
    elapsed_ms: int = 0


def load_api_key() -> str | None:
    """Read FIREWORKS_API_KEY from the environment or the root .env. Never
    logged, never returned to a client."""
    key = os.environ.get("FIREWORKS_API_KEY", "").strip()
    if key:
        return key
    try:
        from dotenv import dotenv_values

        root = Path(__file__).resolve().parents[2]
        values = dotenv_values(root / ".env")
        key = (values.get("FIREWORKS_API_KEY") or "").strip()
        return key or None
    except Exception:  # noqa: BLE001 - a missing .env just disables advice
        return None


def structural_summary(ref: Reference, currency: str = "BRL") -> dict[str, Any]:
    """Fixed, aggregate-only view of the run. Nothing here identifies the
    source data."""
    orders = list(ref.orders.values())
    item_counts = [f.item_count for f in orders]
    payment_counts = [f.payment_count for f in orders]
    return {
        "grain": "one row per order",
        "metric": "sum of recorded payment records per order",
        "currency": currency,
        "parent_table": {"rows": ref.order_count, "distinct_keys": ref.order_count},
        "item_child": {
            "rows": ref.item_rows,
            "parents_with_children": sum(1 for c in item_counts if c > 0),
            "parents_with_multiple_children": sum(1 for c in item_counts if c > 1),
            "max_children_per_parent": max(item_counts, default=0),
        },
        "payment_child": {
            "rows": ref.payment_rows,
            "parents_with_children": sum(1 for c in payment_counts if c > 0),
            "parents_with_multiple_children": sum(1 for c in payment_counts if c > 1),
            "max_children_per_parent": max(payment_counts, default=0),
            "parents_with_equal_amount_children": len(ref.orders_with_equal_amounts),
        },
        "missingness": {
            "parents_without_items": len(ref.orders_without_items),
            "parents_without_payments": len(ref.orders_without_payments),
        },
    }


def _unavailable(**overrides: Any) -> Advisory:
    return Advisory(status="unavailable", **overrides)


def _parse_advice(text: str) -> AdvicePlan | None:
    text = text.strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        raw = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(raw, dict):
        return None
    raw["plan"] = str(raw.get("plan", ""))
    raw["reason"] = str(raw.get("reason", ""))
    try:
        plan = AdvicePlan(**raw)
    except ValidationError:
        return None
    if any(bad in plan.reason.lower() for bad in FORBIDDEN_IN_REASON):
        return None
    if any(ord(ch) < 32 and ch not in " " for ch in plan.reason):
        return None
    return plan


async def request_advice(
    ref: Reference, client: httpx.AsyncClient | None = None, currency: str = "BRL"
) -> Advisory:
    """One bounded, consent-gated advice call. The caller reserves the
    per-run quota BEFORE awaiting this, so concurrent requests cannot
    overspend. Mock transports are injected in tests; the live path needs a
    configured key."""
    key = load_api_key()
    if not key:
        return _unavailable()

    payload = {
        "model": MODEL,
        "max_tokens": 120,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(structural_summary(ref, currency))},
        ],
    }
    headers = {"Authorization": f"Bearer {key}"}
    started = time.perf_counter()

    def finish(**fields: Any) -> Advisory:
        fields.setdefault("elapsed_ms", round((time.perf_counter() - started) * 1000))
        return Advisory(**fields)

    own_client = client is None
    if own_client:
        client = httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False)
    try:
        response = await client.post(
            API_URL,
            headers=headers,
            json=payload,
        )
    except httpx.TimeoutException:
        return finish(status="timeout")
    except httpx.HTTPError:
        return finish(status="error")
    finally:
        if own_client:
            await client.aclose()

    if response.status_code in (401, 403, 429):
        return finish(status="unavailable", note=f"Provider returned {response.status_code}")
    if response.status_code != 200:
        return finish(status="error")

    try:
        body = json.loads(response.text[:MAX_RESPONSE_BYTES])
        served_model = body.get("model")
        text = body["choices"][0]["message"]["content"]
    except (json.JSONDecodeError, KeyError, IndexError, TypeError):
        return finish(status="invalid")

    plan = _parse_advice(text)
    if plan is None:
        return finish(status="invalid")

    return finish(
        status="ok",
        note="Suggestion only — local checks decide validity",
        model=str(served_model) if served_model else None,
        plan=plan.plan,
        reason=plan.reason,
        review=plan.review,
    )
