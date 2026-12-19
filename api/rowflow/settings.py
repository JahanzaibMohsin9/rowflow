"""Deployment settings, read from the environment once at startup.

ROWFLOW_PUBLIC_DEMO=1 turns a local tool into a safe public demo:
smaller upload and row limits, more concurrent runs with a shorter idle
expiry, and the optional model advisor disabled, so visitors can never
trigger paid calls. The sample, the 2,000-order benchmark, the custom SQL
tester and export keep working.

ROWFLOW_STATIC_DIR points at the built frontend (web/dist) so one process
serves the UI and the API; defaults to ../web/dist when it exists.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import ingestion, reference, runs

LOCAL_LIMITS: dict[str, int] = {
    "max_file_bytes": 25 * 1024 * 1024,
    "max_rows_per_table": 250_000,
    "max_expanded_join_rows": 2_000_000,
    "max_runs": 8,
    "idle_seconds": 30 * 60,
}
PUBLIC_DEMO_LIMITS: dict[str, int] = {
    "max_file_bytes": 2 * 1024 * 1024,
    "max_rows_per_table": 20_000,
    "max_expanded_join_rows": 200_000,
    "max_runs": 24,
    "idle_seconds": 10 * 60,
}

PUBLIC_DEMO = False
LIMITS: dict[str, int] = dict(LOCAL_LIMITS)


def env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def configure(public_demo: bool) -> dict[str, Any]:
    """Apply one mode's limits to the modules that enforce them. Called once
    at startup (and by tests, which restore local mode afterwards)."""
    global PUBLIC_DEMO, LIMITS
    PUBLIC_DEMO = public_demo
    LIMITS = dict(PUBLIC_DEMO_LIMITS if public_demo else LOCAL_LIMITS)
    ingestion.MAX_FILE_BYTES = LIMITS["max_file_bytes"]
    ingestion.MAX_ROWS_PER_TABLE = LIMITS["max_rows_per_table"]
    ingestion.MAX_EXPANDED_JOIN_ROWS = LIMITS["max_expanded_join_rows"]
    reference.MAX_EXPANDED_JOIN_ROWS = LIMITS["max_expanded_join_rows"]
    runs.MAX_RUNS = LIMITS["max_runs"]
    runs.TTL_IDLE_SECONDS = LIMITS["idle_seconds"]
    return public_config()


def public_config() -> dict[str, Any]:
    """What the frontend needs to know; contains no secrets."""
    return {
        "public_demo": PUBLIC_DEMO,
        "advisor_enabled": not PUBLIC_DEMO,
        "max_file_bytes": LIMITS["max_file_bytes"],
        "max_rows_per_table": LIMITS["max_rows_per_table"],
    }


def static_dir() -> Path | None:
    configured = os.environ.get("ROWFLOW_STATIC_DIR")
    candidate = (
        Path(configured)
        if configured
        else Path(__file__).resolve().parent.parent.parent / "web" / "dist"
    )
    return candidate if (candidate / "index.html").is_file() else None
