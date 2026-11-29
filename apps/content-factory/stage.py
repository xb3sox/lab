"""Where a content version really is in its journey, derived from approval + publication rows.

``content_version.status`` stays ``'review'`` after a decision (dispatch and autoschedule rely on
that), so "waiting for the owner" must be derived, never read from the status alone.
"""
from __future__ import annotations

TELEGRAM_HANDOFF_SQL = "coalesce(starts_with(p.provider_id, 'telegram:'), false)"


def awaiting_decision(alias: str = "cv") -> str:
    """SQL predicate: in review, never scheduled, and its latest approval is undecided.

    Undecided = no approval yet, or a latest approval that was never approved/rejected/revoked
    and has no decision time (so one that lapsed unanswered still waits).
    """
    a = alias
    return f"""({a}.status = 'review'
   AND NOT EXISTS (SELECT 1 FROM publication p
                    WHERE p.workspace_id = {a}.workspace_id AND p.content_version_id = {a}.id)
   AND NOT coalesce((SELECT ap.status IN ('approved', 'rejected', 'revoked') OR ap.approved_at IS NOT NULL
                       FROM approval ap
                      WHERE ap.workspace_id = {a}.workspace_id AND ap.content_version_id = {a}.id
                      ORDER BY ap.created_at DESC, ap.id DESC LIMIT 1), false))"""


def stage_sql(alias: str = "cv") -> str:
    """SQL expression: the stage the owner should see (Pipeline columns)."""
    a = alias
    latest = f"""(SELECT ap.status FROM approval ap
                  WHERE ap.workspace_id = {a}.workspace_id AND ap.content_version_id = {a}.id
                  ORDER BY ap.created_at DESC, ap.id DESC LIMIT 1)"""
    return f"""CASE
  WHEN {a}.status NOT IN ('review', 'published') THEN {a}.status
  WHEN EXISTS (SELECT 1 FROM publication p WHERE p.workspace_id = {a}.workspace_id
                 AND p.content_version_id = {a}.id AND p.state = 'confirmed'
                 AND NOT {TELEGRAM_HANDOFF_SQL}) THEN 'published'
  WHEN EXISTS (SELECT 1 FROM publication p WHERE p.workspace_id = {a}.workspace_id
                 AND p.content_version_id = {a}.id AND p.state = 'confirmed'
                 AND {TELEGRAM_HANDOFF_SQL}) THEN 'handed_off'
  WHEN {a}.status = 'published' THEN {a}.status
  WHEN EXISTS (SELECT 1 FROM publication p WHERE p.workspace_id = {a}.workspace_id
                 AND p.content_version_id = {a}.id AND p.state <> 'failed') THEN 'scheduled'
  WHEN {latest} = 'rejected' THEN 'archived'
  WHEN {latest} = 'approved' THEN 'scheduled'
  ELSE {a}.status END"""
