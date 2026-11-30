"""Publication scheduling + due dispatcher for CreatorOS Lite (week 3, module B).

This module owns the two ends of a scheduled post's life:

* :func:`create_publication` -- a human-approved content version becomes exactly
  one ``publication`` row in state ``'scheduled'``;
* :func:`dispatch_due` -- the maintenance sweep that turns due, still-approved
  publications into ``publish`` jobs for ``jobs.py``;
* :func:`cancel_publication` -- an operator aborts a publication that has not
  been picked up yet.

Invariants this module keeps:

* **one logical publication per content_version.** ``create_publication`` takes a
  ``FOR UPDATE`` lock on the ``content_version`` row before it looks for an
  existing publication, so two concurrent scheduling requests serialise on that
  row and the second one sees the first one's row (and refuses). A publication
  blocks a second one while it may still cause a post: any non-terminal state
  (``scheduled``/``dispatching``/``processing``/``unknown``) or a ``failed`` row
  that still has a queued/running ``publish`` job (i.e. a retry is pending).
  ``confirmed`` and a dead ``failed`` row do not block.
* **approval is re-validated at dispatch time.** The approval that was valid when
  the publication was created can be invalidated by a later content edit, a
  rejection or an expiry. ``dispatch_due`` calls ``approval.is_valid`` again and
  fails the publication honestly (``state='failed'``,
  ``last_error='approval invalidated or expired'``) instead of publishing stale
  work. ``is_valid`` is treated as fail-closed: a missing approval or an
  exception from it also fails the publication.
* **never double-enqueue a publish job.** The candidate SELECT excludes
  publications that already have a queued/running ``publish`` job, and every row
  is then re-checked under ``SELECT ... FOR UPDATE SKIP LOCKED`` *before* the job
  is enqueued inside the same transaction. Two dispatchers racing on one row can
  therefore never both enqueue: one locks the row, the other skips it; a skipped
  row is always already handled by the worker that holds the lock, and a crashed
  holder releases the lock when its transaction dies.

Rules: no DDL, no network, no new dependencies, every statement parameterized and
workspace-scoped, and no content body / credential is ever logged.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, time as dt_time, timezone
from typing import Any
from uuid import UUID

import approval
import jobs
from db import WS, execute, query, tx

# --------------------------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------------------------

#: Publication states that are final for "one logical publication per content_version".
#: ``confirmed`` is a delivered post; ``failed`` is only final while no retry is pending.
TERMINAL_STATES: frozenset[str] = frozenset({"confirmed", "failed"})
#: Job statuses that mean "a publish attempt for this publication is still owed".
ACTIVE_JOB_STATUSES: tuple[str, ...] = ("queued", "running")
#: ``publication.last_error`` stored when the approval no longer validates at dispatch time.
INVALID_APPROVAL_ERROR = "approval invalidated or expired"
#: ``publication.last_error`` stored when the publication carries no approval to check.
NO_APPROVAL_ERROR = "no approval recorded; refusing to dispatch"
#: `publication.last_error` is bounded (same budget as publisher.py / jobs.py).
ERROR_CHARS = 500
#: Upper bound on rows one dispatch sweep may enqueue (keeps the maintenance tick short).
MAX_DISPATCH_LIMIT = 200
#: The job kind publisher.py registers its handler for.
PUBLISH_JOB_KIND = "publish"

# Self-contained logger: uvicorn configures the uvicorn.* loggers, not the app's, so a plain
# module logger would stay silent below WARNING in the container (same reasoning as jobs.py).
log = logging.getLogger("dispatch")
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s dispatch: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False


# --------------------------------------------------------------------------------------------
# SQL (constants only, no f-string building, every statement workspace-scoped)
# --------------------------------------------------------------------------------------------

# Serialisation point of create_publication: two scheduling requests for one content_version
# queue up here, so the "is a publication already live?" read below sees the winner's row.
LOCK_CONTENT_SQL = """
SELECT id, status, channel
FROM content_version
WHERE workspace_id = %s::uuid
  AND id = %s::uuid
