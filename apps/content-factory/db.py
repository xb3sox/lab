"""Tenant-scoped database helpers for CreatorOS Lite.

Every helper opens ONE short-lived psycopg 3 connection, pins the tenant for that transaction
(``app.workspace_id`` GUC -- RLS-ready, but no RLS is enabled yet), runs the caller's SQL
verbatim, then commits (or rolls back on error) and closes the connection.

There is no RLS yet, so the tenant predicate is the caller's job: each query against a tenant
table must carry ``workspace_id = %s`` and pass ``ws`` in its params::

    rows = query(WS, "select id, status from content_version where workspace_id = %s", (WS,))

Multi-statement write::

    with tx(WS) as cur:
        cur.execute("insert into jobs (workspace_id, kind) values (%s, %s)", (WS, "render"))

Legacy tables created by main.py (brand, draft, asset) and by rag.sql (rag_chunks, rag_sources)
have NO workspace_id column -- never filter those by it.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any, Iterator, Sequence

import psycopg
from psycopg.rows import dict_row

DEFAULT_WORKSPACE_ID = "00000000-0000-4000-8000-000000000001"

# Single workspace for now; a deployment may override the id with WORKSPACE_ID.
WS: str = (os.environ.get("WORKSPACE_ID") or DEFAULT_WORKSPACE_ID).strip() or DEFAULT_WORKSPACE_ID

# Never let a request hang behind a wedged database: fail fast, callers map it to 500/503.
CONNECT_TIMEOUT = 5


def dsn() -> str:
    """libpq connection string from DATABASE_URL. Never logged, printed or echoed."""
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    return url


def _connect() -> psycopg.Connection:
    return psycopg.connect(dsn(), connect_timeout=CONNECT_TIMEOUT, row_factory=dict_row)


def _bind_workspace(cur: psycopg.Cursor, ws: str) -> None:
    """Pin the tenant on the current transaction.

    ``set_config(..., is_local => true)`` is the SET LOCAL form that accepts a bound parameter.
    Nothing enforces it yet (no RLS); it is the hook real row-level security will read, and an
    empty workspace is refused so a caller cannot silently query unscoped.
    """
    scope = str(ws or "").strip()
    if not scope:
        raise ValueError("workspace id is required")
    cur.execute("select set_config('app.workspace_id', %s, true)", (scope,))


@contextmanager
def tx(ws: str) -> Iterator[psycopg.Cursor]:
    """One transaction with the tenant pinned; yields a dict-row cursor.

    Commits when the block exits cleanly, rolls back if it raises, always closes the
    connection. ``ws`` is NOT injected into your SQL -- include ``workspace_id = %s`` yourself.
    """
    with _connect() as conn:
        with conn.cursor() as cur:
            _bind_workspace(cur, ws)
            yield cur


def query(ws: str, sql: str, params: Sequence[Any] = ()) -> list[dict]:
    """Run a read and return all rows as plain dicts.

    ``sql`` is executed verbatim with exactly ``params``; add the workspace predicate yourself.
    """
    with tx(ws) as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
    return [dict(row) for row in rows]


def execute(ws: str, sql: str, params: Sequence[Any] = ()) -> int:
    """Run one write and return rowcount (-1 when the server reports no count).

    ``sql`` is executed verbatim with exactly ``params``; add the workspace predicate yourself.
    """
    with tx(ws) as cur:
        cur.execute(sql, params)
        affected = cur.rowcount
    return int(affected) if affected is not None else 0
