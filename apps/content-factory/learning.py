"""Learning notes -- the "what worked" log for CreatorOS Lite (round 3, module B).

A learning note is a short observation about the work itself ("hooks written as
questions held attention", "18:00 local beat 09:00"), optionally attached to the
content version that produced it. Notes are the feedback half of the loop:
``report.py`` reads the newest three for the weekly summary, the dashboard records
them from a form, and everything else only reads them back -- nothing here
publishes, spends or edits content.

Public interface::

    from learning import add, list_notes, delete_note, top_learnings, summary_for_content

    note     = add("Hooks as questions", body="...", tags=["Hook", "hook ", "cta"])
    notes    = list_notes(limit=50, days=7)          # newest first, optional window
    removed  = delete_note(note["id"])               # -> bool
    top      = top_learnings()                       # [{"title", "created_at"}], report.py shape
    attached = summary_for_content(content_version_id)

Rules enforced here:

* every statement is workspace-scoped (``workspace_id = %s::uuid``) and every
  value is a bound parameter -- no f-string SQL, no DDL, no secrets;
* validation failures raise ``ValueError`` with a safe message that never
  contains SQL or driver text, so an HTTP route maps them to a 400/banner
  instead of a 500;
* returned rows are JSON-safe: uuid columns are ``str``, ``tags`` is
  ``list[str]``, ``created_at``/``updated_at`` are ISO 8601 ``str`` (or None),
  so a route can hand them to ``JSONResponse`` or an HTML template unchanged.
  ``top_learnings`` is deliberately narrower -- exactly the two keys
  ``report.py`` renders.

The table is created by ``creator_schema.py`` and must already exist::

    learning_note(id uuid pk, workspace_id uuid NOT NULL, content_version_id uuid NULL,
                  title text, body text, tags text[], source text DEFAULT 'human',
                  created_at timestamptz, updated_at timestamptz)
"""
from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any
from uuid import UUID

from db import WS, execute, query

log = logging.getLogger("learning")

# -- limits and defaults: one place, so route, form and tests cannot disagree ----
MAX_TITLE_CHARS = 200
MAX_BODY_CHARS = 4000
MAX_TAGS = 10
MAX_TAG_CHARS = 32
MAX_SOURCE_CHARS = 40
DEFAULT_SOURCE = "human"

DEFAULT_LIST_LIMIT = 50
MAX_LIST_LIMIT = 200
DEFAULT_TOP_LIMIT = 3
MAX_TOP_LIMIT = 20
MAX_WINDOW_DAYS = 3650
CONTENT_NOTE_LIMIT = 50

# -- SQL: constants only, never built with f-strings ----------------------------
# The workspace predicate leads every WHERE (RLS-ready), every uuid parameter
# carries an explicit cast, and every value -- including LIMIT and the day window
# -- is bound rather than interpolated.

INSERT_NOTE_SQL = """
INSERT INTO learning_note (workspace_id, content_version_id, title, body, tags, source)
VALUES (%s::uuid, %s::uuid, %s, %s, %s::text[], %s)
RETURNING id, workspace_id, content_version_id, title, body, tags, source,
          created_at, updated_at
"""

SELECT_NOTES_SQL = """
SELECT id, workspace_id, content_version_id, title, body, tags, source,
       created_at, updated_at
FROM learning_note
WHERE workspace_id = %s::uuid
ORDER BY created_at DESC NULLS LAST, id DESC
LIMIT %s::integer
"""

SELECT_NOTES_WINDOW_SQL = """
SELECT id, workspace_id, content_version_id, title, body, tags, source,
       created_at, updated_at
FROM learning_note
WHERE workspace_id = %s::uuid
  AND created_at >= now() - make_interval(days => %s::integer)
ORDER BY created_at DESC NULLS LAST, id DESC
LIMIT %s::integer
"""

DELETE_NOTE_SQL = """
DELETE FROM learning_note
WHERE workspace_id = %s::uuid AND id = %s::uuid
"""

