"""Shared, dependency-free helpers for the media lanes (motion, lipsync, upscale, music,
sfx, stock, caption, subtitles).

These started as byte-identical private copies in each module. They live here once so a fix
lands everywhere; each lane imports the function under its old private name, so the public
surface and every test stay unchanged.

Nothing here reads a credential, opens a connection or logs a value: the helpers are pure
environment/path/response plumbing.
"""
from __future__ import annotations

import os
import pathlib
from collections.abc import Mapping
from typing import Any


def env(name: str) -> str:
    """Value of an env var, stripped; blank/missing is the empty string (never logged)."""
    return str(os.environ.get(name) or "").strip()


def media_dir() -> pathlib.Path:
    """MEDIA root: ``MEDIA_DIR`` (what main.py/compose set), then ``MEDIA``, then /media."""
    raw = os.environ.get("MEDIA_DIR") or os.environ.get("MEDIA") or "/media"
    return pathlib.Path(str(raw).strip() or "/media")


def status(response: Any) -> int | None:
    """HTTP status from the shapes ``urlopen`` and test doubles expose (None when unreadable)."""
    value = getattr(response, "status", None)
    if value is None:
        getcode = getattr(response, "getcode", None)
        if callable(getcode):
            try:
                value = getcode()
            except Exception:  # noqa: BLE001 - an unreadable status is "unknown"
                value = None
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def unlink(path: pathlib.Path) -> None:
    """Best-effort delete: a cleanup path must never raise over the original failure."""
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def row_value(row: Any, key: str, default: Any = None) -> Any:
    """Read a column from the dict rows db.query returns (tolerating tuple rows)."""
    if isinstance(row, Mapping):
        value = row.get(key)
    else:
        try:
            value = row[0]
        except (TypeError, IndexError):
            value = default
    return default if value is None else value


def header(response: Any, name: str) -> str | None:
    """Read one response header from the shapes ``urlopen`` and test doubles expose."""
    container = getattr(response, "headers", None)
    if container is not None:
        getter = getattr(container, "get", None)
        if callable(getter):
            try:
                value = getter(name)
            except Exception:  # noqa: BLE001 - a broken header object is "missing"
                value = None
            if value:
                return str(value)
    getter = getattr(response, "getheader", None)
    if callable(getter):
        try:
            value = getter(name)
        except Exception:  # noqa: BLE001
            value = None
        if value:
            return str(value)
    return None


__all__ = ["env", "media_dir", "status", "unlink", "row_value", "header"]
