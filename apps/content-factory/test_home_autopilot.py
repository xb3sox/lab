"""Home page autopilot cards (creator_ui.command_center) -- hermetic, stdlib ``unittest``.

Run with ``python -m pytest -q test_home_autopilot.py`` from the app directory. ``conftest.py``
registers the psycopg stub before collection. ``creator_ui.query`` is replaced by an in-memory
fake that dispatches on SQL shape, so no connection is ever opened.

Covers: no autopilot brand gives the one-line "off" message with a link to Brands; an on brand
shows dry-run versus live state in words, its posts/day target and the review count; the last
run time, outcome and detail appear and are escaped; a missing ``autopilot_run`` table shows no
run line and no "awaiting migration" banner; a failed brand read shows "not connected"; brand
names and run details never become markup.
"""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from unittest import mock

import pathlib

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import creator_ui  # noqa: E402

WORKSPACE = {"name": "Lab", "currency": "USD", "timezone": "Asia/Riyadh"}
RUN_AT = datetime(2026, 11, 22, 9, 30, tzinfo=timezone.utc)


class FakeRequest:
    """The only Request surface the home page touches: ``query_params``."""

    def __init__(self, **params):
        self.query_params = {key: str(value) for key, value in params.items()}


class FakeDB:
    """Dispatch on SQL shape. Brand and run reads can be made to fail."""

    def __init__(self, *, brands=(), runs=(), runs_error=None, brand_error=None):
        self.brands = list(brands)
        self.runs = list(runs)
        self.runs_error = runs_error
        self.brand_error = brand_error
        self.calls: list[str] = []

    def query(self, ws, sql, params=()):
        text = " ".join(str(sql).split()).lower()
        self.calls.append(text)
        if "from brand b" in text:
            if self.brand_error is not None:
                raise self.brand_error
            return [dict(row) for row in self.brands]
        if "from autopilot_run" in text:
            if self.runs_error is not None:
                raise self.runs_error
            wanted = set(params[0]) if params else set()
            return [dict(row) for row in self.runs if row["brand_id"] in wanted]
        if text.startswith("select name, currency, timezone from workspace"):
            return [dict(WORKSPACE)]
        if "count(*)" in text:
            return [{"n": 0}]
        return []


def _body(response) -> str:
    body = response.body
    return body.decode("utf-8") if isinstance(body, bytes) else body


class _Base(unittest.TestCase):
    db: FakeDB

    def home(self, **params) -> str:
        with mock.patch.object(creator_ui, "query", self.db.query):
            response = creator_ui.command_center(FakeRequest(**params))
        return _body(response)

    def autopilot_section(self, body: str) -> str:
        start = body.index('<section aria-labelledby="autopilot">')
        return body[start: body.index("</section>", start) + len("</section>")]


def brand(brand_id, name, *, autopilot=True, dry_run=True, per_day=3, waiting=0):
    plan = {"autopilot": autopilot, "per_day": per_day}
    if dry_run is not None:
        plan["dry_run"] = dry_run
    return {"id": brand_id, "name": name, "plan": plan, "waiting": waiting}


class AutopilotOffTests(_Base):
    def setUp(self):
        self.db = FakeDB(brands=[])

    def test_off_message_links_to_brands(self):
        section = self.autopilot_section(self.home())
        self.assertIn("Autopilot is off for every brand. Turn it on in "
                      '<a href="/creator/brands">Brands</a>.', section)
        self.assertNotIn('class="card"', section)

    def test_no_run_query_when_no_brand_is_on(self):
        self.home()
        self.assertFalse(any("from autopilot_run" in call for call in self.db.calls))


