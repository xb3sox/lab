"""Auto-scheduler: off by default, slot math, one post per channel per slot, approval re-check."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import autoschedule as a

TZ = timezone(timedelta(hours=3))


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("AUTO_SCHEDULE", raising=False)
    assert a.tick() == {"enabled": False, "scheduled": [], "skipped": 0}


def test_parse_slots_and_days():
    assert a.parse_slots("18:00, 9:30,18:00") == [(9, 30), (18, 0)]
    assert a.parse_days("1-5") == {1, 2, 3, 4, 5}
    with pytest.raises(ValueError):
        a.parse_slots("25:00")
    with pytest.raises(ValueError):
        a.parse_days("0-9")


def test_next_slot_respects_lead_time_and_weekdays():
    now = datetime(2026, 11, 20, 5, 45, tzinfo=timezone.utc)          # Fri 08:45 local
    at = a.next_free("instagram", set(), now, [(9, 0), (18, 0)], {1, 2, 3, 4, 5}, TZ)
    assert at == datetime(2026, 11, 20, 15, 0, tzinfo=timezone.utc)   # 09:00 is < 30 min away -> 18:00
    sat = datetime(2026, 11, 21, 5, 0, tzinfo=timezone.utc)
    assert a.next_free("x", set(), sat, [(9, 0)], {1, 2, 3, 4, 5}, TZ).date().isoweekday() == 1


def test_taken_slot_is_skipped_per_channel():
    now = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
    first = a.next_free("ig", set(), now, [(9, 0)], set(range(1, 8)), TZ)
    second = a.next_free("ig", {("ig", first)}, now, [(9, 0)], set(range(1, 8)), TZ)
    other = a.next_free("li", {("ig", first)}, now, [(9, 0)], set(range(1, 8)), TZ)
    assert second == first + timedelta(days=1) and other == first


def test_tick_schedules_and_skips_refused(monkeypatch):
    import dispatch
    monkeypatch.setenv("AUTO_SCHEDULE", "1")
    monkeypatch.setattr(a, "_zone", lambda: TZ)
    rows = {a.TAKEN_SQL: [], a.CANDIDATES_SQL: [{"id": "c1", "channel": "ig"}, {"id": "c2", "channel": "ig"}]}
    monkeypatch.setattr(a, "query", lambda ws, sql, params: rows[sql])
    calls = []

    def create(cid, at):
        calls.append((cid, at))
        if cid == "c2":
            raise ValueError("stale approval")
        return {"publication_id": "p1", "state": "scheduled"}
    monkeypatch.setattr(dispatch, "create_publication", create)
    r = a.tick(datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc))
    assert [s["content_version_id"] for s in r["scheduled"]] == ["c1"] and r["skipped"] == 1
    assert calls[0][1] != calls[1][1]          # c2 was offered the next slot, not c1's


def test_bad_config_reports_instead_of_raising(monkeypatch):
    monkeypatch.setenv("AUTO_SCHEDULE", "1")
    monkeypatch.setenv("AUTO_SCHEDULE_SLOTS", "nope")
    assert "error" in a.tick()
