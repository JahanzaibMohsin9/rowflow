"""Three deterministic, 100%-original, licence-clean multi-table benchmarks
for the any-table conservation vertical. Standard library only, fixed seeds,
byte-identical on every machine, ~600 grain rows each.

Each benchmark ships realistic traps: multi-hop fan-out, equal amounts that
SUM(DISTINCT) silently drops, zero-child rows, NULL totals that COALESCE
turns into 0, negative adjustments, filtered statuses and zero-padded IDs.
"""

from __future__ import annotations

import csv
import io
import random
from dataclasses import dataclass
from typing import Any

GRAIN_ROWS = 600


@dataclass(frozen=True)
class GeneralBenchmark:
    key: str
    label: str
    description: str
    files: dict[str, bytes]
    contract: dict[str, Any]
    presets: tuple[dict[str, str], ...]


def _csv(rows: list[list[str]]) -> bytes:
    buffer = io.StringIO(newline="")
    csv.writer(buffer, lineterminator="\n").writerows(rows)
    return buffer.getvalue().encode("utf-8")


def _money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"


# ------------------------------------------------------------------ saas_arr


def _saas_arr(seed: int | None = None) -> GeneralBenchmark:
    rng = random.Random(101 if seed is None else seed)
    accounts = [["account_id", "tier", "region"]]
    seats = [["account_id", "seat_id", "role"]]
    invoices = [["account_id", "invoice_id", "amount_usd", "status"]]
    credits = [["account_id", "credit_id", "amount_usd"]]
    tiers = ["starter", "growth", "enterprise"]
    regions = ["us", "eu", "apac"]
    for n in range(1, GRAIN_ROWS + 1):
        aid = f"{n:06d}"
        accounts.append([aid, rng.choice(tiers), rng.choice(regions)])
        seat_count = 0 if rng.random() < 0.08 else rng.randint(1, 6)
        for j in range(1, seat_count + 1):
            seats.append([aid, f"S{n:06d}{j:02d}", rng.choice(["admin", "member", "viewer"])])
        inv_count = rng.randint(1, 4)
        no_paid = n % 17 == 0
        first_paid = rng.randint(4900, 199900)
        for j in range(1, inv_count + 1):
            status = rng.choice(["unpaid", "void"]) if no_paid else rng.choice(
                ["paid", "paid", "paid", "unpaid", "void"]
            )
            amount = first_paid if (j == 2 and n % 9 == 0) else rng.randint(4900, 199900)
            invoices.append([aid, f"INV{n:06d}{j:02d}", _money(amount), status])
        cr_count = 0 if rng.random() < 0.2 else rng.randint(1, 2)
        first_credit = rng.randint(500, 25000)
        negative_credit = rng.random() < 0.12  # negative adjustment
        for j in range(1, cr_count + 1):
            if j == 2 and n % 7 == 0:
                amount = first_credit  # equal credits: SUM(DISTINCT) trap
            elif j == 1:
                amount = first_credit
            else:
                amount = rng.randint(500, 25000)
            if negative_credit:
                amount = -amount
            credits.append([aid, f"CR{n:06d}{j:02d}", _money(amount)])
    contract = {
        "grain_table": "accounts",
        "grain_key": "account_id",
        "metrics": [
            {
                "table": "invoices", "key_col": "account_id", "amount_col": "amount_usd",
                "output_col": "paid_invoice_cents", "filter_col": "status",
                "filter_value": "paid", "scale": 100,
            },
            {
                "table": "credits", "key_col": "account_id", "amount_col": "amount_usd",
                "output_col": "credit_cents", "scale": 100,
            },
        ],
        "passthrough_cols": ["tier", "region"],
        "detail_tables": ["seats"],
    }
    presets = (
        {
            "key": "saas_where_on_left_join",
            "label": "WHERE on the LEFT JOINed invoices drops unpaid accounts",
            "why": "Filtering i.status = 'paid' in the outer WHERE turns the LEFT JOIN into an INNER JOIN and drops accounts without paid invoices; joining credits directly also multiplies them by each invoice row.",
            "sql": """SELECT a.account_id, a.tier, a.region,
       SUM(CAST(i.amount_usd AS DECIMAL(18, 2)) * 100) AS paid_invoice_cents,
       SUM(CAST(c.amount_usd AS DECIMAL(18, 2)) * 100) AS credit_cents
FROM accounts a
LEFT JOIN invoices i ON i.account_id = a.account_id
LEFT JOIN credits c ON c.account_id = a.account_id
WHERE i.status = 'paid'
GROUP BY a.account_id, a.tier, a.region""",
        },
        {
            "key": "saas_sum_distinct_credits",
            "label": "SUM(DISTINCT) on credits drops equal credit amounts",
            "why": "Two separate credits of the same amount collapse into one.",
            "sql": """WITH inv AS (
  SELECT account_id,
         SUM(CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS paid_cents
  FROM invoices WHERE status = 'paid' GROUP BY account_id
),
cr AS (
  SELECT account_id,
         SUM(DISTINCT CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS credit_cents
  FROM credits GROUP BY account_id
)
SELECT a.account_id, a.tier, a.region,
       inv.paid_cents AS paid_invoice_cents, cr.credit_cents AS credit_cents
FROM accounts a
LEFT JOIN inv ON inv.account_id = a.account_id
LEFT JOIN cr ON cr.account_id = a.account_id""",
        },
        {
            "key": "saas_coalesce_zero",
            "label": "COALESCE(SUM, 0) turns missing totals into 0",
            "why": "Accounts with no paid invoices or no credits have no total; reporting 0 hides that, even though the grand total is unchanged.",
            "sql": """WITH inv AS (
  SELECT account_id,
         SUM(CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS paid_cents
  FROM invoices WHERE status = 'paid' GROUP BY account_id
),
cr AS (
  SELECT account_id,
         SUM(CAST(amount_usd AS DECIMAL(18, 2)) * 100) AS credit_cents
  FROM credits GROUP BY account_id
)
SELECT a.account_id, a.tier, a.region,
       COALESCE(inv.paid_cents, 0) AS paid_invoice_cents,
       COALESCE(cr.credit_cents, 0) AS credit_cents
FROM accounts a
LEFT JOIN inv ON inv.account_id = a.account_id
LEFT JOIN cr ON cr.account_id = a.account_id""",
        },
    )
    return GeneralBenchmark(
        key="saas_arr",
        label="SaaS B2B billing",
        description="accounts + seats + invoices (status='paid') + credits: conserve paid_invoice_cents and credit_cents, preserving tier and region.",
        files={
            "accounts.csv": _csv(accounts),
            "seats.csv": _csv(seats),
            "invoices.csv": _csv(invoices),
            "credits.csv": _csv(credits),
        },
        contract=contract,
        presets=presets,
    )