class AutopilotCardTests(_Base):
    def test_dry_run_and_live_are_named_in_words(self):
        self.db = FakeDB(brands=[brand(1, "Dry Co", dry_run=True),
                                 brand(2, "Live Co", dry_run=False)])
        section = self.autopilot_section(self.home())
        self.assertIn("On (dry run)", section)
        self.assertEqual(section.count('class="badge approved">On<'), 1)
        self.assertIn("Dry Co", section)
        self.assertIn("Live Co", section)

    def test_missing_dry_run_flag_counts_as_dry_run(self):
        self.db = FakeDB(brands=[brand(1, "Default Co", dry_run=None)])
        self.assertIn("On (dry run)", self.autopilot_section(self.home()))

    def test_target_and_review_count_are_shown(self):
        self.db = FakeDB(brands=[brand(1, "Queue Co", per_day=4, waiting=2)])
        section = self.autopilot_section(self.home())
        self.assertIn("4 posts/day target", section)
        self.assertIn("2 waiting in review", section)

    def test_only_autopilot_brands_are_queried(self):
        self.db = FakeDB(brands=[brand(1, "On Co")])
        self.home()
        brand_sql = [call for call in self.db.calls if "from brand b" in call]
        self.assertTrue(brand_sql)
        self.assertIn("plan->>'autopilot' = 'true'", brand_sql[0])

    def test_hostile_brand_name_is_escaped(self):
        self.db = FakeDB(brands=[brand(1, "<img src=x onerror=alert(1)>")])
        section = self.autopilot_section(self.home())
        self.assertNotIn("<img", section)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", section)


class LastRunTests(_Base):
    def test_last_run_shows_time_outcome_and_detail(self):
        self.db = FakeDB(
            brands=[brand(1, "Run Co")],
            runs=[{"brand_id": 1, "at": RUN_AT, "outcome": "made",
                   "detail": "Posted a LinkedIn draft"}],
        )
        section = self.autopilot_section(self.home())
        self.assertIn('datetime="2026-11-22T09:30:00+00:00"', section)
        self.assertIn("Last run", section)
        self.assertIn("Made a post", section)
        self.assertIn("Posted a LinkedIn draft", section)

    def test_skipped_and_failed_outcomes_use_plain_words(self):
        self.db = FakeDB(
            brands=[brand(1, "Skip Co"), brand(2, "Fail Co")],
            runs=[{"brand_id": 1, "at": RUN_AT, "outcome": "skipped", "detail": "blackout date"},
                  {"brand_id": 2, "at": RUN_AT, "outcome": "failed", "detail": "model timeout"}],
        )
        section = self.autopilot_section(self.home())
        self.assertIn("Skipped", section)
        self.assertIn("Failed", section)
        self.assertIn("blackout date", section)
        self.assertIn("model timeout", section)

    def test_detail_is_escaped(self):
        self.db = FakeDB(
            brands=[brand(1, "Esc Co")],
            runs=[{"brand_id": 1, "at": RUN_AT, "outcome": "failed",
                   "detail": '<script>alert("x")</script>'}],
        )
        section = self.autopilot_section(self.home())
        self.assertNotIn("<script>", section)
        self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;", section)

    def test_brand_without_runs_says_so(self):
        self.db = FakeDB(brands=[brand(1, "Quiet Co")], runs=[])
        self.assertIn("No autopilot run yet.", self.autopilot_section(self.home()))

    def test_missing_autopilot_run_table_shows_no_run_line_and_no_banner(self):
        self.db = FakeDB(brands=[brand(1, "Lazy Co", waiting=1)],
                         runs_error=RuntimeError('relation "autopilot_run" does not exist'))
        body = self.home()
        section = self.autopilot_section(body)
        self.assertIn("Lazy Co", section)
        self.assertIn("1 waiting in review", section)
        self.assertNotIn("Last run", section)
        self.assertNotIn("No autopilot run yet.", section)
        self.assertNotIn("Awaiting migration", body)


class FailureTests(_Base):
    def test_failed_brand_read_shows_not_connected(self):
        self.db = FakeDB(brand_error=RuntimeError("fake database unavailable"))
        body = self.home()
        section = self.autopilot_section(body)
        self.assertIn('<p class="notconn">not connected</p>', section)
        self.assertNotIn("Autopilot is off", section)
        self.assertIn("<h1>Home</h1>", body)


if __name__ == "__main__":
    unittest.main()