FOR UPDATE
"""

# The latest approval wins, exactly as approval.is_valid expects to be asked about it.
SELECT_LATEST_APPROVAL_SQL = """
SELECT a.id, a.status, a.snapshot_sha256, a.expires_at
FROM approval AS a
WHERE a.workspace_id = %s::uuid
  AND a.content_version_id = %s::uuid
ORDER BY a.created_at DESC, a.id DESC
LIMIT 1
"""

# Blocks a second publication while the existing one may still cause a post: a non-terminal
# state, or a failed row whose publish job is still queued/running (a retry is pending).
SELECT_ACTIVE_PUBLICATION_SQL = """
SELECT p.id, p.state, p.last_error
FROM publication AS p
WHERE p.workspace_id = %s::uuid
  AND p.content_version_id = %s::uuid
  AND (
        p.state NOT IN ('confirmed', 'failed')
        OR EXISTS (
              SELECT 1
              FROM jobs AS j
              WHERE j.workspace_id = p.workspace_id
                AND j.kind = 'publish'
                AND j.status IN ('queued', 'running')
                AND j.payload->>'publication_id' = p.id::text
        )
  )
ORDER BY p.created_at DESC
LIMIT 1
"""

INSERT_PUBLICATION_SQL = """
INSERT INTO publication
    (workspace_id, content_version_id, approval_id, channel, state, due_at, snapshot_sha256)
VALUES
    (%s::uuid, %s::uuid, %s::uuid, %s, 'scheduled', COALESCE(%s::timestamptz, now()), %s)
RETURNING id, state
"""

# Due candidates. The NOT EXISTS is the first line of the double-enqueue guard: a publication
# that already has a queued/running publish job is never handed a second one.
# A post approved now but scheduled days out must not expire before its slot.
EXTEND_APPROVAL_SQL = """
UPDATE approval
   SET expires_at = greatest(expires_at, coalesce(%s::timestamptz, now()) + interval '1 day'),
       updated_at = now()
 WHERE workspace_id = %s::uuid AND id = %s::uuid AND status = 'approved' AND expires_at IS NOT NULL
"""

# An owner retry is enqueued in the same transaction that marks it used. If no
# job is active and it never claimed the publication, show a terminal failure.
SELECT_DUE_SQL = """
WITH workspace_scope AS (SELECT %s::uuid AS id),
expired_owner_retries AS (
    UPDATE publication AS p
    SET state = 'failed', owner_retry_safe = false,
        last_error = 'The requested retry ended before the post could be sent.', updated_at = now()
    WHERE p.workspace_id = (SELECT id FROM workspace_scope)
      AND p.state = 'scheduled' AND p.owner_retry_used
      AND NOT EXISTS (
          SELECT 1 FROM jobs AS j
          WHERE j.workspace_id = p.workspace_id AND j.kind = 'publish'
            AND j.status IN ('queued', 'running')
            AND j.payload->>'publication_id' = p.id::text
      )
)
SELECT p.id, p.approval_id, p.content_version_id
FROM publication AS p
WHERE p.workspace_id = (SELECT id FROM workspace_scope)
  AND p.state = 'scheduled'
  AND EXISTS (SELECT 1 FROM workspace AS w WHERE w.id = p.workspace_id AND NOT w.automation_paused)
  AND NOT p.owner_retry_used
  AND p.due_at IS NOT NULL
  AND p.due_at <= now()
  AND NOT EXISTS (
        SELECT 1
        FROM jobs AS j
        WHERE j.workspace_id = p.workspace_id
          AND j.kind = 'publish'
          AND j.status IN ('queued', 'running')
          AND j.payload->>'publication_id' = p.id::text
  )
ORDER BY p.due_at, p.created_at
LIMIT %s::integer
"""

# Second line of the guard: lock the row itself (SKIP LOCKED, so a racing dispatcher moves on)
# and re-check it is still due and job-free before enqueueing.
LOCK_DUE_SQL = """
SELECT p.id, p.approval_id
FROM publication AS p
WHERE p.workspace_id = %s::uuid
  AND p.id = %s::uuid
  AND p.state = 'scheduled'
  AND EXISTS (SELECT 1 FROM workspace AS w WHERE w.id = p.workspace_id AND NOT w.automation_paused)
  AND NOT p.owner_retry_used
  AND p.due_at IS NOT NULL
  AND p.due_at <= now()
