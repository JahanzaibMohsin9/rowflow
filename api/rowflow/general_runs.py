"""In-memory store and construction for general any-table runs. Separate
from the orders/items/payments RunStore so that engine is untouched."""

from __future__ import annotations

import contextlib
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import duckdb

from . import engine, settings
from .errors import RunExpired, RunNotFound
from .general_oracle import (
    Contract,
    GeneralOracle,
    Table,
    build_oracle,
    ingest_and_build,
)
from .runs import new_run_id

REMEMBER_EXPIRED = 64


@dataclass
class GeneralRun:
    id: str
    db: duckdb.DuckDBPyConnection
    tables: dict[str, Table]
    contract: Contract
    oracle: GeneralOracle
    last_verified_sql: str | None = None
    race_calls: int = 0
    created: float = field(default_factory=time.monotonic)
    last_used: float = field(default_factory=time.monotonic)
    lock: threading.RLock = field(default_factory=threading.RLock)

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.db.close()


class GeneralRunStore:
    """Bounded like RunStore, but reads the active mode's limits live so
    ROWFLOW_PUBLIC_DEMO applies without re-importing."""

    def __init__(self) -> None:
        self._runs: dict[str, GeneralRun] = {}
        self._expired: deque[str] = deque(maxlen=REMEMBER_EXPIRED)
        self._lock = threading.Lock()

    def _purge(self, now: float) -> None:
        ttl = settings.LIMITS["idle_seconds"]
        expired = [rid for rid, run in self._runs.items() if now - run.last_used > ttl]
        for rid in expired:
            self._runs.pop(rid).close()
            self._expired.append(rid)

    def add(self, run: GeneralRun) -> None:
        with self._lock:
            self._purge(time.monotonic())
            while len(self._runs) >= settings.LIMITS["max_runs"]:
                oldest = min(self._runs.values(), key=lambda r: r.last_used)
                self._runs.pop(oldest.id).close()
                self._expired.append(oldest.id)
            self._runs[run.id] = run

    def get(self, run_id: str) -> GeneralRun:
        with self._lock:
            self._purge(time.monotonic())
            run = self._runs.get(run_id)
            if run is not None:
                run.last_used = time.monotonic()
                return run
        if run_id in self._expired:
            raise RunExpired("Run expired; import the files again")
        raise RunNotFound("Run not found; it may have been discarded")

    def delete(self, run_id: str) -> None:
        with self._lock:
            self._purge(time.monotonic())
            run = self._runs.pop(run_id, None)
        if run is None:
            if run_id in self._expired:
                raise RunExpired("Run expired; import the files again")
            raise RunNotFound("Run not found; it may have been discarded")
        run.close()

    def clear(self) -> None:
        with self._lock:
            runs = list(self._runs.values())
            self._runs.clear()
        for run in runs:
            run.close()

    def __len__(self) -> int:
        with self._lock:
            return len(self._runs)


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def load_tables(db: duckdb.DuckDBPyConnection, tables: dict[str, Table]) -> None:
    """Create one VARCHAR table per CSV and insert raw text rows using the
    engine's escaped-literal loader (no parameter binding cost)."""
    for name, table in tables.items():
        cols = ", ".join(f"{_quote(c)} VARCHAR" for c in table.columns)
        db.execute(f"CREATE TABLE {_quote(name)} ({cols})")
        engine._insert_rows(db, _quote(name), list(table.rows))


def build_general_run(files: dict[str, bytes], contract_raw: str | dict[str, Any]) -> GeneralRun:
    ingested = ingest_and_build(files, contract_raw)
    oracle = build_oracle(ingested.tables, ingested.contract)
    db = engine.open_db()  # external access + extension loading disabled
    try:
        load_tables(db, ingested.tables)
    except Exception:
        db.close()
        raise
    return GeneralRun(
        id=new_run_id(),
        db=db,
        tables=ingested.tables,
        contract=ingested.contract,
        oracle=oracle,
    )


def run_summary(run: GeneralRun) -> dict[str, Any]:
    return {
        "run_id": run.id,
        "contract": run.contract.as_dict(),
        "tables": [
            {
                "name": name,
                "rows": len(table.rows),
                "columns": list(table.columns),
            }
            for name, table in run.tables.items()
        ],
        "oracle": run.oracle.summary(),
    }