# ------------------------------------------------------------------ ad_roas


def _ad_roas(seed: int | None = None) -> GeneralBenchmark:
    rng = random.Random(202 if seed is None else seed)
    campaigns = [["campaign_id", "channel"]]
    creatives = [["campaign_id", "creative_id", "format"]]
    ad_spend = [["campaign_id", "spend_id", "spend_usd"]]
    conversions = [["campaign_id", "conv_id", "revenue_usd"]]
    channels = ["search", "social", "video", "display"]
    for n in range(1, GRAIN_ROWS + 1):
        cid = f"{n:06d}"
        campaigns.append([cid, rng.choice(channels)])
        cr_count = 0 if rng.random() < 0.10 else rng.randint(1, 5)
        for j in range(1, cr_count + 1):
            creatives.append([cid, f"CR{n:06d}{j:02d}", rng.choice(["image", "video", "carousel"])])
        spend_count = rng.randint(1, 3)
        first_spend = rng.randint(1000, 90000)
        for j in range(1, spend_count + 1):
            if j == 1 or (j == 2 and n % 8 == 0):
                amount = first_spend  # equal spend rows on j=2: SUM(DISTINCT) trap
            else:
                amount = rng.randint(1000, 90000)
            ad_spend.append([cid, f"SP{n:06d}{j:02d}", _money(amount)])
        conv_count = 0 if rng.random() < 0.15 else rng.randint(1, 4)
        first_rev = rng.randint(500, 50000)
        for j in range(1, conv_count + 1):
            if j == 1 or (j == 2 and n % 11 == 0):
                amount = first_rev  # equal conversions on j=2: SUM(DISTINCT) trap
            else:
                amount = rng.randint(500, 50000)
            conversions.append([cid, f"CV{n:06d}{j:02d}", _money(amount)])
    contract = {
        "grain_table": "campaigns",
        "grain_key": "campaign_id",
        "metrics": [
            {
                "table": "ad_spend", "key_col": "campaign_id", "amount_col": "spend_usd",
                "output_col": "spend_cents", "scale": 100,
            },
            {
                "table": "conversions", "key_col": "campaign_id",
                "amount_col": "revenue_usd", "output_col": "revenue_cents", "scale": 100,
            },
        ],
        "passthrough_cols": ["channel"],
        "detail_tables": ["creatives"],
    }
    presets = (
        {
            "key": "roas_double_fanout",
            "label": "Creatives, spend and conversions joined at once multiply both metrics",
            "why": "Each spend and conversion row repeats for every creative, and for every row of the other fact table: a double fan-out on two metrics at the same time.",
            "sql": """SELECT c.campaign_id, c.channel,
       SUM(CAST(s.spend_usd AS DECIMAL(18, 2)) * 100) AS spend_cents,
       SUM(CAST(v.revenue_usd AS DECIMAL(18, 2)) * 100) AS revenue_cents
FROM campaigns c
LEFT JOIN creatives cr ON cr.campaign_id = c.campaign_id
LEFT JOIN ad_spend s ON s.campaign_id = c.campaign_id
LEFT JOIN conversions v ON v.campaign_id = c.campaign_id
GROUP BY c.campaign_id, c.channel""",
        },
        {
            "key": "roas_inner_join_conversions",
            "label": "INNER JOIN conversions drops campaigns without revenue",
            "why": "A campaign with spend but no conversions must still appear with revenue NULL; an INNER JOIN removes it.",
            "sql": """WITH sp AS (
  SELECT campaign_id,
         SUM(CAST(spend_usd AS DECIMAL(18, 2)) * 100) AS spend_cents
  FROM ad_spend GROUP BY campaign_id
),
cv AS (
  SELECT campaign_id,
         SUM(CAST(revenue_usd AS DECIMAL(18, 2)) * 100) AS revenue_cents
  FROM conversions GROUP BY campaign_id
)
SELECT c.campaign_id, c.channel, sp.spend_cents, cv.revenue_cents
FROM campaigns c
JOIN sp ON sp.campaign_id = c.campaign_id
JOIN cv ON cv.campaign_id = c.campaign_id""",
        },
        {
            "key": "roas_sum_distinct_spend",
            "label": "SUM(DISTINCT) on spend drops equal spend rows",
            "why": "Two separate spend records of the same amount collapse into one.",
            "sql": """WITH sp AS (
  SELECT campaign_id,
         SUM(DISTINCT CAST(spend_usd AS DECIMAL(18, 2)) * 100) AS spend_cents
  FROM ad_spend GROUP BY campaign_id
),
cv AS (
  SELECT campaign_id,
         SUM(CAST(revenue_usd AS DECIMAL(18, 2)) * 100) AS revenue_cents
  FROM conversions GROUP BY campaign_id
)
SELECT c.campaign_id, c.channel, sp.spend_cents, cv.revenue_cents
FROM campaigns c
LEFT JOIN sp ON sp.campaign_id = c.campaign_id
LEFT JOIN cv ON cv.campaign_id = c.campaign_id""",
        },
    )
    return GeneralBenchmark(
        key="ad_roas",
        label="Marketing attribution",
        description="campaigns + creatives + ad_spend + conversions: conserve spend_cents and revenue_cents across a 4-table double fan-out, preserving channel.",
        files={
            "campaigns.csv": _csv(campaigns),
            "creatives.csv": _csv(creatives),
            "ad_spend.csv": _csv(ad_spend),
            "conversions.csv": _csv(conversions),
        },
        contract=contract,
        presets=presets,
    )


