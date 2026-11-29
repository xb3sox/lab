"""Human approval gate for CreatorOS Lite (week 2, module A).

One approval binds a human decision to one exact snapshot of a content version.
The snapshot is a SHA-256 over canonical JSON of the fields a human actually
approves -- title, script, channel, due_at, asset_ids, visibility, category --
and nothing else: ids, status and timestamps (``created_at``/``updated_at``) are
volatile or bookkeeping, so they never enter the hash. Any later edit of an
approved field therefore changes the recomputed hash and ``is_valid`` stops
trusting the approval: the gate fails closed instead of publishing stale work.

Every statement is workspace-scoped (``workspace_id = %s::uuid``), every value
is a bound parameter, there is no DDL, no credential access and no content body
is ever logged. Statements are single-purpose; ``decide`` is the only multi-step
path and it runs under a row lock so two operators cannot both decide.

Public interface::

    from approval import snapshot_sha256, request_approval, decide, is_valid, expire_stale

    requested = request_approval(content_version_id)              # -> dict
    decision  = decide(requested["approval_id"], approved=True)   # -> dict
    ok        = is_valid(requested["approval_id"])                # -> bool
    expired   = expire_stale()                                    # worker sweep -> int
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import date, datetime, timezone
from typing import Any, Mapping
from uuid import UUID

from db import WS, execute, query, tx

log = logging.getLogger("approval")

# A pending approval nobody decides is stale after one day by default.
DEFAULT_TTL_MINUTES = 1440

# The only fields a human approves. Everything else is deliberately outside the
# snapshot (the whitelist below is the contract, not an accident).
SNAPSHOT_FIELDS: tuple[str, ...] = (
    "title",
    "script",
    "channel",
    "due_at",
    "asset_ids",
    "visibility",
    "category",
)
# Explicitly excluded even if someone later adds one of these names to the
# field list above: they change on every write and carry no approval meaning.
VOLATILE_FIELDS: frozenset[str] = frozenset({"created_at", "updated_at"})

# Stable, sorted, no-whitespace field set: this is what gets hashed.
HASHED_FIELDS: tuple[str, ...] = tuple(
    name for name in SNAPSHOT_FIELDS if name not in VOLATILE_FIELDS
)

# -- SQL: constants only, never built with f-strings ---------------------------
# The workspace predicate leads every WHERE (RLS-ready), and every uuid parameter
# carries an explicit ::uuid cast because a bound text parameter does not compare
# to a uuid column implicitly in Postgres.

SELECT_CONTENT_SQL = """
SELECT id, workspace_id, title, script, channel, asset_ids, meta
FROM content_version
WHERE workspace_id = %s::uuid AND id = %s::uuid
"""

INSERT_APPROVAL_SQL = """
INSERT INTO approval (workspace_id, content_version_id, status, snapshot_sha256, expires_at)
VALUES (%s::uuid, %s::uuid, 'pending', %s, now() + make_interval(mins => %s::integer))
RETURNING id, workspace_id, content_version_id, status, snapshot_sha256, requested_by,
          decided_by, note, expires_at, approved_at, created_at, updated_at
"""

SELECT_APPROVAL_SQL = """
SELECT id, workspace_id, content_version_id, status, snapshot_sha256,
       expires_at, decided_by, note, approved_at
FROM approval
WHERE workspace_id = %s::uuid AND id = %s::uuid
"""

SELECT_APPROVAL_FOR_UPDATE_SQL = """
SELECT id, workspace_id, content_version_id, status, snapshot_sha256,
       expires_at, decided_by, note, approved_at,
       EXISTS (SELECT 1 FROM content_version cv WHERE cv.id = approval.content_version_id
               AND cv.workspace_id = approval.workspace_id AND cv.meta->'dry_run' = 'true'::jsonb) AS practice
