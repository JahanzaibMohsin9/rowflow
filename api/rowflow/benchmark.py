"""A deterministic, fully original 2,000-order USD e-commerce benchmark.

Generated from a fixed seed with the standard library only, so it carries no
dataset licence and is byte-identical on every machine. It deliberately
contains every shape that breaks a naive item × payment join:

- multi-item orders (fan-out), up to 8 item lines;
- equal split payments (two installments of the same amount);
- mixed tenders (card + gift card) and occasional three-way splits;
- orders with zero item rows that still have a payment (gift cards, fees);
- unpaid orders with no payment records (their total must stay NULL);
- negative refund records;
- zero-padded order IDs ("0000042") and extra, reordered columns.
"""

from __future__ import annotations

import csv
import io
import random
from dataclasses import dataclass

SEED = 20261219
ORDER_COUNT = 2_000
CURRENCY = "USD"

_SKUS = [f"SKU-{n:04d}" for n in range(1, 241)]
_STATUSES = ["delivered"] * 8 + ["shipped", "invoiced", "canceled"]
_TENDERS = ["credit_card", "debit_card", "paypal", "apple_pay"]


@dataclass(frozen=True)
class Benchmark:
    orders_csv: bytes
    items_csv: bytes
    payments_csv: bytes


def _money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def _csv(rows: list[list[str]]) -> bytes:
    buffer = io.StringIO(newline="")
    csv.writer(buffer, lineterminator="\n").writerows(rows)
    return buffer.getvalue().encode("utf-8")


def _item_count(rng: random.Random) -> int:
    roll = rng.random()
    if roll < 0.04:
        return 0  # gift card / service fee: payment without item rows
    if roll < 0.52:
        return 1
    if roll < 0.80:
        return 2
    if roll < 0.93:
        return rng.randint(3, 4)
    return rng.randint(5, 8)


def generate(seed: int = SEED, order_count: int = ORDER_COUNT) -> Benchmark:
    rng = random.Random(seed)
    orders = [["order_status", "order_id", "customer_id", "created_at"]]
    items = [["sku", "order_id", "order_item_id", "unit_price"]]
    payments = [["order_id", "payment_type", "payment_value", "payment_sequential"]]

    for n in range(1, order_count + 1):
        order_id = f"{n:07d}"  # leading zeros must survive as text
        day = 1 + (n * 7) % 28
        orders.append(
            [
                rng.choice(_STATUSES),
                order_id,
                f"cust-{rng.randint(1, 900):04d}",
                f"2026-11-{day:02d}",
            ]
        )

        count = _item_count(rng)
        total = 0
        for line in range(1, count + 1):
            price = rng.randint(499, 24999)
            total += price
            items.append([rng.choice(_SKUS), order_id, str(line), _money(price)])
        if count == 0:
            total = rng.choice([2500, 5000, 10000])  # gift card value
        else:
            total += rng.choice([0, 0, 499, 999])  # shipping

        roll = rng.random()
        records: list[tuple[str, int]] = []
        if roll < 0.025:
            pass  # unpaid: no payment records, total must be NULL
        elif roll < 0.11:
            # Equal split: two installments of exactly the same amount.
            half = total // 2
            records = [("credit_card", half), ("credit_card", half)]
        elif roll < 0.19:
            gift = min(total - 100, rng.choice([1000, 2500, 5000]))
            records = [("gift_card", gift), (rng.choice(_TENDERS), total - gift)]
        elif roll < 0.22:
            a = total // 3
            b = total // 3
            records = [("credit_card", a), ("paypal", b), ("gift_card", total - a - b)]
        else:
            records = [(rng.choice(_TENDERS), total)]

        if records and count > 0 and rng.random() < 0.04:
            # Partial refund recorded as a negative payment record.
            refund = -min(total - 1, rng.randint(1, 4) * 500)
            records.append(("refund", refund))

        for seq, (tender, cents) in enumerate(records, start=1):
            payments.append([order_id, tender, _money(cents), str(seq)])

    return Benchmark(_csv(orders), _csv(items), _csv(payments))


def main(argv: list[str] | None = None) -> int:
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(
        prog="python -m rowflow.benchmark",
        description="Write the deterministic 2,000-order USD benchmark as CSV files.",
    )
    parser.add_argument("--out", required=True, help="folder for orders/items/payments.csv")
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    data = generate()
    for name, content in (
        ("orders", data.orders_csv),
        ("items", data.items_csv),
        ("payments", data.payments_csv),
    ):
        (out / f"{name}.csv").write_bytes(content)
    print(f"wrote orders.csv, items.csv, payments.csv to {out} (seed {SEED}, {CURRENCY})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
