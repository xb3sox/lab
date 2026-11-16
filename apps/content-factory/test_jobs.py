"""Regression tests for the job queue contract (QA round-9 findings).

Hermetic: psycopg is stubbed before db is imported, the DB helpers are replaced
with fakes, and no Postgres is touched. Run with:

    python -m unittest test_jobs -v
"""
import json
import sys
import types
import unittest
from contextlib import contextmanager
from unittest import mock

try:  # the app container has psycopg; the Windows test host does not
    import psycopg  # noqa: F401
    import psycopg.rows  # noqa: F401
except ModuleNotFoundError:
    psycopg_stub = types.ModuleType("psycopg")
    rows_stub = types.ModuleType("psycopg.rows")
    rows_stub.dict_row = lambda cursor: dict
    psycopg_stub.rows = rows_stub
    psycopg_stub.connect = lambda *args, **kwargs: (_ for _ in ()).throw(
        RuntimeError("test_jobs: a real connection must never be opened")
    )
    sys.modules.setdefault("psycopg", psycopg_stub)
    sys.modules.setdefault("psycopg.rows", rows_stub)

import jobs  # noqa: E402


class _NonRetryable(RuntimeError):
    retryable = False


class _Retryable(RuntimeError):
    retryable = True


class FakeDB:
    """Records SQL and replays queued responses."""

    def __init__(self):
        self.executed = []
        self.rows = []
        self.rowcount = 0

    def execute(self, ws, sql, params=()):
        self.executed.append((sql, params))
        return self.rowcount

    def query(self, ws, sql, params=()):
        self.executed.append((sql, params))
        return self.rows


class Cursor:
    def __init__(self, db):
        self.db = db
        self._one = None

    def execute(self, sql, params=()):
        self.db.executed.append((sql, params))
        if "select 1 from jobs" in " ".join(sql.split()).lower():
            self._one = {"exists": 1}          # a chain already exists
        else:
            self._one = {"id": "11111111-1111-4111-8111-111111111111"}

    def fetchone(self):
        return self._one


@contextmanager
def fake_tx(ws):
    db = FakeDB()
    yield Cursor(db)
    fake_tx.executed = db.executed


class RetryPolicyTests(unittest.TestCase):
    def test_non_retryable_handler_error_is_terminal(self):
        db = FakeDB()
        with mock.patch.object(jobs, "execute", db.execute), mock.patch.object(jobs, "query", db.query):
            jobs._record_failure({"id": "x", "kind": "render", "attempts": 0},
                                 _NonRetryable("bad content"), 0.0)
        (_, params) = db.executed[-1]
        self.assertEqual(params[0], "failed")          # terminal status
        self.assertEqual(params[1], 0)                 # no backoff delay

    def test_retryable_handler_error_requeues_with_backoff(self):
        db = FakeDB()
        with mock.patch.object(jobs, "execute", db.execute), mock.patch.object(jobs, "query", db.query):
            jobs._record_failure({"id": "x", "kind": "render", "attempts": 0},
                                 _Retryable("tts outage"), 0.0)
        (_, params) = db.executed[-1]
        self.assertEqual(params[0], "queued")
        self.assertGreater(params[1], 0)

    def test_plain_exception_keeps_the_old_retry_behaviour(self):
        db = FakeDB()
        with mock.patch.object(jobs, "execute", db.execute), mock.patch.object(jobs, "query", db.query):
            jobs._record_failure({"id": "x", "kind": "noop", "attempts": 0}, RuntimeError("boom"), 0.0)
        (_, params) = db.executed[-1]
        self.assertEqual(params[0], "queued")

    def test_attempt_cap_is_terminal_even_for_retryable_errors(self):
        db = FakeDB()
        with mock.patch.object(jobs, "execute", db.execute), mock.patch.object(jobs, "query", db.query):
            jobs._record_failure({"id": "x", "kind": "render", "attempts": jobs.MAX_ATTEMPTS - 1},
                                 _Retryable("last try"), 0.0)
        (_, params) = db.executed[-1]
        self.assertEqual(params[0], "failed")


class EnqueueTests(unittest.TestCase):
    def test_payload_size_cap(self):
        with self.assertRaises(ValueError):
            jobs.enqueue("noop", {"blob": "x" * (jobs.MAX_PAYLOAD_CHARS + 1)})

    def test_enqueue_if_absent_returns_none_when_a_chain_exists(self):
        with mock.patch.object(jobs, "tx", fake_tx):
            result = jobs.enqueue_if_absent("maintenance", {"reason": "test"})
        self.assertIsNone(result)
        statements = " ".join(sql for sql, _ in fake_tx.executed)
        self.assertIn("pg_advisory_xact_lock", statements)
        self.assertIn("select 1 from jobs", " ".join(statements.split()).lower())

    def test_enqueue_if_absent_inserts_when_the_chain_is_missing(self):
        class EmptyCursor(Cursor):
            def execute(self, sql, params=()):
                self.db.executed.append((sql, params))
                self._one = None if "select 1 from jobs" in " ".join(sql.split()).lower() else {
                    "id": "22222222-2222-4222-8222-222222222222"
                }
                if "insert into jobs" in " ".join(sql.split()).lower():
                    self._one = {"id": "22222222-2222-4222-8222-222222222222"}

        @contextmanager
        def empty_tx(ws):
            db = FakeDB()
            yield EmptyCursor(db)
            empty_tx.executed = db.executed

        with mock.patch.object(jobs, "tx", empty_tx):
            result = jobs.enqueue_if_absent("maintenance", {"reason": "test"})
        self.assertEqual(result, "22222222-2222-4222-8222-222222222222")

    def test_prune_marks_only_extra_queued_rows(self):
        db = FakeDB()
        db.rows = [{"id": "keep"}, {"id": "drop-1"}, {"id": "drop-2"}]
        with mock.patch.object(jobs, "query", db.query), mock.patch.object(jobs, "execute", db.execute):
            pruned = jobs.prune_duplicate_chains(("maintenance",))
        self.assertEqual(pruned.get("maintenance"), db.rowcount)
        (sql, params) = db.executed[-1]
        self.assertIn("update jobs", " ".join(sql.split()).lower())
        self.assertEqual(params[1], ["drop-1", "drop-2"])


class WorkerStatusTests(unittest.TestCase):
    def test_worker_status_reports_counts_and_never_raises(self):
        db = FakeDB()
        db.rows = [{"queued": 2, "running": 1, "stale_running": 0}]
        with mock.patch.object(jobs, "query", db.query):
            status = jobs.worker_status()
        self.assertIn("alive", status)
        self.assertEqual(status["queued"], 2)

    def test_worker_status_survives_db_failure(self):
        def boom(*args, **kwargs):
            raise RuntimeError("db down")
        with mock.patch.object(jobs, "query", boom):
            status = jobs.worker_status()
        self.assertIsNone(status["queued"])


if __name__ == "__main__":
    unittest.main()
