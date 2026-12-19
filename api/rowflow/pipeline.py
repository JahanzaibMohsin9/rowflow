"""Build a verified run from three CSV payloads. Shared by the HTTP API and
the `rowflow.check` command line, so both use exactly the same ingestion,
independent reference, DuckDB load and baseline verification."""

from __future__ import annotations

from . import engine, reports
from .ingestion import ingest
from .reference import build_reference
from .runs import Run, new_run_id, new_run_secret
from .strategies import BASELINE


def build_run(
    uploaded: dict[str, bytes], currency: str, mapping: str | None = None
) -> Run:
    ingested = ingest(
        uploaded["orders"], uploaded["items"], uploaded["payments"], mapping
    )
    reference = build_reference(ingested)
    db = engine.open_db()
    try:
        engine.load(db, ingested)
        blocked = (
            "orphan_children"
            if reference.orphan_items or reference.orphan_payments
            else None
        )
        run = Run(
            id=new_run_id(),
            secret=new_run_secret(),
            db=db,
            ingested=ingested,
            reference=reference,
            warnings=reports.warnings_for(reference),
            blocked=blocked,
            currency=currency,
        )
        reports.execute_strategy(run, BASELINE)
    except Exception:
        db.close()
        raise
    return run