# Same columns and the same order clause as report.py's _TOP_LEARNINGS_SQL, so
# the weekly report and the module cannot disagree about "the newest three".
# Only the LIMIT is a bound parameter here.
SELECT_TOP_LEARNINGS_SQL = """
SELECT title, created_at
FROM learning_note
WHERE workspace_id = %s::uuid
ORDER BY created_at DESC NULLS LAST, id
LIMIT %s::integer
"""

SELECT_NOTES_FOR_CONTENT_SQL = """
SELECT id, workspace_id, content_version_id, title, body, tags, source,
       created_at, updated_at
FROM learning_note
WHERE workspace_id = %s::uuid AND content_version_id = %s::uuid
ORDER BY created_at DESC NULLS LAST, id DESC
LIMIT %s::integer
"""


# -- value normalisation -------------------------------------------------------
def _text_raw(value: Any, field: str) -> str | None:
    """Text field -> str (bytes decoded), None stays None; anything else rejected."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    raise ValueError(f"{field} must be text")


def _required_text(value: Any, field: str, maximum: int) -> str:
    """Non-empty text, stripped, at most ``maximum`` characters."""
    text = _text_raw(value, field)
    if text is None:
        raise ValueError(f"{field} is required")
    text = text.strip()
    if not text:
        raise ValueError(f"{field} is required")
    if len(text) > maximum:
        raise ValueError(f"{field} must be at most {maximum} characters")
    return text


def _optional_text(value: Any, field: str, maximum: int) -> str:
    """Optional text, stripped; None/blank becomes ""; over-long is rejected, not cut."""
    text = _text_raw(value, field)
    if text is None:
        return ""
    text = text.strip()
    if len(text) > maximum:
        raise ValueError(f"{field} must be at most {maximum} characters")
    return text


def _tags(value: Any) -> list[str]:
    """Tags as a lowercase-normalised, deduplicated list in first-seen order."""
    if value is None:
        return []
    if isinstance(value, (str, bytes, bytearray)):
        # A bare string is a list of characters -- refuse it instead of guessing.
        raise ValueError("tags must be a list of strings, not one string")
    if not isinstance(value, (list, tuple)):
        raise ValueError("tags must be a list of strings")
    tags: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError("each tag must be text")
        tag = item.strip().lower()
        if not tag:
            continue  # a blank tag is noise, not an error
        if len(tag) > MAX_TAG_CHARS:
            raise ValueError(f"each tag must be at most {MAX_TAG_CHARS} characters")
        if tag not in tags:
            tags.append(tag)
    if len(tags) > MAX_TAGS:
        raise ValueError(f"tags must contain at most {MAX_TAGS} entries")
    return tags


def _uuid_text(value: Any, field: str, *, required: bool = False) -> str | None:
    """Validate an optional/required uuid argument before it reaches Postgres."""
    if value is None:
        if required:
            raise ValueError(f"{field} is required")
        return None
    text = value if isinstance(value, str) else str(value)
    text = text.strip()
    if not text:
        if required:
            raise ValueError(f"{field} is required")
        return None
    try:
        UUID(text)
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"{field} must be a valid UUID") from None
    return text


def _limit(value: Any, field: str, maximum: int) -> int:
    """Positive integer row limit in 1..maximum; booleans and text are rejected."""
    if value is None:
        raise ValueError(f"{field} is required")
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a positive integer")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be a positive integer") from None
    if number < 1 or number > maximum:
        raise ValueError(f"{field} must be between 1 and {maximum}")
    return number


def _window(value: Any) -> int | None:
    """Optional look-back window in days; None and "" mean "no window"."""
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, bool):
        raise ValueError("days must be a positive integer")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError("days must be a positive integer") from None
    if number < 1 or number > MAX_WINDOW_DAYS:
        raise ValueError(f"days must be between 1 and {MAX_WINDOW_DAYS}")
    return number


def _plain(value: Any) -> str | None:
    """Row value -> stripped text or None (uuids become their canonical string)."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    text = str(value).strip()
    return text or None


def _iso(value: Any) -> str | None:
    """JSON-safe timestamp: datetime/date -> ISO 8601, everything else -> str."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _stored_tags(value: Any) -> list[str]:
    """text[] normally arrives as a list; tolerate a comma-encoded string."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if item is not None]
    text = _plain(value)
    if not text:
        return []
    return [part.strip() for part in text.split(",") if part.strip()]


