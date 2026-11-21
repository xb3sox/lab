"""Pytest bootstrap for the content-factory suite.

``db.py`` imports ``psycopg`` at module import; the suite must never open a connection. This
registers a stub module before collection, so it replaces the copy of this block that used to
live in every ``test_*.py`` file.
"""
from __future__ import annotations

import sys
import types


def _stub_psycopg_if_missing() -> None:
    """Register a psycopg stub only when the real driver is unavailable."""
    try:
        import psycopg  # noqa: F401
        import psycopg.rows  # noqa: F401
    except ModuleNotFoundError:
        psycopg_stub = types.ModuleType("psycopg")
        rows_stub = types.ModuleType("psycopg.rows")
        rows_stub.dict_row = lambda cursor: dict  # exported name only, never used
        psycopg_stub.rows = rows_stub
        psycopg_stub.connect = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("tests: a real connection must never be opened")
        )
        sys.modules.setdefault("psycopg", psycopg_stub)
        sys.modules.setdefault("psycopg.rows", rows_stub)


_stub_psycopg_if_missing()