FROM approval
WHERE workspace_id = %s::uuid AND id = %s::uuid
FOR UPDATE
"""

DECIDE_SQL = """
UPDATE approval
SET status = %s,
    decided_by = %s,
    note = %s,
    approved_at = now(),
    updated_at = now()
WHERE workspace_id = %s::uuid AND id = %s::uuid AND status = 'pending'
RETURNING id, workspace_id, content_version_id, status, snapshot_sha256, requested_by,
          decided_by, note, expires_at, approved_at, created_at, updated_at
"""

MARK_EXPIRED_SQL = """
UPDATE approval
SET status = 'expired', updated_at = now()
WHERE workspace_id = %s::uuid AND id = %s::uuid AND status = 'pending'
"""

EXPIRE_STALE_SQL = """
UPDATE approval
SET status = 'expired', updated_at = now()
WHERE workspace_id = %s::uuid
  AND status IN ('pending', 'approved')
  AND expires_at IS NOT NULL
  AND expires_at <= now()
"""


# -- value normalisation ------------------------------------------------------
def _text(value: Any) -> str:
    """Text field -> str; None becomes "". Content is never logged or printed."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    return str(value)


def _optional_text(value: Any) -> str | None:
    """Optional text field: keep None distinct from "" (they hash differently)."""
    if value is None:
        return None
    return _text(value)


def _asset_ids(value: Any) -> list[int]:
    """Integer asset ids in ascending order; the order they arrive in is noise."""
    if value is None:
        return []
    if isinstance(value, (str, bytes, bytearray)):
        raise TypeError("snapshot: asset_ids must be a sequence of integers, not text")
    try:
        items = list(value)
    except TypeError:
        raise TypeError("snapshot: asset_ids must be a sequence of integers") from None
    ids: list[int] = []
    for item in items:
        if isinstance(item, bool):
            raise TypeError("snapshot: asset_ids must not contain booleans")
        try:
            ids.append(int(item))
        except (TypeError, ValueError):
            raise TypeError("snapshot: asset_ids must contain integers only") from None
    ids.sort()
    return ids


def _iso_due_at(value: Any) -> str | None:
    """ISO 8601 string or None; date/datetime values are normalised the same way.

    A datetime and the equivalent ISO string therefore hash identically, and a
    naive datetime is not silently reinterpreted.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            return datetime.fromisoformat(raw).isoformat()
        except ValueError:
            return raw  # not parseable: hash exactly what the caller stored
    raise TypeError("snapshot: due_at must be an ISO 8601 string, date or datetime")


def _meta(value: Any) -> dict:
    """jsonb normally arrives as dict; tolerate a text/json-encoded one."""
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return dict(decoded) if isinstance(decoded, Mapping) else {}
    return {}


def _snapshot_payload(content: Mapping[str, Any]) -> dict:
    """Canonical, comparable projection of the approved fields."""
    if not isinstance(content, Mapping):
        raise TypeError("snapshot_sha256: content must be a mapping")
    fields = {name: content.get(name) for name in HASHED_FIELDS}
    return {
        "title": _text(fields.get("title")),
        "script": _text(fields.get("script")),
        "channel": _text(fields.get("channel")),
        "due_at": _iso_due_at(fields.get("due_at")),
        "asset_ids": _asset_ids(fields.get("asset_ids")),
        "visibility": _optional_text(fields.get("visibility")),
        "category": _optional_text(fields.get("category")),
    }


def _content_from_row(row: Mapping[str, Any], due_at: Any = None) -> dict:
    """Project a ``content_version`` row onto the approved field set.

    ``visibility``/``category``/``due_at`` live in ``meta`` in the real schema;
    column values, when a row carries them, win over the meta copies.
    """
    meta = _meta(row.get("meta"))
    effective_due_at = due_at
    if effective_due_at is None:
        effective_due_at = row.get("due_at")
    if effective_due_at is None:
        effective_due_at = meta.get("due_at")
    return {
        "title": row.get("title"),
        "script": row.get("script"),
        "channel": row.get("channel"),
        "due_at": effective_due_at,
        "asset_ids": row.get("asset_ids"),
        "visibility": row.get("visibility", meta.get("visibility")),
        "category": row.get("category", meta.get("category")),
    }


def _aware(value: datetime) -> datetime:
    """Naive timestamps are assumed UTC so expiry comparisons never explode."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _is_expired(value: Any, now: datetime | None = None) -> bool:
    """True when ``expires_at`` has passed. Unreadable/unknown values fail closed."""
    if value is None:
        return False  # no expiry recorded: never expires (still needs status approved)
    moment = now or _utcnow()
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip())
        except ValueError:
            return True
    if isinstance(value, datetime):
        return _aware(value) <= _aware(moment)
    if isinstance(value, date):
        return value < moment.date()
    return True