def _row(row: Any) -> dict:
    """One learning_note row as the documented JSON-safe dict."""
    source = dict(row or {})
    return {
        "id": _plain(source.get("id")) or "",
        "workspace_id": _plain(source.get("workspace_id")) or "",
        "content_version_id": _plain(source.get("content_version_id")),
        "title": _plain(source.get("title")) or "",
        "body": _plain(source.get("body")) or "",
        "tags": _stored_tags(source.get("tags")),
        "source": _plain(source.get("source")) or DEFAULT_SOURCE,
        "created_at": _iso(source.get("created_at")),
        "updated_at": _iso(source.get("updated_at")),
    }


# -- public interface ----------------------------------------------------------
def add(
    title: str,
    body: str = "",
    tags: list[str] | None = None,
    content_version_id: str | None = None,
    source: str = DEFAULT_SOURCE,
) -> dict:
    """Record one learning note in this workspace and return the stored row.

    Raises ``ValueError`` (safe message, no SQL text) when the input is invalid:
    title empty or over 200 characters, body over 4000, more than 10 tags, a tag
    over 32 characters, a tag that is not text, or a malformed
    ``content_version_id``.
    """
    title_text = _required_text(title, "title", MAX_TITLE_CHARS)
    body_text = _optional_text(body, "body", MAX_BODY_CHARS)
    tag_list = _tags(tags)
    content_id = _uuid_text(content_version_id, "content_version_id")
    source_text = _optional_text(source, "source", MAX_SOURCE_CHARS) or DEFAULT_SOURCE

    rows = query(
        WS,
        INSERT_NOTE_SQL,
        (WS, content_id, title_text, body_text, list(tag_list), source_text),
    )
    if not rows:
        # INSERT ... RETURNING came back empty: the row did not land. A safe
        # message, because the route must not surface driver output.
        log.warning("learning_note insert returned no row")
        raise ValueError("could not record the learning note")

    note = _row(rows[0])
    log.info(
        "learning_note added id=%s tags=%d body_chars=%d",
        note["id"],
        len(note["tags"]),
        len(note["body"]),
    )
    return note


def list_notes(limit: int = DEFAULT_LIST_LIMIT, days: int | None = None) -> list[dict]:
    """Newest-first notes for this workspace, optionally limited to the last ``days``."""
    count = _limit(limit, "limit", MAX_LIST_LIMIT)
    window = _window(days)
    if window is None:
        rows = query(WS, SELECT_NOTES_SQL, (WS, count))
    else:
        rows = query(WS, SELECT_NOTES_WINDOW_SQL, (WS, window, count))
    return [_row(row) for row in rows]


def delete_note(note_id: str) -> bool:
    """Delete one note in this workspace; True when a row was actually removed."""
    note = _uuid_text(note_id, "note_id", required=True)
    removed = execute(WS, DELETE_NOTE_SQL, (WS, note))
    if removed > 0:
        log.info("learning_note deleted id=%s", note)
    return removed > 0


def top_learnings(limit: int = DEFAULT_TOP_LIMIT) -> list[dict]:
    """Newest notes in the shape ``report.py`` renders: ``{"title", "created_at"}``.

    ``created_at`` is an ISO 8601 string (or None), exactly like
    ``report._top_learnings``, so a caller can swap one for the other.
    """
    count = _limit(limit, "limit", MAX_TOP_LIMIT)
    learnings: list[dict] = []
    for row in query(WS, SELECT_TOP_LEARNINGS_SQL, (WS, count)):
        learnings.append(
            {
                "title": _plain(row.get("title")) or "",
                "created_at": _iso(row.get("created_at")),
            }
        )
    return learnings


def summary_for_content(content_version_id: str) -> list[dict]:
    """Notes attached to one content version in this workspace, newest first."""
    content_id = _uuid_text(content_version_id, "content_version_id", required=True)
    rows = query(
        WS,
        SELECT_NOTES_FOR_CONTENT_SQL,
        (WS, content_id, CONTENT_NOTE_LIMIT),
    )
    return [_row(row) for row in rows]
