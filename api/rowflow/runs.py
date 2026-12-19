"""Bounded in-process run store.

Random opaque run IDs, one DuckDB connection per run guarded by a per-run
lock, explicit close and a short idle TTL. Data lives in memory only.
"""

from __future__ import annotations

import contextlib
import hmac
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import duckdb

from .errors import RunExpired, RunNotFound
from .ingestion import Ingested
from .reference import Reference

TTL_IDLE_SECONDS = 30 * 60
MAX_RUNS = 8
REMEMBER_EXPIRED = 64


@dataclass
class Run:
    id: str
    secret: bytes
    db: duckdb.DuckDBPyConnection
    ingested: Ingested
    reference: Reference
    warnings: list[dict[str, Any]]
    blocked: str | None
    currency: str = "BRL"
    results: dict[str, dict[str, Any]] = field(default_factory=dict)
    row_cache: dict[str, dict[str, Any]] = field(default_factory=dict)
    advice_calls: int = 0
    repair_calls: int = 0
    created: float = field(default_factory=time.monotonic)
    last_used: float = field(default_factory=time.monotonic)
    lock: threading.RLock = field(default_factory=threading.RLock)
    _order_keys: dict[str, str] = field(default_factory=dict)
    _key_orders: dict[str, str] = field(default_factory=dict)

    def order_key(self, order_id: str) -> str:
        """Opaque URL key: source IDs never appear in request paths."""
        key = self._order_keys.get(order_id)
        if key is None:
            key = hmac.new(self.secret, order_id.encode("utf-8"), "sha256").hexdigest()[:16]
            self._order_keys[order_id] = key
            self._key_orders[key] = order_id
        return key

    def order_id_for(self, key: str) -> str | None:
        return self._key_orders.get(key)

    def close(self) -> None:
        with contextlib.suppress(Exception):  # closing must never raise
            self.db.close()


class RunStore:
    def __init__(self, ttl_seconds: float = TTL_IDLE_SECONDS, max_runs: int = MAX_RUNS):
        self.ttl_seconds = ttl_seconds
        self.max_runs = max_runs
        self._runs: dict[str, Run] = {}
        self._expired: deque[str] = deque(maxlen=REMEMBER_EXPIRED)
        self._lock = threading.Lock()

    def _purge(self, now: float) -> None:
        expired = [
            rid
            for rid, run in self._runs.items()
            if now - run.last_used > self.ttl_seconds
        ]
        for rid in expired:
            self._runs.pop(rid).close()
            self._expired.append(rid)

    def purge_expired(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            self._purge(now)

    def add(self, run: Run) -> None:
        with self._lock:
            self._purge(time.monotonic())
            while len(self._runs) >= self.max_runs:
                oldest = min(self._runs.values(), key=lambda r: r.last_used)
                self._runs.pop(oldest.id).close()
                self._expired.append(oldest.id)
            self._runs[run.id] = run

    def get(self, run_id: str) -> Run:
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


def new_run_id() -> str:
    return secrets.token_hex(12)


def new_run_secret() -> bytes:
    return secrets.token_bytes(32)
