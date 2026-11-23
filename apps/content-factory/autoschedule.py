"""Auto-scheduler: every approved, unscheduled content version gets the next free posting slot.

The human approval stays the gate: this only picks *when*. ``dispatch.create_publication``
re-checks the approval (valid, unexpired, snapshot unchanged) under a row lock, so a draft that
was edited after approval is refused, never posted. Publishing itself still goes through
``publisher.py``: LIVE when ``PUBLISH_DRY_RUN=0`` (approval = consent to post in the next slot).

Config (env, all optional):

* ``AUTO_SCHEDULE`` -- ``1`` to run (code default ``0``; the compose file opts in with ``1``);
* ``AUTO_SCHEDULE_SLOTS`` -- local wall times, e.g. ``09:00,18:00`` (default);
* ``AUTO_SCHEDULE_DAYS`` -- ISO weekdays allowed, e.g. ``1-5`` or ``1,3,5`` (default ``1-7``);
* ``SCHEDULE_TZ`` -- the same zone the schedule API uses (default Asia/Riyadh).

One post per channel per slot; a slot less than ``LEAD_MINUTES`` away is skipped so there is
always time to cancel. Runs from the 5-minute maintenance tick.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from db import WS, query

log = logging.getLogger("creator.autoschedule")

LEAD_MINUTES = 30
HORIZON_DAYS = 14
MAX_PER_TICK = 10

CANDIDATES_SQL = """
SELECT cv.id, cv.channel
  FROM content_version cv
 WHERE cv.workspace_id = %s::uuid
   AND cv.status = 'review'
   AND (SELECT a.status FROM approval a
         WHERE a.workspace_id = cv.workspace_id AND a.content_version_id = cv.id
         ORDER BY a.created_at DESC, a.id DESC LIMIT 1) = 'approved'
   -- an expired approval would be refused by dispatch every tick and starve newer rows
   AND NOT EXISTS (SELECT 1 FROM approval a2
                    WHERE a2.workspace_id = cv.workspace_id AND a2.content_version_id = cv.id
                      AND a2.status = 'approved' AND a2.expires_at IS NOT NULL
                      AND a2.expires_at <= now()
                      AND a2.created_at = (SELECT max(a3.created_at) FROM approval a3
                                            WHERE a3.workspace_id = cv.workspace_id
                                              AND a3.content_version_id = cv.id))
   -- Never scheduled before: a failed publication is NOT re-picked (that would loop every slot
   -- on a permanent error such as a missing channel); jobs.py already retries retryable ones.
   AND NOT EXISTS (SELECT 1 FROM publication p
                    WHERE p.workspace_id = cv.workspace_id AND p.content_version_id = cv.id)
 ORDER BY cv.created_at
 LIMIT %s
"""

TAKEN_SQL = """
SELECT channel, due_at FROM publication
 WHERE workspace_id = %s::uuid AND due_at >= %s AND state <> 'failed'
"""


def enabled() -> bool:
    return (os.environ.get("AUTO_SCHEDULE") or "0").strip().lower() in ("1", "true", "yes", "on")


def parse_slots(text: str | None) -> list[tuple[int, int]]:
    out = []
    for part in (text or "09:00,18:00").split(","):
        part = part.strip()
        if not part:
            continue
        h, _, m = part.partition(":")
        hh, mm = int(h), int(m or 0)
        if not (0 <= hh < 24 and 0 <= mm < 60):
            raise ValueError(f"bad slot {part!r}")
        out.append((hh, mm))
    if not out:
        raise ValueError("AUTO_SCHEDULE_SLOTS is empty")
    return sorted(set(out))


def parse_days(text: str | None) -> set[int]:
    days: set[int] = set()
    for part in (text or "1-7").split(","):
        part = part.strip()
        if "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
            days.update(range(a, b + 1))
        elif part:
            days.add(int(part))
    if not days or not days <= set(range(1, 8)):
        raise ValueError("AUTO_SCHEDULE_DAYS must name ISO weekdays 1-7")
    return days


def _zone():
    import creator_api  # the one place the schedule time zone is resolved
    return creator_api._schedule_zone()


def slot_times(now: datetime, slots: list[tuple[int, int]], days: set[int], tz) -> Iterable[datetime]:
    """Future slot instants (UTC), in order, from ``now + LEAD_MINUTES`` up to the horizon."""
    earliest = now + timedelta(minutes=LEAD_MINUTES)
    local = now.astimezone(tz)
    for d in range(HORIZON_DAYS + 1):
        day = (local + timedelta(days=d)).date()
        if day.isoweekday() not in days:
            continue
        for hh, mm in slots:
            at = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz).astimezone(timezone.utc)
            if at >= earliest:
                yield at


def next_free(channel: str, taken: set[tuple[str, datetime]], now: datetime,
              slots, days, tz) -> datetime | None:
    for at in slot_times(now, slots, days, tz):
        if (channel, at) not in taken:
            return at
    return None


def tick(now: datetime | None = None) -> dict[str, Any]:
    """Schedule what is approved and unscheduled. Never raises; returns a small report."""
    report: dict[str, Any] = {"enabled": enabled(), "scheduled": [], "skipped": 0}
    if not report["enabled"]:
        return report
    import dispatch
    now = now or datetime.now(timezone.utc)
    try:
        slots = parse_slots(os.environ.get("AUTO_SCHEDULE_SLOTS"))
        days = parse_days(os.environ.get("AUTO_SCHEDULE_DAYS"))
    except ValueError as e:
        report["error"] = str(e)
        return report
    tz = _zone()
    taken = {(str(r["channel"] or ""), r["due_at"].astimezone(timezone.utc))
             for r in query(WS, TAKEN_SQL, (WS, now)) if r.get("due_at")}
    for row in query(WS, CANDIDATES_SQL, (WS, MAX_PER_TICK)):
        cid, channel = str(row["id"]), str(row.get("channel") or "")
        at = next_free(channel, taken, now, slots, days, tz)
        if at is None:
            report["skipped"] += 1
            continue
        try:
            created = dispatch.create_publication(cid, at)
        except ValueError:            # approval stale/expired or already scheduled: leave it
            report["skipped"] += 1
            continue
        taken.add((channel, at))
        report["scheduled"].append({"content_version_id": cid, "channel": channel,
                                    "due_at": at.isoformat(),
                                    "publication_id": str(created.get("publication_id") or "")})
        log.info("autoschedule: content_version %s -> %s (%s)", cid, at.isoformat(), channel)
    return report
