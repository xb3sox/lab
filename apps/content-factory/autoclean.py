"""Autopilot cleanup sweep: archive stale autopilot drafts and list recent failed publications.

Two read/write-light jobs, both driven by injected callables like autopilot.run:

* :func:`sweep` archives autopilot-created content_version rows that were never acted on.
  Only rows with ``meta->>'autopilot' = 'true'`` in status ``ideation`` or ``review`` and older
  than ``max_age_days`` move to ``archived`` (``meta.archived_reason = 'expired'``). Human-made
  rows are never touched. Nothing is deleted.
* :func:`failed_publications` returns recent ``publication`` rows in state ``failed`` so the
  caller can alert.

``query(sql, params) -> list[dict]`` and ``execute(sql, params) -> int`` (rowcount) are the
same contract autopilot.run uses; the caller binds the tenant (db.query/db.execute with WS).
All SQL is a constant with ``%s`` placeholders; values are always passed as parameters.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable


ARCHIVE_STATUSES = ["ideation", "review"]
ARCHIVE_REASON = "expired"

EXPIRE_SQL = """
UPDATE content_version
   SET status = 'archived',
       meta = coalesce(meta, '{}'::jsonb) || jsonb_build_object('archived_reason', %s::text),
       updated_at = now()
 WHERE meta->>'autopilot' = %s
   AND status = ANY(%s)
   AND created_at < %s
   -- never archive what was decided (approved or rejected) or already scheduled
   AND NOT EXISTS (SELECT 1 FROM publication p
                    WHERE p.workspace_id = content_version.workspace_id AND p.content_version_id = content_version.id)
   AND NOT EXISTS (SELECT 1 FROM approval ap
                    WHERE ap.workspace_id = content_version.workspace_id AND ap.content_version_id = content_version.id
                      AND ap.approved_at IS NOT NULL)"""

FAILED_PUBLICATIONS_SQL = """
SELECT id, content_version_id, channel, attempts, last_error, updated_at
  FROM publication
 WHERE state = %s
   AND updated_at >= %s
 ORDER BY updated_at DESC"""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def sweep(*, query: Callable[..., list[dict]], execute: Callable[..., Any],
          now: datetime | None = None, max_age_days: int = 7) -> dict[str, int]:
    """Archive stale autopilot drafts. Returns ``{"archived": n}``.

    ``query`` is accepted for the shared contract but the sweep only needs ``execute``
    (UPDATE ... rowcount). Rows older than ``max_age_days`` by ``created_at`` are eligible.
    """
    if max_age_days < 1:
        raise ValueError("max_age_days must be >= 1")
    now = now or _utcnow()
    cutoff = now - timedelta(days=max_age_days)
    affected = execute(EXPIRE_SQL, (ARCHIVE_REASON, "true", ARCHIVE_STATUSES, cutoff))
    return {"archived": int(affected or 0)}


def failed_publications(query: Callable[..., list[dict]], since_hours: int = 24,
                        now: datetime | None = None) -> list[dict]:
    """Publication rows in state ``failed`` updated within the last ``since_hours``."""
    if since_hours < 1:
        raise ValueError("since_hours must be >= 1")
    now = now or _utcnow()
    since = now - timedelta(hours=since_hours)
    return query(FAILED_PUBLICATIONS_SQL, ("failed", since))