def _uuid_text(value: Any, field: str) -> str:
    """Validate a uuid argument before it reaches Postgres; raise ValueError."""
    text = "" if value is None else str(value).strip()
    if not text:
        raise ValueError(f"{field} is required")
    try:
        UUID(text)
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"{field} must be a valid UUID") from None
    return text


def _ttl_minutes(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("ttl_minutes must be a positive integer")
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        raise ValueError("ttl_minutes must be a positive integer") from None
    if minutes <= 0:
        raise ValueError("ttl_minutes must be a positive integer")
    return minutes


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise TypeError("decide: approved must be a bool")


def _content_row(content_version_id: str) -> dict:
    rows = query(WS, SELECT_CONTENT_SQL, (WS, content_version_id))
    if not rows:
        raise ValueError(
            f"content_version {content_version_id} was not found in this workspace"
        )
    return dict(rows[0])


# -- public interface ---------------------------------------------------------
def snapshot_sha256(content: dict) -> str:
    """Deterministic SHA-256 of the approved fields of ``content`` (hex digest).

    Canonical JSON: sorted keys, ``(",", ":")`` separators, ``ensure_ascii=False``.
    Only ``HASHED_FIELDS`` are read, so adding ids or timestamps to the input --
    including the volatile ``created_at``/``updated_at`` -- never changes the hash.
    Asset id order and datetime-vs-ISO-string ``due_at`` do not change it either.
    """
    canonical = json.dumps(
        _snapshot_payload(content),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def request_approval(
    content_version_id: str,
    due_at: Any = None,
    ttl_minutes: int = DEFAULT_TTL_MINUTES,
) -> dict:
    """Create one pending approval bound to the current snapshot of a content version.

    ``due_at`` (datetime/date/ISO string) overrides the content's own
    ``meta.due_at`` for the hashed snapshot. Pass it only when it really is the
    content's publish date: ``is_valid`` later recomputes the hash from the
    stored content (= ``meta.due_at``), so an override that is never persisted
    makes the approval correctly read as stale, and the gate fails closed.

    Returns ``{"approval_id", "snapshot_sha256", "expires_at"}``.
    """
    content_id = _uuid_text(content_version_id, "content_version_id")
    ttl = _ttl_minutes(ttl_minutes)

    row = _content_row(content_id)
    if is_practice(row.get("meta")):
        raise ValueError("Practice drafts only accept feedback.")
    content = _content_from_row(row, due_at=due_at)
    digest = snapshot_sha256(content)

    inserted = query(WS, INSERT_APPROVAL_SQL, (WS, content_id, digest, ttl))
    if not inserted:
        raise RuntimeError("request_approval: insert returned no approval row")
    approval_row = dict(inserted[0])
    return {
        "approval_id": str(approval_row["id"]),
        "snapshot_sha256": str(approval_row.get("snapshot_sha256") or digest),
        "expires_at": approval_row.get("expires_at"),
    }


def decide(
    approval_id: str,
    approved: bool,
    note: str = "",
    decided_by: str = "owner",
) -> dict:
    """Approve or reject one pending, unexpired approval; return the updated row.

    The row is locked ``FOR UPDATE`` inside one transaction, so two operators
    cannot both decide it: the loser sees a non-pending status. An expired
    pending approval is first marked ``'expired'`` (committed) and then raises
    ``ValueError``; a missing/non-pending approval raises ``ValueError`` too.
    ``approved_at`` records the decision time for both outcomes.
    """
    target = _uuid_text(approval_id, "approval_id")
    decision = "approved" if _as_bool(approved) else "rejected"
    note_text = "" if note is None else str(note)
    decider = "owner" if decided_by is None else str(decided_by)

    expired = False
    updated: dict | None = None

    with tx(WS) as cur:
        cur.execute(SELECT_APPROVAL_FOR_UPDATE_SQL, (WS, target))
        row = cur.fetchone()
        if row is None:
            raise ValueError(f"approval {target} was not found in this workspace")
        if row.get("practice"):
            raise ValueError("Practice drafts only accept feedback.")
        status = str(dict(row).get("status") or "")
        if status != "pending":
            raise ValueError(
                f"approval {target} is not pending (status={status or 'unknown'})"
            )
        if _is_expired(dict(row).get("expires_at")):
            expired = True  # mark + raise outside the transaction (a mark must commit)
        else:
            cur.execute(DECIDE_SQL, (decision, decider, note_text, WS, target))
            decided = cur.fetchone()
            updated = dict(decided) if decided is not None else None

    if expired:
        execute(WS, MARK_EXPIRED_SQL, (WS, target))
        log.info("approval %s expired before it could be decided", target)
        raise ValueError(f"approval {target} expired and cannot be decided")
    if updated is None:
        raise ValueError(f"approval {target} could not be updated")
    if decision == "rejected":
        _learn_from_reject(updated, note_text, decider)
    return updated


#: Notes that are machine labels, not the owner's reasons.
_NOT_A_REASON = {"", "via telegram"}


def _learn_from_reject(row: dict, note: str, decider: str) -> None:
    """A human reject reason becomes an "Avoid: ..." learning note (best effort, never raises)."""
    reason = " ".join(str(note or "").split())
    if reason.lower() in _NOT_A_REASON or not decider.startswith("owner"):
        return
    try:
        import learning
        learning.add(f"Avoid: {reason}"[:200], tags=["reject"], source="review",
                     content_version_id=str(row.get("content_version_id") or "") or None)
    except Exception as error:  # noqa: BLE001 - the decision already committed
        log.info("approval: reject note not saved as a learning (%s)", type(error).__name__)


def record_telegram_reject_reason(approval_id: str, text: str) -> None:
    """Save a reason once, without changing the already-rejected decision."""
    aid = _uuid_text(approval_id, "approval_id")
    reason = " ".join(text.split())
    if reason.lower() in _NOT_A_REASON or len(reason) > 193 or "\x00" in reason:
        raise ValueError("Reply with a reason of 1–193 characters.")
    rows = query(WS, """
        WITH recorded AS (
            UPDATE approval SET note = %s, updated_at = now()
            WHERE workspace_id = %s::uuid AND id = %s::uuid
              AND status = 'rejected' AND decided_by = 'owner:telegram' AND note = 'via Telegram'
            RETURNING workspace_id, content_version_id
        )
        INSERT INTO learning_note (workspace_id, content_version_id, title, tags, source)
        SELECT workspace_id, content_version_id, %s, ARRAY['reject'], 'review'
        FROM recorded RETURNING id
    """, (reason, WS, aid, f"Avoid: {reason}"))
    if not rows:
        raise ValueError("This rejection is no longer waiting for a reason.")


def is_valid(approval_id: str, *, expected_snapshot: str | None = None) -> bool:
    """True only for an approved, unexpired approval whose snapshot still matches.

    Recomputes the content hash from the current ``content_version`` row, so any
    edit to an approved field invalidates the approval. Never raises: a missing
    row, a malformed id, a database error or a bad timestamp all answer ``False``
    (an approval gate must fail closed, not 500 the caller).
    """
    try:
        target = _uuid_text(approval_id, "approval_id")
    except ValueError:
        return False

    try:
        rows = query(WS, SELECT_APPROVAL_SQL, (WS, target))
        if not rows:
            return False
        approval_row = dict(rows[0])
        if str(approval_row.get("status") or "") != "approved":
            return False
        if _is_expired(approval_row.get("expires_at")):
            return False
        stored = str(approval_row.get("snapshot_sha256") or "")
        if not stored:
            return False
        if expected_snapshot is not None and not hmac.compare_digest(stored, expected_snapshot):
            return False
        content_id = approval_row.get("content_version_id")
        if content_id is None:
            return False
        if expected_snapshot is not None:
            latest = query(WS, """SELECT id FROM approval WHERE workspace_id = %s::uuid
                AND content_version_id = %s::uuid ORDER BY created_at DESC, id DESC LIMIT 1""", (WS, content_id))
            if not latest or str(latest[0]["id"]) != target:
                return False
        content_rows = query(WS, SELECT_CONTENT_SQL, (WS, str(content_id)))
        if not content_rows or is_practice(content_rows[0].get("meta")):
            return False
        expected = snapshot_sha256(_content_from_row(dict(content_rows[0])))
    except Exception as error:  # noqa: BLE001 - the gate answers, it never explodes
        log.warning("is_valid: failing closed after %s", type(error).__name__)
        return False

    return hmac.compare_digest(stored, expected)


def is_practice(meta) -> bool:
    return _meta(meta).get("dry_run") is True


def practice_feedback(content_version_id: str, liked: bool, reason: str = "") -> None:
    """Archive a practice draft and record its lesson in the same transaction."""
    cid = _uuid_text(content_version_id, "content_version_id")
    reason = " ".join(reason.split())
    if not liked and not reason:
        raise ValueError("Give a reason for the thumbs down.")
    if len(reason) > 500 or "\x00" in reason:
        raise ValueError("Use a reason of at most 500 characters without control characters.")
    rows = query(WS, """
        WITH reviewed AS (
            UPDATE content_version SET status = 'archived', updated_at = now(),
                meta = meta || '{"practice_reviewed": true}'::jsonb
            WHERE workspace_id = %s::uuid AND id = %s::uuid
              AND status IN ('ideation', 'review') AND meta->'dry_run' = 'true'::jsonb
              AND meta->'practice_reviewed' IS DISTINCT FROM 'true'::jsonb
            RETURNING workspace_id, id, title
        )
        INSERT INTO learning_note (workspace_id, content_version_id, title, body, source)
        SELECT workspace_id, id, CASE WHEN %s THEN left('Keep: ' || title, 200)
                                     ELSE left('Avoid: ' || %s, 200) END,
               %s, 'human' FROM reviewed
        RETURNING id
    """, (WS, cid, liked, reason, reason))
    if not rows:
        raise ValueError("This practice draft is no longer awaiting feedback.")


def matches_snapshot(row: Mapping[str, Any], expected: str) -> bool:
    return snapshot_sha256(_content_from_row(row)) == expected


def expire_stale() -> int:
    """Mark every pending/approved approval past ``expires_at`` as expired.

    Called by the worker on a schedule; returns the number of rows changed.
    Rejected/revoked rows and rows without an expiry are untouched.
    """
    changed = execute(WS, EXPIRE_STALE_SQL, (WS,))
    count = int(changed) if changed and changed > 0 else 0
    if count:
        log.info("expire_stale: %s approval(s) expired", count)
    return count


__all__ = [
    "snapshot_sha256",
    "request_approval",
    "decide",
    "is_valid",
    "expire_stale",
    "DEFAULT_TTL_MINUTES",
    "SNAPSHOT_FIELDS",
    "VOLATILE_FIELDS",
    "HASHED_FIELDS",
]