# ------------------------------------------------------------ health_claims


def _health_claims(seed: int | None = None) -> GeneralBenchmark:
    rng = random.Random(303 if seed is None else seed)
    patients = [["patient_id", "plan_code"]]
    encounters = [["patient_id", "encounter_id", "dept"]]
    procedures = [["encounter_id", "proc_id", "code"]]
    claims = [["patient_id", "claim_id", "paid_usd", "status"]]
    plans = ["gold", "silver", "bronze"]
    depts = ["er", "outpatient", "surgery"]
    codes = ["CPT-100", "CPT-220", "CPT-315", "CPT-440", "CPT-512"]
    for n in range(1, GRAIN_ROWS + 1):
        pid = f"{n:06d}"
        patients.append([pid, rng.choice(plans)])
        enc_count = 0 if rng.random() < 0.08 else rng.randint(1, 4)
        for j in range(1, enc_count + 1):
            eid = f"E{n:06d}{j:02d}"
            encounters.append([pid, eid, rng.choice(depts)])
            proc_count = 0 if rng.random() < 0.15 else rng.randint(1, 3)
            for k in range(1, proc_count + 1):
                procedures.append([eid, f"P{n:06d}{j:02d}{k:02d}", rng.choice(codes)])
        claim_count = 0 if rng.random() < 0.15 else rng.randint(1, 3)
        no_approved = n % 13 == 0
        first_approved = rng.randint(2000, 120000)
        approved_seen = 0
        for j in range(1, claim_count + 1):
            status = rng.choice(["denied", "pending"]) if no_approved else rng.choice(
                ["approved", "approved", "denied", "pending"]
            )
            amount = rng.randint(2000, 120000)
            if status == "approved":
                approved_seen += 1
                if approved_seen == 1:
                    first_approved = amount
                elif n % 10 == 0:
                    amount = first_approved  # equal approved claims: SUM(DISTINCT) trap
            claims.append([pid, f"CL{n:06d}{j:02d}", _money(amount), status])
    contract = {
        "grain_table": "patients",
        "grain_key": "patient_id",
        "metrics": [
            {
                "table": "claims", "key_col": "patient_id", "amount_col": "paid_usd",
                "output_col": "approved_claim_cents", "filter_col": "status",
                "filter_value": "approved", "scale": 100,
            },
        ],
        "passthrough_cols": ["plan_code"],
        "detail_tables": ["encounters", "procedures"],
    }
    presets = (
        {
            "key": "claims_multi_hop_fanout",
            "label": "Multi-hop encounters -> procedures fan-out multiplies claims",
            "why": "Joining patients to encounters, procedures and claims in one query repeats each claim for every encounter x procedure row, and the outer WHERE on status drops patients without approved claims.",
            "sql": """SELECT p.patient_id, p.plan_code,
       SUM(CAST(c.paid_usd AS DECIMAL(18, 2)) * 100) AS approved_claim_cents
FROM patients p
LEFT JOIN encounters e ON e.patient_id = p.patient_id
LEFT JOIN procedures pr ON pr.encounter_id = e.encounter_id
LEFT JOIN claims c ON c.patient_id = p.patient_id
WHERE c.status = 'approved'
GROUP BY p.patient_id, p.plan_code""",
        },
        {
            "key": "claims_wrong_join_key",
            "label": "Claims joined on claim_id = patient_id (wrong join key)",
            "why": "Claims carry patient_id; joining on the claim id matches almost nothing, so almost every total is missing.",
            "sql": """SELECT p.patient_id, p.plan_code,
       SUM(CAST(c.paid_usd AS DECIMAL(18, 2)) * 100) AS approved_claim_cents
FROM patients p
LEFT JOIN claims c
  ON c.claim_id = p.patient_id AND c.status = 'approved'
GROUP BY p.patient_id, p.plan_code""",
        },
        {
            "key": "claims_missing_filter_coalesce",
            "label": "Missing status filter plus COALESCE(SUM, 0)",
            "why": "Without status = 'approved' denied and pending claims are counted, and COALESCE turns patients with no approved claim into 0 instead of NULL.",
            "sql": """WITH cl AS (
  SELECT patient_id,
         COALESCE(SUM(CAST(paid_usd AS DECIMAL(18, 2)) * 100), 0) AS approved_claim_cents
  FROM claims GROUP BY patient_id
)
SELECT p.patient_id, p.plan_code, cl.approved_claim_cents
FROM patients p
LEFT JOIN cl ON cl.patient_id = p.patient_id""",
        },
    )
    return GeneralBenchmark(
        key="health_claims",
        label="Healthcare claims",
        description="patients + encounters + procedures + claims (status='approved'): multi-hop fan-out colliding with claims, preserving plan_code.",
        files={
            "patients.csv": _csv(patients),
            "encounters.csv": _csv(encounters),
            "procedures.csv": _csv(procedures),
            "claims.csv": _csv(claims),
        },
        contract=contract,
        presets=presets,
    )


_BUILDERS = {
    "saas_arr": _saas_arr,
    "ad_roas": _ad_roas,
    "health_claims": _health_claims,
}
BENCHMARK_KEYS = tuple(_BUILDERS)


def generate(key: str, *, seed: int | None = None) -> GeneralBenchmark:
    if key not in _BUILDERS:
        raise KeyError(key)
    return _BUILDERS[key](seed)


def metadata() -> list[dict[str, Any]]:
    """Static metadata for GET /api/general/presets (no rows generated)."""
    out = []
    for key in BENCHMARK_KEYS:
        bench = generate(key)
        out.append(
            {
                "key": bench.key,
                "label": bench.label,
                "description": bench.description,
                "tables": [
                    {"name": name[:-4], "rows": data.count(b"\n") - 1}
                    for name, data in bench.files.items()
                ],
                "contract": bench.contract,
                "presets": [dict(p) for p in bench.presets],
            }
        )
    return out