FOR UPDATE SKIP LOCKED
"""

SELECT_ACTIVE_JOB_SQL = """
SELECT 1
FROM jobs
WHERE workspace_id = %s::uuid
  AND kind = 'publish'
  AND status IN ('queued', 'running')
  AND payload->>'publication_id' = %s
LIMIT 1
"""

# Only a publication that is still 'scheduled' may be failed by the dispatcher: if the publish
# handler already claimed it (scheduled -> dispatching) this changes nothing.
FAIL_PUBLICATION_SQL = """
UPDATE publication
SET state = 'failed',
    last_error = %s,
    updated_at = now()
WHERE workspace_id = %s::uuid
  AND id = %s::uuid
  AND state = 'scheduled'
"""

CANCEL_PUBLICATION_SQL = """
UPDATE publication
SET state = 'failed',
    last_error = %s,
    updated_at = now()
WHERE workspace_id = %s::uuid
  AND id = %s::uuid
  AND state = 'scheduled'
RETURNING id, content_version_id, approval_id, channel, state, due_at, provider_id,
          snapshot_sha256, attempts, last_error, confirmed_at, created_at, updated_at
"""

SELECT_PUBLICATION_SQL = """
SELECT id, content_version_id, approval_id, channel, state, due_at, provider_id, last_error
FROM publication
WHERE workspace_id = %s::uuid
  AND id = %s::uuid
