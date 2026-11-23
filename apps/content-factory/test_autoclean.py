import datetime as dt
import unittest

import autoclean as ac

NOW = dt.datetime(2026, 11, 23, 12, 0, tzinfo=dt.timezone.utc)


class FakeDB:
    def __init__(self, rows=None, rowcount=0):
        self.rows = rows or []
        self.rowcount = rowcount
        self.calls = []

    def query(self, sql, params=()):
        self.calls.append(("query", sql, tuple(params)))
        return list(self.rows)

    def execute(self, sql, params=()):
        self.calls.append(("execute", sql, tuple(params)))
        return self.rowcount


class Sweep(unittest.TestCase):
    def test_archives_and_reports_count(self):
        db = FakeDB(rowcount=3)
        out = ac.sweep(query=db.query, execute=db.execute, now=NOW, max_age_days=7)
        self.assertEqual(out, {"archived": 3})
        self.assertEqual(len(db.calls), 1)
        self.assertEqual(db.calls[0][0], "execute")

    def test_sql_is_autopilot_only_and_parameterised(self):
        db = FakeDB(rowcount=0)
        ac.sweep(query=db.query, execute=db.execute, now=NOW, max_age_days=7)
        _, sql, params = db.calls[0]
        self.assertIn("UPDATE content_version", sql)
        self.assertIn("meta->>'autopilot' = %s", sql)
        self.assertIn("status = ANY(%s)", sql)
        self.assertIn("created_at < %s", sql)
        self.assertIn("'archived'", sql)  # target status is a literal, never a param value
        # no value is interpolated into the SQL text
        for needle in ("expired", "true", "ideation", "review", "2026"):
            self.assertNotIn(needle, sql.replace("'archived'", ""), needle)
        self.assertNotIn("DELETE", sql.upper())
        self.assertNotIn("%(", sql)

    def test_params_and_cutoff(self):
        db = FakeDB()
        ac.sweep(query=db.query, execute=db.execute, now=NOW, max_age_days=7)
        params = db.calls[0][2]
        self.assertEqual(params[0], "expired")
        self.assertEqual(params[1], "true")
        self.assertEqual(sorted(params[2]), ["ideation", "review"])
        self.assertEqual(params[3], NOW - dt.timedelta(days=7))

    def test_none_rowcount_is_zero(self):
        db = FakeDB(rowcount=None)
        self.assertEqual(ac.sweep(query=db.query, execute=lambda s, p: None, now=NOW),
                         {"archived": 0})

    def test_rejects_bad_age(self):
        db = FakeDB()
        for bad in (0, -1):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ac.sweep(query=db.query, execute=db.execute, now=NOW, max_age_days=bad)
        self.assertEqual(db.calls, [])

    def test_default_age_is_seven_days(self):
        db = FakeDB()
        ac.sweep(query=db.query, execute=db.execute, now=NOW)
        self.assertEqual(db.calls[0][2][3], NOW - dt.timedelta(days=7))


class FailedPublications(unittest.TestCase):
    def test_queries_failed_state_within_window(self):
        rows = [{"id": "p1", "content_version_id": "c1", "channel": "x",
                 "attempts": 2, "last_error": "boom", "updated_at": NOW}]
        db = FakeDB(rows=rows)
        out = ac.failed_publications(db.query, since_hours=24, now=NOW)
        self.assertEqual(out, rows)
        _, sql, params = db.calls[0]
        self.assertIn("FROM publication", sql)
        self.assertIn("state = %s", sql)
        self.assertIn("updated_at >= %s", sql)
        self.assertEqual(params, ("failed", NOW - dt.timedelta(hours=24)))

    def test_default_window_is_24_hours(self):
        db = FakeDB()
        ac.failed_publications(db.query, now=NOW)
        self.assertEqual(db.calls[0][2][1], NOW - dt.timedelta(hours=24))

    def test_rejects_bad_window(self):
        db = FakeDB()
        with self.assertRaises(ValueError):
            ac.failed_publications(db.query, since_hours=0, now=NOW)
        self.assertEqual(db.calls, [])


if __name__ == "__main__":
    unittest.main()
