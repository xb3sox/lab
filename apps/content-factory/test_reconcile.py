"""Hermetic unit tests for reconcile.py (stdlib ``unittest``, no Postgres, no network).

Run from the app directory::

    python -m unittest test_reconcile -v

The host python does not have psycopg installed (the app installs it in the container), and these
tests never connect anyway, so a tiny ``psycopg`` stub is registered in ``sys.modules`` before
``db`` is imported. ``db.query`` / ``db.execute`` - and the module-local bindings that
``reconcile`` and ``publisher`` created with ``from db import ...`` - are replaced with a
SQL-routing fake, ``publisher.get_publisher`` with a fake adapter, and ``reconcile._utcnow`` with
a fake clock. ``urllib.request.urlopen`` is replaced with a guard that fails the test if anything
tries to reach the network.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import sys
import types
import unittest
import urllib.request
from contextlib import contextmanager
from unittest import mock

# --- hermetic import: db.py imports psycopg, which is not installed on the host python -------
try:  # pragma: no cover - depends on the interpreter, not on the test logic
    import psycopg  # noqa: F401
    from psycopg import rows as _psycopg_rows  # noqa: F401
except ImportError:  # pragma: no cover
    psycopg = types.ModuleType("psycopg")
    psycopg.Connection = object
    psycopg.Cursor = object
    _psycopg_rows = types.ModuleType("psycopg.rows")
    _psycopg_rows.dict_row = object
    psycopg.rows = _psycopg_rows
    sys.modules["psycopg"] = psycopg
    sys.modules["psycopg.rows"] = _psycopg_rows

import db  # noqa: E402  (must come after the psycopg stub)
import jobs  # noqa: E402
import publisher  # noqa: E402
import reconcile  # noqa: E402

WS = db.WS
PUB_ID = "11111111-1111-4111-8111-111111111111"
PUB_ID_2 = "11111111-1111-4111-8111-222222222222"
CVID = "22222222-2222-4222-8222-222222222222"
PROVIDER = "buf-post-1"
PROVIDER_2 = "buf-post-2"
DRYRUN_ID = "dryrun:0d1f0d1f-aaaa-4bbb-8ccc-123456789abc"
TOKEN = "test-token-do-not-log-0123456789"

#: Captured at import time: importing reconcile.py must not register a job kind.
RECONCILE_HANDLER_AT_IMPORT = jobs._handler("reconcile")

_UNSET = object()


# --------------------------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------------------------


class FakeDB:
    """SQL-routing stand-in for ``db.query`` / ``db.execute``.

    Routes on the exact statement constants, so the test never depends on call order and a
    statement this module does not know is a test failure rather than a silent empty result.
    """

    def __init__(self, candidates=(), dryrun_count=0, readback=None, summary=None,
                 stale_changed=0, count_error=None, execute_errors=None):
        self.candidates = [dict(row) for row in candidates]
        self.dryrun_count = dryrun_count
        # provider_id -> publication row that publisher.published_transition's lookup returns
        self.readback = {key: dict(value) for key, value in (readback or {}).items()}
        self.summary = dict(summary or {})
        self.stale_changed = stale_changed
        self.count_error = count_error
        self.execute_errors = dict(execute_errors or {})
        self.queries = []     # (ws, sql, params)
        self.executes = []    # (ws, sql, params)
        self.stale_params = None

    # -- db surface ---------------------------------------------------------------------
    def query(self, ws, sql, params=()):
        self.queries.append((ws, sql, tuple(params)))
        if sql == reconcile.SELECT_PROCESSING_SQL:
            return [dict(row) for row in self.candidates]
        if sql == reconcile.COUNT_DRYRUN_SQL:
            if self.count_error is not None:
                raise self.count_error
            return [{"n": self.dryrun_count}]
        if sql == reconcile.SUMMARY_SQL:
            return [dict(self.summary)]
        if sql == publisher.READBACK_LOOKUP_SQL:
            row = self.readback.get(params[1])
            return [dict(row)] if row is not None else []
        raise AssertionError(f"unexpected query in a reconcile test: {sql.strip()[:80]!r}")

    def execute(self, ws, sql, params=()):
        self.executes.append((ws, sql, tuple(params)))
        if sql in self.execute_errors:
            raise self.execute_errors[sql]
        if sql == reconcile.STALE_SQL:
            self.stale_params = tuple(params)
            return self.stale_changed
        return 1

    # -- assertion helpers --------------------------------------------------------------
    def queries_for(self, sql):
        return [entry for entry in self.queries if entry[1] == sql]

    def executes_for(self, sql):
        return [entry for entry in self.executes if entry[1] == sql]

    def all_statements(self):
        return self.queries + self.executes


class FakeAdapter:
    """Publisher stand-in: answers get_status per provider id; create_post is a hard failure."""

    def __init__(self, status="processing", statuses=None, errors=None, error=None):
        self.status = status
        self.statuses = dict(statuses or {})
        self.errors = dict(errors or {})
        self.error = error
        self.calls = []

    def create_post(self, payload):  # noqa: ARG002 - reconciliation must never post
        raise AssertionError("reconcile must never call create_post (no blind re-upload)")

    def get_status(self, provider_id):
        self.calls.append(provider_id)
        error = self.errors.get(provider_id, self.error)
        if error is not None:
            raise error
        return self.statuses.get(provider_id, self.status)


class FakeClock:
    def __init__(self, now=_UNSET):
        self.now = (
            dt.datetime(2026, 11, 16, 12, 0, tzinfo=dt.timezone.utc)
            if now is _UNSET else now
        )

    def __call__(self):
        return self.now


def publication_row(publication_id=PUB_ID, provider_id=PROVIDER, state="processing",
                    **overrides):
    row = {
        "id": publication_id,
        "provider_id": provider_id,
        "state": state,
        "updated_at": dt.datetime(2026, 11, 16, 10, 0, tzinfo=dt.timezone.utc),
    }
    row.update(overrides)
    return row


def readback_row(publication_id=PUB_ID, provider_id=PROVIDER, state="processing"):
    return {"id": publication_id, "provider_id": provider_id, "state": state}


@contextmanager
def env(**values):
    """Temporarily set (or remove, with None) environment variables."""
    saved = {key: os.environ.get(key) for key in values}
    try:
        for key, value in values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def install_fake_db(fake):
    """Patch db.* and the module-local bindings in reconcile/publisher; return a restore fn."""
    originals = []
    for module in (db, reconcile, publisher):
        for name in ("query", "execute"):
            originals.append((module, name, getattr(module, name)))
            setattr(module, name, getattr(fake, name))

    def restore():
        for module, name, value in originals:
            setattr(module, name, value)

    return restore


# --------------------------------------------------------------------------------------------
# Shared test case
# --------------------------------------------------------------------------------------------


class ReconcileTestCase(unittest.TestCase):
    """Fake DB + fake clock + no-network guard for every test."""

    def setUp(self):
        self.fake_db = FakeDB()
        self._restore_db = install_fake_db(self.fake_db)
        self.addCleanup(self._restore_db)

        # Quiet the reconcile summary line for the duration of one test only (never mutate a
        # sibling module's logger at import: test_publisher asserts on captured records).
        previous_level = reconcile.log.level
        reconcile.log.setLevel(logging.CRITICAL)
        self.addCleanup(reconcile.log.setLevel, previous_level)

        self.clock = FakeClock()
        original_clock = reconcile._utcnow
        reconcile._utcnow = self.clock
        self.addCleanup(setattr, reconcile, "_utcnow", original_clock)

        self._original_urlopen = urllib.request.urlopen
        self.network_calls = []

        def no_network(request, timeout=None, **kwargs):
            self.network_calls.append(request)
            raise AssertionError("network access attempted in a unit test")

        urllib.request.urlopen = no_network
        self.addCleanup(setattr, urllib.request, "urlopen", self._original_urlopen)

        # No ambient credentials must leak into a test.
        saved = {key: os.environ.get(key) for key in (publisher.BUFFER_TOKEN_ENV,)}
        for key in saved:
            os.environ.pop(key, None)

        def restore_env():
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

        self.addCleanup(restore_env)

    def use_adapter(self, adapter):
        original = publisher.get_publisher
        publisher.get_publisher = lambda: adapter
        self.addCleanup(setattr, publisher, "get_publisher", original)

    def patch(self, target, name, value):
        """Replace one attribute for this test only and always restore the original."""
        original = getattr(target, name)
        setattr(target, name, value)
        self.addCleanup(setattr, target, name, original)

    def assertNoNetwork(self):
        self.assertEqual(self.network_calls, [], "a unit test attempted network access")

    def assertWorkspaceScoped(self, statements):
        self.assertTrue(statements, "expected at least one statement")
        for ws, sql, params in statements:
            self.assertEqual(ws, WS)
            self.assertIn("workspace_id", sql.lower())
            self.assertIn(WS, params)


# --------------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------------


class HelperTests(unittest.TestCase):
    def test_dryrun_prefix_is_recognised_case_insensitively(self):
        for value in (DRYRUN_ID, DRYRUN_ID.upper(), f"  {DRYRUN_ID}  ", "dryrun:"):
            with self.subTest(value=value):
                self.assertTrue(reconcile.is_dryrun_provider(value))

    def test_real_and_empty_provider_ids_are_not_dryrun(self):
        for value in (PROVIDER, "x-dryrun:y", "", None, 0):
            with self.subTest(value=value):
                self.assertFalse(reconcile.is_dryrun_provider(value))

    def test_limit_validation(self):
        self.assertEqual(reconcile._limit(5), 5)
        self.assertEqual(reconcile._limit(0), 0)
        self.assertEqual(reconcile._limit("7"), 7)
        self.assertEqual(reconcile._limit(10 ** 6), reconcile.MAX_LIMIT)
        for bad in (-1, True, False, "nope", None, 3.5):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    reconcile._limit(bad)

    def test_hours_validation(self):
        self.assertEqual(reconcile._hours(24), 24)
        self.assertEqual(reconcile._hours(10 ** 6), reconcile.MAX_STALE_HOURS)
        for bad in (0, -1, True, "nope", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    reconcile._hours(bad)

    def test_describe_is_single_line_and_bounded(self):
        text = reconcile._describe(RuntimeError("boom\nsecond line"))
        self.assertEqual(text, "RuntimeError: boom second line")
        long_text = reconcile._describe(RuntimeError("x" * 5000))
        self.assertEqual(len(long_text), reconcile.ERROR_CHARS)

    def test_describe_scrubs_the_buffer_token(self):
        with env(**{publisher.BUFFER_TOKEN_ENV: TOKEN}):
            text = reconcile._describe(RuntimeError(f"auth failed for {TOKEN}"))
        self.assertNotIn(TOKEN, text)
        self.assertIn("***", text)

    def test_describe_scrubs_dsn_credentials(self):
        text = reconcile._describe(
            RuntimeError("connect postgresql://lab:hunter2@postgres:5432/factory failed")
        )
        self.assertNotIn("hunter2", text)
        self.assertIn("***@", text)

    def test_describe_of_a_plain_string_is_normalised(self):
        self.assertEqual(reconcile._describe("  a \n b  "), "a b")


# --------------------------------------------------------------------------------------------
# reconcile_processing: SQL guards
# --------------------------------------------------------------------------------------------


class ProcessingQueryTests(ReconcileTestCase):
    def test_candidate_query_is_workspace_scoped_ordered_and_excludes_dryrun(self):
        adapter = FakeAdapter()
        self.use_adapter(adapter)
        reconcile.reconcile_processing()

        statements = self.fake_db.queries_for(reconcile.SELECT_PROCESSING_SQL)
        self.assertEqual(len(statements), 1)
        ws, sql, params = statements[0]
        self.assertEqual(ws, WS)
        self.assertIn("workspace_id = %s::uuid", sql)
        self.assertIn("p.state = 'processing'", sql)
        self.assertIn("p.provider_id IS NOT NULL", sql)
        self.assertIn("p.provider_id <> ''", sql)
        self.assertIn("lower(p.provider_id) NOT LIKE %s", sql)   # dryrun skip in SQL
        self.assertIn("ORDER BY p.updated_at ASC, p.id ASC", sql)  # oldest first, stable
        self.assertIn("LIMIT %s::integer", sql)
        self.assertEqual(params, (WS, reconcile.DRYRUN_LIKE, reconcile.DEFAULT_LIMIT))
        self.assertEqual(sql.count("workspace_id = %s::uuid"), 1)
        self.assertEqual(adapter.calls, [])
        self.assertWorkspaceScoped(self.fake_db.all_statements())

    def test_dryrun_count_uses_the_same_predicate(self):
        self.use_adapter(FakeAdapter())
        reconcile.reconcile_processing()
        statements = self.fake_db.queries_for(reconcile.COUNT_DRYRUN_SQL)
        self.assertEqual(len(statements), 1)
        ws, sql, params = statements[0]
        self.assertEqual(ws, WS)
        self.assertIn("state = 'processing'", sql)
        self.assertIn("lower(provider_id) LIKE %s", sql)
        self.assertEqual(params, (WS, reconcile.DRYRUN_LIKE))

    def test_limit_is_passed_through_and_clamped(self):
        self.use_adapter(FakeAdapter())
        reconcile.reconcile_processing(limit=7)
        self.assertEqual(self.fake_db.queries[0][2][2], 7)

        self.fake_db.queries.clear()
        reconcile.reconcile_processing(limit=10 ** 6)
        self.assertEqual(self.fake_db.queries[0][2][2], reconcile.MAX_LIMIT)

    def test_limit_zero_does_no_candidate_work(self):
        self.use_adapter(FakeAdapter())
        counts = reconcile.reconcile_processing(limit=0)
        self.assertEqual(self.fake_db.queries_for(reconcile.SELECT_PROCESSING_SQL), [])
        self.assertEqual(counts, {"checked": 0, "confirmed": 0, "failed": 0, "unknown": 0,
                                  "dryrun": 0, "retry_later": 0})

    def test_invalid_limit_raises_before_any_query(self):
        with self.assertRaises(ValueError):
            reconcile.reconcile_processing(limit=-1)
        self.assertEqual(self.fake_db.queries, [])


# --------------------------------------------------------------------------------------------
# reconcile_processing: dry-run rows
# --------------------------------------------------------------------------------------------


class DryRunTests(ReconcileTestCase):
    def test_dryrun_rows_are_never_asked_of_the_adapter(self):
        adapter = FakeAdapter(status="published")
        self.use_adapter(adapter)
        # Feed a dry-run row through the candidate list as if the SQL filter had missed it.
        self.fake_db.candidates = [publication_row(provider_id=DRYRUN_ID)]
        counts = reconcile.reconcile_processing()

        self.assertEqual(adapter.calls, [], "a dry-run provider id reached the adapter")
        self.assertEqual(self.fake_db.executes, [], "a dry-run row was transitioned")
        self.assertEqual(counts["checked"], 0, "dry-run rows must not count as checked")
        self.assertEqual(counts["confirmed"], 0)

    def test_dryrun_backlog_is_counted_separately(self):
        adapter = FakeAdapter()
        self.use_adapter(adapter)
        self.fake_db.dryrun_count = 4
        counts = reconcile.reconcile_processing()
        self.assertEqual(counts["dryrun"], 4)
        self.assertEqual(counts["checked"], 0)
        self.assertEqual(adapter.calls, [])

    def test_defensive_skip_still_counts_when_the_count_query_fails(self):
        self.use_adapter(FakeAdapter(status="published"))
        self.fake_db.candidates = [publication_row(provider_id=DRYRUN_ID)]
        self.fake_db.count_error = RuntimeError("count unavailable")
        counts = reconcile.reconcile_processing()
        self.assertEqual(counts["dryrun"], 1)
        self.assertEqual(counts["checked"], 0)

    def test_count_failure_does_not_hide_live_results(self):
        self.use_adapter(FakeAdapter(status="published"))
        self.fake_db.candidates = [publication_row()]
        self.fake_db.readback = {PROVIDER: readback_row()}
        self.fake_db.count_error = RuntimeError("count unavailable")
        counts = reconcile.reconcile_processing()
        self.assertEqual(counts["confirmed"], 1)
        self.assertEqual(counts["dryrun"], 0)


# --------------------------------------------------------------------------------------------
# reconcile_processing: status mapping
# --------------------------------------------------------------------------------------------


class StatusMappingTests(ReconcileTestCase):
    def test_postiz_readback_bypasses_buffer(self):
        with mock.patch.object(reconcile.postiz, "get_status", return_value="published") as read:
            adapter, counts = self.run_one("failed", provider_id="postiz:post1")
        self.assertEqual(adapter.calls, [])
        self.assertEqual(counts["confirmed"], 1)
        read.assert_called_once_with("post1", publication_row()["updated_at"])

    def run_one(self, status, readback_state="processing", provider_id=PROVIDER,
                publication_id=PUB_ID):
        adapter = FakeAdapter(status=status)
        self.use_adapter(adapter)
        self.fake_db.candidates = [publication_row(
            publication_id=publication_id, provider_id=provider_id)]
        self.fake_db.readback = {
            provider_id: readback_row(publication_id=publication_id,
                                      provider_id=provider_id, state=readback_state)}
        counts = reconcile.reconcile_processing()
        return adapter, counts

    def test_published_confirms_the_publication(self):
        adapter, counts = self.run_one("published")
        self.assertEqual(adapter.calls, [PROVIDER])
        self.assertEqual(counts, {"checked": 1, "confirmed": 1, "failed": 0, "unknown": 0,
                                  "dryrun": 0, "retry_later": 0})
        statements = self.fake_db.executes_for(publisher.READBACK_CONFIRM_SQL)
        self.assertEqual(len(statements), 1)
        self.assertEqual(statements[0][2], (None, WS, PUB_ID))

    def test_published_aliases_all_confirm(self):
        for status in ("published", "sent", "confirmed", "PUBLISHED"):
            with self.subTest(status=status):
                self.fake_db = FakeDB()
                self._restore_db()
                self._restore_db = install_fake_db(self.fake_db)
                _, counts = self.run_one(status)
                self.assertEqual(counts["confirmed"], 1, status)

    def test_failed_status_fails_the_publication(self):
        _, counts = self.run_one("failed")
        self.assertEqual(counts["failed"], 1)
        self.assertEqual(len(self.fake_db.executes_for(publisher.READBACK_FAIL_SQL)), 1)

    def test_error_alias_fails_the_publication(self):
        _, counts = self.run_one("error")
        self.assertEqual(counts["failed"], 1)

    def test_unrecognised_status_word_becomes_unknown(self):
        _, counts = self.run_one("quantum")
        self.assertEqual(counts["unknown"], 1)
        self.assertEqual(len(self.fake_db.executes_for(publisher.READBACK_UNKNOWN_SQL)), 1)

    def test_still_processing_changes_nothing(self):
        for status in ("processing", "pending", "scheduled", "queued", "sending"):
            with self.subTest(status=status):
                self.fake_db = FakeDB()
                self._restore_db()
                self._restore_db = install_fake_db(self.fake_db)
                adapter, counts = self.run_one(status)
                self.assertEqual(adapter.calls, [PROVIDER])
                self.assertEqual(counts["checked"], 1)
                self.assertEqual(self.fake_db.executes, [])
                self.assertEqual(
                    [counts[key] for key in ("confirmed", "failed", "unknown", "retry_later")],
                    [0, 0, 0, 0],
                )

    def test_conflicting_readback_on_a_confirmed_row_counts_confirmed_without_a_write(self):
        _, counts = self.run_one("published", readback_state="confirmed")
        self.assertEqual(counts["confirmed"], 1)
        self.assertEqual(self.fake_db.executes, [])

    def test_conflicting_readback_on_a_failed_row_becomes_unknown(self):
        _, counts = self.run_one("published", readback_state="failed")
        self.assertEqual(counts["unknown"], 1)
        self.assertEqual(len(self.fake_db.executes_for(publisher.READBACK_UNKNOWN_SQL)), 1)

    def test_each_candidate_is_read_once_and_counted(self):
        adapter = FakeAdapter(status="processing")
        self.use_adapter(adapter)
        self.fake_db.candidates = [
            publication_row(publication_id=PUB_ID, provider_id=PROVIDER),
            publication_row(publication_id=PUB_ID_2, provider_id=PROVIDER_2),
        ]
        self.fake_db.readback = {
            PROVIDER: readback_row(publication_id=PUB_ID, provider_id=PROVIDER),
            PROVIDER_2: readback_row(publication_id=PUB_ID_2, provider_id=PROVIDER_2),
        }
        counts = reconcile.reconcile_processing()
        self.assertEqual(sorted(adapter.calls), sorted([PROVIDER, PROVIDER_2]))
        self.assertEqual(counts["checked"], 2)
        self.assertWorkspaceScoped(self.fake_db.all_statements())
        self.assertNoNetwork()


# --------------------------------------------------------------------------------------------
# reconcile_processing: error paths
# --------------------------------------------------------------------------------------------


class ReadErrorTests(ReconcileTestCase):
    def run_error(self, error):
        adapter = FakeAdapter(error=error)
        self.use_adapter(adapter)
        self.fake_db.candidates = [publication_row()]
        self.fake_db.readback = {PROVIDER: readback_row()}
        return reconcile.reconcile_processing()

    def test_retryable_publish_error_leaves_the_row_processing(self):
        counts = self.run_error(publisher.PublishError("rate limited", retryable=True))
        self.assertEqual(counts["retry_later"], 1)
        self.assertEqual(counts["unknown"], 0)
        self.assertEqual(counts["checked"], 1)
        self.assertEqual(self.fake_db.executes, [], "a retryable read must not write a state")

    def test_permanent_config_error_is_also_retried_later(self):
        # Missing/blank BUFFER_TOKEN: the read cannot be answered now, but the publication is
        # not lost. It stays processing; reconcile_stale bounds how long.
        counts = self.run_error(publisher.PublishError("BUFFER_TOKEN is not set", retryable=False))
        self.assertEqual(counts["retry_later"], 1)
        self.assertEqual(counts["unknown"], 0)
        self.assertEqual(self.fake_db.executes, [])

    def test_unknown_publish_error_marks_unknown_with_last_error(self):
        counts = self.run_error(publisher.PublishError("provider answer garbled", unknown=True))
        self.assertEqual(counts["unknown"], 1)
        self.assertEqual(counts["retry_later"], 0)
        statements = self.fake_db.executes_for(reconcile.MARK_UNKNOWN_SQL)
        self.assertEqual(len(statements), 1)
        reason, ws, publication_id = statements[0][2]
        self.assertIn("provider answer garbled", reason)
        self.assertEqual(ws, WS)
        self.assertEqual(publication_id, PUB_ID)

    def test_unexpected_adapter_exception_marks_unknown(self):
        counts = self.run_error(RuntimeError("adapter exploded"))
        self.assertEqual(counts["unknown"], 1)
        statements = self.fake_db.executes_for(reconcile.MARK_UNKNOWN_SQL)
        self.assertEqual(len(statements), 1)
        self.assertIn("RuntimeError", statements[0][2][0])

    def test_unusable_provider_id_marks_unknown_without_an_adapter_call(self):
        adapter = FakeAdapter(status="published")
        self.use_adapter(adapter)
        self.fake_db.candidates = [
            publication_row(provider_id="p" * (reconcile.MAX_PROVIDER_ID_CHARS + 1))]
        counts = reconcile.reconcile_processing()
        self.assertEqual(adapter.calls, [])
        self.assertEqual(counts["checked"], 1)
        self.assertEqual(counts["unknown"], 1)
        self.assertEqual(len(self.fake_db.executes_for(reconcile.MARK_UNKNOWN_SQL)), 1)

    def test_missing_readback_row_marks_unknown_instead_of_guessing(self):
        adapter = FakeAdapter(status="published")
        self.use_adapter(adapter)
        self.fake_db.candidates = [publication_row()]
        # readback map intentionally empty: published_transition returns None
        counts = reconcile.reconcile_processing()
        self.assertEqual(counts["unknown"], 1)
        self.assertEqual(len(self.fake_db.executes_for(reconcile.MARK_UNKNOWN_SQL)), 1)

    def test_readback_write_failure_is_counted_as_retry_later(self):
        adapter = FakeAdapter(status="published")
        self.use_adapter(adapter)
        self.fake_db.candidates = [publication_row()]
        self.fake_db.readback = {PROVIDER: readback_row()}
        self.fake_db.execute_errors = {
            publisher.READBACK_CONFIRM_SQL: RuntimeError("db hiccup")}
        counts = reconcile.reconcile_processing()
        self.assertEqual(counts["retry_later"], 1)
        self.assertEqual(counts["confirmed"], 0)

    def test_adapter_selection_failure_leaves_every_candidate_for_later(self):
        def broken_selection():
            raise RuntimeError("no adapter")

        self.patch(publisher, "get_publisher", broken_selection)
        self.fake_db.candidates = [publication_row(), publication_row(publication_id=PUB_ID_2)]
        counts = reconcile.reconcile_processing()
        self.assertEqual(counts["retry_later"], 2)
        self.assertEqual(counts["checked"], 0)
        self.assertEqual(self.fake_db.executes, [])

    def test_no_create_post_is_ever_called(self):
        # FakeAdapter.create_post raises; a published status exercises the whole path.
        adapter = FakeAdapter(status="published")
        self.use_adapter(adapter)
        self.fake_db.candidates = [publication_row()]
        self.fake_db.readback = {PROVIDER: readback_row()}
        reconcile.reconcile_processing()
        self.assertEqual(adapter.calls, [PROVIDER])
        self.assertNoNetwork()


# --------------------------------------------------------------------------------------------
# reconcile_stale
# --------------------------------------------------------------------------------------------


class StaleSweepTests(ReconcileTestCase):
    def test_cutoff_is_computed_from_the_fake_clock(self):
        self.fake_db.stale_changed = 3
        changed = reconcile.reconcile_stale()
        self.assertEqual(changed, 3)
        expected = dt.datetime(2026, 11, 15, 12, 0, tzinfo=dt.timezone.utc)  # 24 h back
        self.assertEqual(self.fake_db.stale_params,
                         (WS, expected, reconcile.DRYRUN_LIKE, reconcile.DEFAULT_LIMIT,
                          "no provider confirmation within 24h", WS))

    def test_stale_sql_guards(self):
        reconcile.reconcile_stale(limit=5, hours=48)
        sql = [entry for entry in self.fake_db.executes if entry[1] == reconcile.STALE_SQL][0][1]
        self.assertIn("workspace_id = %s::uuid", sql)
        self.assertIn("p.state = 'processing'", sql)
        self.assertIn("p.updated_at < %s::timestamptz", sql)
        self.assertIn("lower(p.provider_id) NOT LIKE %s", sql)  # never stale a dry-run row
        self.assertIn("ORDER BY p.updated_at ASC", sql)
        self.assertIn("LIMIT %s::integer", sql)
        self.assertIn("FOR UPDATE SKIP LOCKED", sql)            # overlapping sweeps split work
        # The same predicate guards the sub-select and the UPDATE target.
        self.assertEqual(sql.count("p.state = 'processing'"), 2)
        self.assertEqual(sql.count("workspace_id = %s::uuid"), 2)

    def test_custom_hours_reach_the_cutoff_and_last_error(self):
        self.clock.now = dt.datetime(2026, 11, 16, 12, 0, tzinfo=dt.timezone.utc)
        reconcile.reconcile_stale(hours=6)
        params = self.fake_db.stale_params
        self.assertEqual(params[1], dt.datetime(2026, 11, 16, 6, 0, tzinfo=dt.timezone.utc))
        self.assertEqual(params[4], "no provider confirmation within 6h")

    def test_limit_is_passed_and_zero_limit_does_nothing(self):
        reconcile.reconcile_stale(limit=3)
        self.assertEqual(self.fake_db.stale_params[3], 3)
        self.fake_db.stale_params = None
        self.fake_db.executes.clear()
        self.assertEqual(reconcile.reconcile_stale(limit=0), 0)
        self.assertIsNone(self.fake_db.stale_params)
        self.assertEqual(self.fake_db.executes, [])

    def test_negative_rowcount_is_reported_as_zero(self):
        self.fake_db.stale_changed = -1
        self.assertEqual(reconcile.reconcile_stale(), 0)

    def test_hours_are_clamped(self):
        reconcile.reconcile_stale(hours=10 ** 6)
        self.assertEqual(
            self.fake_db.stale_params[4],
            f"no provider confirmation within {reconcile.MAX_STALE_HOURS}h",
        )

    def test_invalid_arguments_raise_before_any_statement(self):
        with self.assertRaises(ValueError):
            reconcile.reconcile_stale(limit=-1)
        with self.assertRaises(ValueError):
            reconcile.reconcile_stale(hours=0)
        self.assertEqual(self.fake_db.executes, [])

    def test_stale_sweep_never_touches_an_adapter(self):
        def forbidden():
            raise AssertionError("reconcile_stale must not read a provider")

        self.patch(publisher, "get_publisher", forbidden)
        reconcile.reconcile_stale()
        self.assertEqual(self.fake_db.queries, [])


# --------------------------------------------------------------------------------------------
# alert_summary
# --------------------------------------------------------------------------------------------


class AlertSummaryTests(ReconcileTestCase):
    def test_zero_fills_every_state_and_extra_key(self):
        summary = reconcile.alert_summary()
        for state in reconcile.STATES:
            self.assertEqual(summary[state], 0, state)
        self.assertEqual(summary["total"], 0)
        self.assertEqual(summary["processing_dryrun"], 0)
        self.assertEqual(summary["processing_missing_provider"], 0)
        self.assertEqual(summary["processing_stale"], 0)
        self.assertIsNone(summary["oldest_processing_at"])

    def test_reports_the_real_counts_and_iso_timestamp(self):
        oldest = dt.datetime(2026, 11, 16, 9, 30, tzinfo=dt.timezone.utc)
        self.fake_db.summary = {
            "total": 9, "scheduled": 1, "dispatching": 0, "processing": 3,
            "confirmed": 4, "failed": 1, "unknown": 0,
            "processing_dryrun": 2, "processing_missing_provider": 1,
            "processing_stale": 1, "oldest_processing_at": oldest,
        }
        summary = reconcile.alert_summary()
        self.assertEqual(summary["processing"], 3)
        self.assertEqual(summary["confirmed"], 4)
        self.assertEqual(summary["total"], 9)
        self.assertEqual(summary["processing_dryrun"], 2)
        self.assertEqual(summary["processing_stale"], 1)
        self.assertEqual(summary["oldest_processing_at"], oldest.isoformat())

    def test_summary_query_is_workspace_scoped_and_uses_the_same_predicates(self):
        reconcile.alert_summary()
        statements = self.fake_db.queries_for(reconcile.SUMMARY_SQL)
        self.assertEqual(len(statements), 1)
        ws, sql, params = statements[0]
        self.assertEqual(ws, WS)
        self.assertEqual(sql.count("workspace_id = %s::uuid"), 1)
        self.assertIn("lower(coalesce(provider_id, '')) LIKE %s", sql)
        self.assertIn("lower(provider_id) NOT LIKE %s", sql)
        self.assertIn("updated_at < %s::timestamptz", sql)
        expected_cutoff = dt.datetime(2026, 11, 15, 12, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(params, (reconcile.DRYRUN_LIKE, reconcile.DRYRUN_LIKE,
                                  expected_cutoff, WS))

    def test_null_oldest_timestamp_stays_none(self):
        self.fake_db.summary = {"oldest_processing_at": None}
        self.assertIsNone(reconcile.alert_summary()["oldest_processing_at"])


# --------------------------------------------------------------------------------------------
# Optional job wiring
# --------------------------------------------------------------------------------------------


class JobWiringTests(ReconcileTestCase):
    def test_importing_the_module_registers_no_job(self):
        self.assertIsNone(RECONCILE_HANDLER_AT_IMPORT)

    def test_register_job_binds_the_handler_idempotently(self):
        previous = jobs._HANDLERS.get(reconcile.RECONCILE_JOB_KIND)

        def restore():
            if previous is None:
                jobs._HANDLERS.pop(reconcile.RECONCILE_JOB_KIND, None)
            else:
                jobs._HANDLERS[reconcile.RECONCILE_JOB_KIND] = previous

        self.addCleanup(restore)
        self.assertIsNone(reconcile.register_job())
        self.assertIs(jobs._handler(reconcile.RECONCILE_JOB_KIND), reconcile.reconcile_job)
        reconcile.register_job()
        self.assertIs(jobs._handler(reconcile.RECONCILE_JOB_KIND), reconcile.reconcile_job)

    def install_jobs_enqueue(self):
        calls = []

        def fake_enqueue(kind, payload, run_after=None):
            calls.append({"kind": kind, "payload": payload, "run_after": run_after})
            return "job-id"

        self.patch(jobs, "enqueue", fake_enqueue)
        return calls

    def test_reconcile_job_runs_both_sweeps_and_rearms_in_five_minutes(self):
        counts = {"checked": 2, "confirmed": 1, "failed": 0, "unknown": 0,
                  "dryrun": 3, "retry_later": 1}
        self.patch(reconcile, "reconcile_processing", lambda: counts)
        self.patch(reconcile, "reconcile_stale", lambda: 4)
        calls = self.install_jobs_enqueue()

        result = reconcile.reconcile_job({"reason": "test"})

        self.assertEqual(result["counts"], counts)
        self.assertEqual(result["stale"], 4)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["kind"], "reconcile")
        self.assertEqual(calls[0]["payload"], {})
        expected = (self.clock.now
                    + dt.timedelta(minutes=reconcile.RECONCILE_INTERVAL_MINUTES)).isoformat()
        self.assertEqual(calls[0]["run_after"], expected)
        self.assertEqual(result["next_run"], expected)

    def test_reconcile_job_rearms_even_when_both_sweeps_fail(self):
        def boom():
            raise RuntimeError("sweep failed")

        self.patch(reconcile, "reconcile_processing", boom)
        self.patch(reconcile, "reconcile_stale", boom)
        calls = self.install_jobs_enqueue()

        result = reconcile.reconcile_job({})

        self.assertEqual(result["counts"], {})
        self.assertEqual(result["stale"], 0)
        self.assertEqual(len(calls), 1, "the chain must survive a failed sweep")

    def test_reconcile_job_survives_an_enqueue_failure(self):
        def broken_enqueue(kind, payload, run_after=None):
            raise RuntimeError("db down")

        self.patch(jobs, "enqueue", broken_enqueue)
        self.patch(reconcile, "reconcile_processing", lambda: {
            "checked": 0, "confirmed": 0, "failed": 0, "unknown": 0, "dryrun": 0,
            "retry_later": 0})
        result = reconcile.reconcile_job({})
        self.assertEqual(result["stale"], 0)
        self.assertIn("next_run", result)


if __name__ == "__main__":
    unittest.main(verbosity=2)