"""


# --------------------------------------------------------------------------------------------
# Value normalisation
# --------------------------------------------------------------------------------------------


def _uuid_text(value: Any, field: str) -> str:
    """Validate an id argument before it reaches Postgres; raise ValueError."""
    text = "" if value is None else str(value).strip()
    if not text:
        raise ValueError(f"{field} is required")
    try:
        UUID(text)
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"{field} must be a valid UUID") from None
    return text


def _as_utc(value: datetime) -> datetime:
    """Naive timestamps are assumed UTC; aware ones are normalised to UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _normalise_due_at(value: Any) -> datetime | None:
    """``due_at`` (datetime, date, ISO-8601 string or None) -> aware UTC datetime or None.

    ``None``/blank means "due now" and is stored as ``now()`` by the database clock. A date
    becomes midnight UTC; a naive datetime is assumed UTC. Anything else is a ValueError, so a
    malformed operator input never reaches Postgres as an implicit cast guess.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("due_at must be an ISO-8601 timestamp")
    if isinstance(value, datetime):
        return _as_utc(value)
    if isinstance(value, date):
        return datetime.combine(value, dt_time.min, tzinfo=timezone.utc)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        text = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            raise ValueError("due_at must be an ISO-8601 timestamp") from None
        return _as_utc(parsed)
    raise ValueError("due_at must be an ISO-8601 timestamp")


def _reason_text(reason: Any) -> str:
    """Single-line, bounded ``last_error`` text for a cancellation reason."""
    if reason is None:
        return ""
    if isinstance(reason, (bytes, bytearray)):
        text = bytes(reason).decode("utf-8", "replace")
    else:
        text = str(reason)
    return " ".join(text.split())[:ERROR_CHARS]


def _dispatch_limit(value: Any) -> int:
    """Validate ``dispatch_due(limit=...)``: integer >= 0, clamped to MAX_DISPATCH_LIMIT."""
    if isinstance(value, bool):
        raise ValueError("limit must be an integer >= 0")
    try:
        limit = int(value)
    except (TypeError, ValueError):
        raise ValueError("limit must be an integer >= 0") from None
    if limit < 0:
        raise ValueError("limit must be an integer >= 0")
    return min(limit, MAX_DISPATCH_LIMIT)


# --------------------------------------------------------------------------------------------
# Public interface
# --------------------------------------------------------------------------------------------


def create_publication(content_version_id: str, due_at=None) -> dict:
    """Schedule one content version for publication; return ``{publication_id, state}``.

    Preconditions, all checked under one transaction that holds the content_version row lock:

    1. the content version exists in this workspace and is in status ``'review'``;
    2. it has a latest approval and ``approval.is_valid(latest)`` is true -- the approval gate
       fails closed (missing row, rejected, expired or edited-since-approval all refuse);
    3. no publication for that content_version is still live (see
       ``SELECT_ACTIVE_PUBLICATION_SQL``), so there is one logical publication per content.

    A refusal is a ``ValueError`` with a short, safe message (no content body, no SQL detail).
    ``due_at`` may be a datetime/date/ISO-8601 string; ``None`` means "now" (DB clock).
    """
    content_id = _uuid_text(content_version_id, "content_version_id")
    due = _normalise_due_at(due_at)

    with tx(WS) as cur:
        cur.execute(LOCK_CONTENT_SQL, (WS, content_id))
        content_row = cur.fetchone()
        if content_row is None:
            raise ValueError(f"content_version {content_id} was not found in this workspace")
        content = dict(content_row)
        status = str(content.get("status") or "")
        if status != "review":
            raise ValueError(
                f"content_version {content_id} is not awaiting review "
                f"(status={status or 'unknown'})"
            )

        cur.execute(SELECT_LATEST_APPROVAL_SQL, (WS, content_id))
        approval_row = cur.fetchone()
        if approval_row is None:
            raise ValueError(
                f"content_version {content_id} has no approval; request and approve one first"
            )
        approval_record = dict(approval_row)
        approval_id = str(approval_record.get("id") or "").strip()

        try:
            approved = bool(approval.is_valid(approval_id))
        except Exception as error:  # noqa: BLE001 - the approval gate fails closed
            log.warning(
                "create_publication: approval check failed closed for content_version %s (%s)",
                content_id, type(error).__name__,
            )
            approved = False
        if not approved:
            raise ValueError(
                f"content_version {content_id} is not approved: the latest approval is "
                "missing, rejected, expired, or the content changed after approval"
            )

        cur.execute(SELECT_ACTIVE_PUBLICATION_SQL, (WS, content_id))
        active_row = cur.fetchone()
        if active_row is not None:
            active = dict(active_row)
            raise ValueError(
                f"content_version {content_id} already has a "
                f"{str(active.get('state') or 'live')} publication"
            )

        cur.execute(
            INSERT_PUBLICATION_SQL,
            (
                WS,
                content_id,
                approval_id,
                str(content.get("channel") or ""),
                due,
                str(approval_record.get("snapshot_sha256") or ""),
            ),
        )
        inserted = cur.fetchone()
        if inserted is None:
            raise RuntimeError("create_publication: insert returned no publication row")
        publication = dict(inserted)

    publication_id = str(publication.get("id") or "").strip()
    state = str(publication.get("state") or "scheduled")
    if not publication_id:
        raise RuntimeError("create_publication: insert returned no publication id")
    try:
        execute(WS, EXTEND_APPROVAL_SQL, (due, WS, approval_id))
    except Exception as error:  # noqa: BLE001 - the publication exists; dispatch re-checks the approval
        log.warning("create_publication: could not extend approval %s (%s)", approval_id, type(error).__name__)
    log.info(
        "publication %s created content_version=%s state=%s", publication_id, content_id, state
    )
    return {"publication_id": publication_id, "state": state}


def _revalidate_approval(publication_id: str, approval_id: Any) -> tuple[bool, str]:
    """Re-check the approval bound to a publication at dispatch time.

    Returns ``(True, "")`` when dispatch may proceed, otherwise ``(False, reason)`` where
    ``reason`` is the safe ``publication.last_error`` text. Fail closed: a missing approval or
    any exception from ``approval.is_valid`` is treated as invalid.
    """
    target = "" if approval_id is None else str(approval_id).strip()
    if not target:
        log.warning(
            "dispatch: publication %s carries no approval; failing it (%s)",
            publication_id, NO_APPROVAL_ERROR,
        )
        return False, NO_APPROVAL_ERROR
    try:
        valid = bool(approval.is_valid(target))
    except Exception as error:  # noqa: BLE001 - the gate answers, it never explodes
        log.warning(
            "dispatch: publication %s approval re-check failed closed (%s)",
            publication_id, type(error).__name__,
        )
        return False, INVALID_APPROVAL_ERROR
    if not valid:
        log.warning(
            "dispatch: publication %s approval is no longer valid; failing it", publication_id
        )
        return False, INVALID_APPROVAL_ERROR
    return True, ""


def _fail_publication(publication_id: str, reason: str) -> None:
    """Fail a dispatch candidate honestly (only while it is still 'scheduled')."""
    changed = execute(WS, FAIL_PUBLICATION_SQL, (reason[:ERROR_CHARS], WS, publication_id))
    if changed:
        log.warning("dispatch: publication %s failed: %s", publication_id, reason[:ERROR_CHARS])


def _claim_and_enqueue(publication_id: str) -> bool:
    """Enqueue one ``publish`` job for a due publication, exactly once.

    The publication row is locked ``FOR UPDATE SKIP LOCKED`` and re-checked (still scheduled,
    still due) plus the queued/running-job existence guard, and ``jobs.enqueue`` runs while the
    lock is still held. A second dispatcher either skips the locked row or, after the commit,
    sees the job this call inserted and skips. Returns True when a job was enqueued.
    """
    with tx(WS) as cur:
        cur.execute(LOCK_DUE_SQL, (WS, publication_id))
        if cur.fetchone() is None:
            log.info(
                "dispatch: publication %s is no longer due/scheduled or another worker "
                "holds it; skipping", publication_id,
            )
            return False
        cur.execute(SELECT_ACTIVE_JOB_SQL, (WS, publication_id))
        if cur.fetchone() is not None:
            log.info(
                "dispatch: publication %s already has a queued or running publish job; "
                "not enqueueing again", publication_id,
            )
            return False
        jobs.enqueue(PUBLISH_JOB_KIND, {"publication_id": publication_id})
    return True


OWNER_RETRY_ELIGIBLE_SQL = """p.state = 'failed' AND p.owner_retry_safe AND NOT p.owner_retry_used
    AND p.provider_id IS NULL AND NOT p.issue_dismissed
    AND NOT EXISTS (
        SELECT 1 FROM publication sibling
        WHERE sibling.workspace_id = p.workspace_id AND sibling.content_version_id = p.content_version_id
          AND (
              (sibling.id <> p.id AND (sibling.state <> 'failed' OR sibling.provider_id IS NOT NULL
                                      OR (sibling.created_at, sibling.id) > (p.created_at, p.id)))
              OR EXISTS (SELECT 1 FROM jobs j WHERE j.workspace_id = sibling.workspace_id
                  AND j.kind = 'publish' AND j.status IN ('queued', 'running')
                  AND j.payload->>'publication_id' = sibling.id::text)
          )
    )"""


def retry_once(publication_id: str) -> None:
    target = _uuid_text(publication_id, "publication_id")
    with tx(WS) as cur:
        cur.execute("""SELECT content_version_id FROM publication
            WHERE workspace_id = %s::uuid AND id = %s::uuid""", (WS, target))
        publication = cur.fetchone()
        if not publication:
            raise ValueError("This post cannot be retried.")
        cur.execute(LOCK_CONTENT_SQL, (WS, publication["content_version_id"]))
        if not cur.fetchone():
            raise ValueError("This post cannot be retried.")
        cur.execute(f"""SELECT p.approval_id, p.snapshot_sha256 FROM publication p
            WHERE p.workspace_id = %s::uuid AND p.id = %s::uuid AND {OWNER_RETRY_ELIGIBLE_SQL}
            FOR UPDATE OF p""", (WS, target))
        row = cur.fetchone()
        if not row:
            raise ValueError("This post cannot be retried.")
        valid = approval.is_valid(str(row["approval_id"] or ""), expected_snapshot=str(row["snapshot_sha256"] or ""))
        if valid:
            cur.execute("""UPDATE publication SET state = 'scheduled', owner_retry_used = true, updated_at = now()
                WHERE workspace_id = %s::uuid AND id = %s::uuid""", (WS, target))
            cur.execute(jobs.ENQUEUE_SQL, (WS, PUBLISH_JOB_KIND,
                                           json.dumps({"publication_id": target, "owner_retry": True}), None))
        else:
            cur.execute("""UPDATE publication SET owner_retry_safe = false
                WHERE workspace_id = %s::uuid AND id = %s::uuid""", (WS, target))
    if not valid:
        raise ValueError("The approval is no longer valid. Review the post again.")


def dismiss_issue(publication_id: str) -> None:
    target = _uuid_text(publication_id, "publication_id")
    changed = execute(WS, """UPDATE publication SET issue_dismissed = true
        WHERE workspace_id = %s::uuid AND id = %s::uuid AND state IN ('failed', 'unknown')""", (WS, target))
    if not changed:
        raise ValueError("This post no longer has an issue to dismiss.")


def dispatch_due(limit: int = 20) -> int:
    """Enqueue ``publish`` jobs for due, still-approved publications; return how many.

    Called from the 5-minute maintenance chain and at startup (see ``main.py``). Idempotent
    under concurrent workers: the candidate query excludes publications with a live publish
    job, and each row is re-checked under a row lock before the job is inserted.

    A publication whose approval no longer validates is not published: it is marked
    ``failed`` with a safe ``last_error`` and counted as not enqueued. Enqueue errors are
    logged and skipped so one bad row cannot abort the whole sweep; the publication stays
    ``scheduled`` and is retried by the next sweep.
    """
    max_rows = _dispatch_limit(limit)
    if max_rows == 0:
        return 0

    candidates = query(WS, SELECT_DUE_SQL, (WS, max_rows))
    enqueued = 0
    for candidate in candidates:
        publication_id = str(candidate.get("id") or "").strip()
        if not publication_id:
            continue
        try:
            valid, reason = _revalidate_approval(
                publication_id, candidate.get("approval_id")
            )
            if not valid:
                _fail_publication(publication_id, reason)
                continue
            if _claim_and_enqueue(publication_id):
                enqueued += 1
        except Exception as error:  # noqa: BLE001 - one bad row must not abort the sweep
            log.warning(
                "dispatch: could not process publication %s (%s); it stays scheduled",
                publication_id, type(error).__name__,
            )
    if enqueued:
        log.info(
            "dispatch: enqueued %s publish job(s) from %s due candidate(s)",
            enqueued, len(candidates),
        )
    return enqueued


def cancel_publication(publication_id: str, reason: str = "") -> dict:
    """Cancel a publication that has not been picked up yet; return the updated row.

    Only ``state='scheduled'`` can be cancelled: once the publish handler has claimed a row
    (``dispatching``/``processing``) the post may be in flight at the provider, so cancelling
    is not honest. A non-cancellable or missing publication raises ``ValueError`` with a safe
    message; nothing is changed. The reason is stored in ``last_error`` (bounded, single line).
    """
    target = _uuid_text(publication_id, "publication_id")
    note = _reason_text(reason)

    with tx(WS) as cur:
        cur.execute(CANCEL_PUBLICATION_SQL, (note, WS, target))
        updated = cur.fetchone()
    if updated is not None:
        cancelled = dict(updated)
        log.info(
            "dispatch: publication %s cancelled (state=%s)", target,
            str(cancelled.get("state") or "failed"),
        )
        return cancelled

    rows = query(WS, SELECT_PUBLICATION_SQL, (WS, target))
    if not rows:
        raise ValueError(f"publication {target} was not found in this workspace")
    state = str(rows[0].get("state") or "unknown")
    raise ValueError(
        f"publication {target} cannot be cancelled from state {state!r}; "
        "only 'scheduled' publications can be cancelled"
    )


__all__ = [
    "create_publication",
    "dispatch_due",
    "cancel_publication",
    "INVALID_APPROVAL_ERROR",
    "NO_APPROVAL_ERROR",
    "ERROR_CHARS",
    "MAX_DISPATCH_LIMIT",
    "ACTIVE_JOB_STATUSES",
    "TERMINAL_STATES",
    "PUBLISH_JOB_KIND",
]
