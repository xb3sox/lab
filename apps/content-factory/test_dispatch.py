"""Hermetic unit tests for dispatch.py (stdlib ``unittest``, no Postgres, no network).

Run from the app directory::

    python -m unittest test_dispatch -v

The host python does not have psycopg installed (the app installs it in the container), and these
tests never connect anyway, so a tiny ``psycopg`` stub is registered in ``sys.modules`` before
``db`` is imported. The three db helpers (``query`` / ``execute`` / ``tx``) are replaced both in
``db`` and in the module-local bindings ``dispatch`` created with ``from db import ...``. The real
``approval`` and ``jobs`` modules are imported (they are side-effect free at import) and their
``is_valid`` / ``enqueue`` functions are swapped for recording fakes, following the
``test_publisher.py`` pattern.
"""

from __future__ import annotations

import logging
import sys
import types
import unittest
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from uuid import UUID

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

import approval  # noqa: E402  (must come after the psycopg stub)
import db  # noqa: E402
import dispatch  # noqa: E402
import jobs  # noqa: E402

WS = db.WS
PUB_ID = "11111111-1111-4111-8111-111111111111"
PUB_ID_2 = "11111111-1111-4111-8111-111111111112"
CVID = "22222222-2222-4222-8222-222222222222"
CVID_2 = "22222222-2222-4222-8222-222222222223"
APPROVAL_ID = "33333333-3333-4333-8333-333333333333"
APPROVAL_ID_2 = "33333333-3333-4333-8333-333333333334"
SNAPSHOT = "a" * 64
_DEFAULT = object()


# --------------------------------------------------------------------------------------------
# Fake DB: routes each exact SQL constant to a scripted result queue
# --------------------------------------------------------------------------------------------


class FakeCursor:
    def __init__(self, fake: "FakeDB"):
        self._fake = fake
        self._row = None

    def execute(self, sql, params=()):
        self._fake.tx_statements.append((self._fake.tx_ws, sql, tuple(params)))
        queue = self._fake.tx_rows.get(sql)
        self._row = queue.pop(0) if queue else None

    def fetchone(self):
        return self._row


class FakeDB:
    """Scripted stand-in for the three db helpers.

    ``tx_rows[sql]`` is consumed by the transaction cursor's ``fetchone()`` in call order;
    ``query_rows[sql]`` holds one result list per ``query()`` call; ``execute_counts[sql]`` holds
    one rowcount per ``execute()`` call (default 1).
    """

    def __init__(self):
        self.tx_rows: dict[str, list] = {}
        self.query_rows: dict[str, list] = {}
        self.execute_counts: dict[str, list] = {}
        self.tx_statements: list[tuple] = []
        self.queries: list[tuple] = []
        self.executes: list[tuple] = []
        self.tx_entries = 0
        self.tx_open = False
        self.tx_ws = None

    # -- scripting helpers -------------------------------------------------------------
    def give_row(self, sql, row):
        self.tx_rows.setdefault(sql, []).append(row)

    def give_rows(self, sql, rows):
        self.query_rows.setdefault(sql, []).append(list(rows))

    def expect_execute(self, sql, count=1):
        self.execute_counts.setdefault(sql, []).append(count)

    # -- db helper doubles -------------------------------------------------------------
    def query(self, ws, sql, params=()):
        self.queries.append((ws, sql, tuple(params)))
        queue = self.query_rows.get(sql)
        if queue:
            return queue.pop(0)
        return []

    def execute(self, ws, sql, params=()):
        self.executes.append((ws, sql, tuple(params)))
        queue = self.execute_counts.get(sql)
        if queue:
            return queue.pop(0)
        return 1

    @contextmanager
    def tx(self, ws):
        self.tx_entries += 1
        self.tx_ws = ws
        self.tx_open = True
        try:
            yield FakeCursor(self)
        finally:
            self.tx_open = False

    # -- assertions helpers ------------------------------------------------------------
    def tx_sql(self):
        return [sql for (_ws, sql, _params) in self.tx_statements]

    def params_for(self, sql):
        return [
            params
            for (_ws, statement, params) in self.tx_statements + self.queries + self.executes
            if statement == sql
        ]

    def all_statements(self):
        return list(self.queries) + list(self.tx_statements) + list(self.executes)


# --------------------------------------------------------------------------------------------
# Fakes for the two collaborator modules
# --------------------------------------------------------------------------------------------


class FakeApproval:
    def __init__(self, valid=True, error=None, fake_db: FakeDB | None = None):
        self.valid = valid
        self.error = error
        self.fake_db = fake_db
        self.calls: list[str] = []
        self.tx_open_at_call: list[bool] = []

    def is_valid(self, approval_id):
        self.calls.append(approval_id)
        self.tx_open_at_call.append(bool(self.fake_db and self.fake_db.tx_open))
        if self.error is not None:
            raise self.error
        return self.valid(approval_id) if callable(self.valid) else self.valid


class FakeJobs:
    def __init__(self, fake_db: FakeDB | None = None):
        self.fake_db = fake_db
        self.calls: list[tuple] = []
        self.tx_open_at_call: list[bool] = []
        self.fail_times = 0
        self.error = RuntimeError("enqueue failed")

    def enqueue(self, kind, payload, run_after=None):
        self.calls.append((kind, payload, run_after))
        self.tx_open_at_call.append(bool(self.fake_db and self.fake_db.tx_open))
        if self.fail_times > 0:
            self.fail_times -= 1
            raise self.error
        return f"job-{len(self.calls)}"


# --------------------------------------------------------------------------------------------
# Install/restore helpers
# --------------------------------------------------------------------------------------------


def patch_attribute(obj, name, value):
    original = getattr(obj, name)
    setattr(obj, name, value)

    def restore():
        setattr(obj, name, original)

    return restore


def install_fake_db(fake: FakeDB):
    """Replace the db helpers in db.py and in the bindings dispatch copied at import."""
    targets = [
        (db, "query", fake.query),
        (db, "execute", fake.execute),
        (db, "tx", fake.tx),
        (dispatch, "query", fake.query),
        (dispatch, "execute", fake.execute),
        (dispatch, "tx", fake.tx),
    ]
    saved = [(module, name, getattr(module, name)) for module, name, _value in targets]
    for module, name, value in targets:
        setattr(module, name, value)

    def restore():
        for module, name, original in saved:
            setattr(module, name, original)

    return restore


# --------------------------------------------------------------------------------------------
# Row factories
# --------------------------------------------------------------------------------------------


def content_row(**overrides):
    row = {"id": CVID, "status": "review", "channel": "youtube"}
    row.update(overrides)
    return row


def approval_row(**overrides):
    row = {
        "id": APPROVAL_ID,
        "status": "approved",
        "snapshot_sha256": SNAPSHOT,
        "expires_at": None,
    }
    row.update(overrides)
    return row


def publication_row(**overrides):
    row = {
        "id": PUB_ID,
        "content_version_id": CVID,
        "approval_id": APPROVAL_ID,
        "channel": "youtube",
        "state": "scheduled",
        "due_at": None,
        "provider_id": None,
        "last_error": None,
    }
    row.update(overrides)
    return row


def candidate(publication_id=PUB_ID, approval_id=APPROVAL_ID):
    return {
        "id": publication_id,
        "approval_id": approval_id,
        "content_version_id": CVID,
    }


# --------------------------------------------------------------------------------------------
# Base test case
# --------------------------------------------------------------------------------------------


class DispatchTestCase(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self._restore_db = install_fake_db(self.db)
        self.addCleanup(self._restore_db)

        self.fake_approval = FakeApproval(fake_db=self.db)
        self.addCleanup(patch_attribute(approval, "is_valid", self.fake_approval.is_valid))

        self.fake_jobs = FakeJobs(fake_db=self.db)
        self.addCleanup(patch_attribute(jobs, "enqueue", self.fake_jobs.enqueue))

        # Keep dispatch's own stderr handler out of the test output (a bare clear() would let
        # logging.lastResort print WARNINGs instead); restore the real handlers afterwards.
        saved_handlers = list(dispatch.log.handlers)
        dispatch.log.handlers[:] = [logging.NullHandler()]

        def restore_handlers():
            dispatch.log.handlers[:] = saved_handlers

        self.addCleanup(restore_handlers)

    # -- helpers -----------------------------------------------------------------------
    def fresh_db(self) -> FakeDB:
        """A brand-new scripted DB, still patched into db.py and dispatch.py."""
        self._restore_db()
        self.db = FakeDB()
        self._restore_db = install_fake_db(self.db)
        self.fake_approval.fake_db = self.db
        self.fake_jobs.fake_db = self.db
        return self.db

    def prepare_create(self, content=None, approval=None, active=None, inserted=_DEFAULT):
        self.db.give_row(dispatch.LOCK_CONTENT_SQL, content_row(**(content or {})))
        self.db.give_row(
            dispatch.SELECT_LATEST_APPROVAL_SQL, approval_row(**(approval or {}))
        )
        self.db.give_row(dispatch.SELECT_ACTIVE_PUBLICATION_SQL, active)
        self.db.give_row(
            dispatch.INSERT_PUBLICATION_SQL,
            {"id": PUB_ID, "state": "scheduled"} if inserted is _DEFAULT else inserted,
        )

    def prepare_candidates(self, *rows):
        self.db.give_rows(dispatch.SELECT_DUE_SQL, list(rows))

    def prepare_claim(self, publication_id=PUB_ID, approval_id=APPROVAL_ID,
                      claimable=True, active_job=False):
        self.db.give_row(
            dispatch.LOCK_DUE_SQL,
            {"id": publication_id, "approval_id": approval_id} if claimable else None,
        )
        if active_job:
            self.db.give_row(dispatch.SELECT_ACTIVE_JOB_SQL, {"exists": 1})

    def assert_no_insert(self):
        self.assertNotIn(dispatch.INSERT_PUBLICATION_SQL, self.db.tx_sql())


# --------------------------------------------------------------------------------------------
# create_publication
# --------------------------------------------------------------------------------------------


class CreatePublicationTests(DispatchTestCase):
    def test_returns_publication_id_and_scheduled_state(self):
        self.prepare_create()
        result = dispatch.create_publication(CVID)
        self.assertEqual(result, {"publication_id": PUB_ID, "state": "scheduled"})
        self.assertEqual(self.fake_approval.calls, [APPROVAL_ID])
        self.assertEqual(self.fake_jobs.calls, [])
        self.assertEqual(self.db.tx_entries, 1)

    def test_insert_stores_approval_snapshot_and_content_channel(self):
        self.prepare_create(content={"channel": "linkedin"})
        dispatch.create_publication(CVID)
        inserts = self.db.params_for(dispatch.INSERT_PUBLICATION_SQL)
        self.assertEqual(inserts, [(WS, CVID, APPROVAL_ID, "linkedin", None, SNAPSHOT)])

    def test_insert_sql_creates_a_scheduled_publication_and_defaults_due_at_to_now(self):
        sql = dispatch.INSERT_PUBLICATION_SQL
        self.assertIn("INSERT INTO publication", sql)
        self.assertIn("'scheduled'", sql)
        self.assertIn("COALESCE(%s::timestamptz, now())", sql)
        self.assertIn("snapshot_sha256", sql)

    def test_default_due_at_is_none_and_the_db_clock_decides(self):
        self.prepare_create()
        dispatch.create_publication(CVID)
        (params,) = self.db.params_for(dispatch.INSERT_PUBLICATION_SQL)
        self.assertIsNone(params[4])

    def test_iso_due_at_is_parsed_and_normalised_to_utc(self):
        self.prepare_create()
        dispatch.create_publication(CVID, "2026-12-01T09:30:00+03:00")
        (params,) = self.db.params_for(dispatch.INSERT_PUBLICATION_SQL)
        self.assertEqual(params[4], datetime(2026, 12, 1, 6, 30, tzinfo=timezone.utc))

    def test_zulu_due_at_is_parsed(self):
        self.prepare_create()
        dispatch.create_publication(CVID, "2026-12-01T06:30:00Z")
        (params,) = self.db.params_for(dispatch.INSERT_PUBLICATION_SQL)
        self.assertEqual(params[4], datetime(2026, 12, 1, 6, 30, tzinfo=timezone.utc))

    def test_naive_datetime_is_assumed_utc(self):
        self.prepare_create()
        dispatch.create_publication(CVID, datetime(2026, 12, 1, 6, 30))
        (params,) = self.db.params_for(dispatch.INSERT_PUBLICATION_SQL)
        self.assertEqual(params[4], datetime(2026, 12, 1, 6, 30, tzinfo=timezone.utc))

    def test_aware_datetime_is_normalised_to_utc(self):
        self.prepare_create()
        due = datetime(2026, 12, 1, 9, 30, tzinfo=timezone(timedelta(hours=3)))
        dispatch.create_publication(CVID, due)
        (params,) = self.db.params_for(dispatch.INSERT_PUBLICATION_SQL)
        self.assertEqual(params[4], datetime(2026, 12, 1, 6, 30, tzinfo=timezone.utc))

    def test_date_becomes_midnight_utc(self):
        self.prepare_create()
        dispatch.create_publication(CVID, date(2026, 12, 1))
        (params,) = self.db.params_for(dispatch.INSERT_PUBLICATION_SQL)
        self.assertEqual(params[4], datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc))

    def test_blank_due_at_means_now(self):
        self.prepare_create()
        dispatch.create_publication(CVID, "   ")
        (params,) = self.db.params_for(dispatch.INSERT_PUBLICATION_SQL)
        self.assertIsNone(params[4])

    def test_bad_due_at_is_refused_before_any_sql(self):
        for bad in ("tomorrow-ish", "2026-13-40T99:99:99Z"):
            with self.subTest(due_at=bad):
                self.fresh_db()
                with self.assertRaises(ValueError):
                    dispatch.create_publication(CVID, bad)
                self.assertEqual(self.db.all_statements(), [])

    def test_non_timestamp_due_at_types_are_refused(self):
        for bad in (True, 1234, 1.5, object()):
            with self.subTest(value=bad):
                self.fresh_db()
                with self.assertRaises(ValueError):
                    dispatch.create_publication(CVID, bad)
                self.assertEqual(self.db.all_statements(), [])

    def test_invalid_content_version_id_raises_value_error_without_sql(self):
        for bad in ("", "   ", "not-a-uuid", None, "12345"):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    dispatch.create_publication(bad)
                self.assertEqual(self.db.all_statements(), [])

    def test_missing_content_version_raises_value_error(self):
        self.db.give_row(dispatch.LOCK_CONTENT_SQL, None)
        with self.assertRaises(ValueError) as ctx:
            dispatch.create_publication(CVID)
        self.assertIn("not found", str(ctx.exception))
        self.assertEqual(self.db.tx_sql(), [dispatch.LOCK_CONTENT_SQL])
        self.assertEqual(self.fake_approval.calls, [])

    def test_content_not_in_review_is_refused(self):
        for status in ("ideation", "producing", "approved", "scheduled", "published", "archived"):
            with self.subTest(status=status):
                self.fresh_db()
                self.db.give_row(dispatch.LOCK_CONTENT_SQL, content_row(status=status))
                with self.assertRaises(ValueError) as ctx:
                    dispatch.create_publication(CVID)
                self.assertIn(status, str(ctx.exception))
                self.assertEqual(self.db.tx_sql(), [dispatch.LOCK_CONTENT_SQL])
                self.assertEqual(self.fake_approval.calls, [])

    def test_content_without_approval_is_refused(self):
        self.db.give_row(dispatch.LOCK_CONTENT_SQL, content_row())
        self.db.give_row(dispatch.SELECT_LATEST_APPROVAL_SQL, None)
        with self.assertRaises(ValueError) as ctx:
            dispatch.create_publication(CVID)
        self.assertIn("no approval", str(ctx.exception))
        self.assert_no_insert()
        self.assertEqual(self.fake_approval.calls, [])

    def test_approval_that_is_no_longer_valid_is_refused(self):
        self.prepare_create()
        self.fake_approval.valid = False
        with self.assertRaises(ValueError) as ctx:
            dispatch.create_publication(CVID)
        self.assertIn("not approved", str(ctx.exception))
        self.assert_no_insert()

    def test_approval_check_that_raises_fails_closed(self):
        self.prepare_create()
        self.fake_approval.error = RuntimeError("approval lookup exploded")
        with self.assertRaises(ValueError) as ctx:
            dispatch.create_publication(CVID)
        self.assertIn("not approved", str(ctx.exception))
        self.assert_no_insert()

    def test_latest_approval_is_the_one_validated_even_if_pending(self):
        self.prepare_create(
            approval={"status": "pending", "snapshot_sha256": "b" * 64}
        )
        self.fake_approval.valid = False
        with self.assertRaises(ValueError):
            dispatch.create_publication(CVID)
        self.assertEqual(self.fake_approval.calls, [APPROVAL_ID])
        self.assert_no_insert()

    def test_approval_id_is_passed_to_is_valid_as_text(self):
        self.prepare_create(approval={"id": UUID(APPROVAL_ID)})
        dispatch.create_publication(CVID)
        self.assertEqual(self.fake_approval.calls, [APPROVAL_ID])

    def test_approval_is_checked_while_the_content_row_lock_is_held(self):
        self.prepare_create()
        dispatch.create_publication(CVID)
        self.assertEqual(self.fake_approval.tx_open_at_call, [True])

    def test_live_publication_blocks_a_second_one(self):
        for state in ("scheduled", "dispatching", "processing", "unknown"):
            with self.subTest(state=state):
                self.fresh_db()
                self.prepare_create(
                    active=publication_row(state=state, last_error=None)
                )
                with self.assertRaises(ValueError) as ctx:
                    dispatch.create_publication(CVID)
                self.assertIn(state, str(ctx.exception))
                self.assert_no_insert()

    def test_failed_publication_with_a_pending_retry_blocks_a_second_one(self):
        self.prepare_create(
            active=publication_row(state="failed", last_error="retryable: timeout")
        )
        with self.assertRaises(ValueError) as ctx:
            dispatch.create_publication(CVID)
        self.assertIn("failed", str(ctx.exception))
        self.assert_no_insert()

    def test_no_active_publication_allows_scheduling(self):
        self.prepare_create(active=None)
        result = dispatch.create_publication(CVID)
        self.assertEqual(result["state"], "scheduled")

    def test_active_publication_guard_covers_non_terminal_states_and_pending_jobs(self):
        sql = dispatch.SELECT_ACTIVE_PUBLICATION_SQL
        self.assertIn("p.state NOT IN ('confirmed', 'failed')", sql)
        self.assertIn("EXISTS", sql)
        self.assertIn("jobs AS j", sql)
        self.assertIn("j.kind = 'publish'", sql)
        self.assertIn("j.status IN ('queued', 'running')", sql)
        self.assertIn("j.payload->>'publication_id' = p.id::text", sql)
        self.assertIn("workspace_id = %s::uuid", sql)

    def test_insert_returning_no_row_is_a_runtime_error(self):
        self.db.give_row(dispatch.LOCK_CONTENT_SQL, content_row())
        self.db.give_row(dispatch.SELECT_LATEST_APPROVAL_SQL, approval_row())
        self.db.give_row(dispatch.SELECT_ACTIVE_PUBLICATION_SQL, None)
        self.db.give_row(dispatch.INSERT_PUBLICATION_SQL, None)
        with self.assertRaises(RuntimeError):
            dispatch.create_publication(CVID)

    def test_approval_is_extended_to_cover_the_slot(self):
        self.prepare_create()
        dispatch.create_publication(CVID, "2026-12-20T09:00:00+00:00")
        extends = [e for e in self.db.executes if e[1] == dispatch.EXTEND_APPROVAL_SQL]
        self.assertEqual(len(extends), 1)
        _ws, sql, params = extends[0]
        self.assertIn("status = 'approved'", sql)
        self.assertEqual(params[1:], (WS, APPROVAL_ID))

    def test_all_statements_are_workspace_scoped_and_ids_are_parameters(self):
        self.prepare_create()
        dispatch.create_publication(CVID)
        statements = self.db.tx_statements
        self.assertGreaterEqual(len(statements), 4)
        for ws, sql, params in statements:
            self.assertEqual(ws, WS)
            self.assertIn("workspace_id", sql)
            self.assertEqual(params[0], WS)
            self.assertNotIn(CVID, sql)
            self.assertNotIn(APPROVAL_ID, sql)
            self.assertNotIn(WS, sql)
        # Every read/write before the INSERT filters on the tenant predicate; the INSERT pins
        # workspace_id as a bound column value.
        for _ws, sql, _params in statements[:-1]:
            self.assertIn("workspace_id = %s::uuid", sql)

    def test_content_row_is_locked_for_update_before_anything_is_written(self):
        self.prepare_create()
        dispatch.create_publication(CVID)
        self.assertEqual(
            self.db.tx_sql(),
            [
                dispatch.LOCK_CONTENT_SQL,
                dispatch.SELECT_LATEST_APPROVAL_SQL,
                dispatch.SELECT_ACTIVE_PUBLICATION_SQL,
                dispatch.INSERT_PUBLICATION_SQL,
            ],
        )
        self.assertIn("FOR UPDATE", dispatch.LOCK_CONTENT_SQL)

    def test_content_body_is_never_read_or_logged(self):
        self.prepare_create(content={"title": "SECRET-TITLE", "script": "SECRET-SCRIPT"})
        with self.assertLogs("dispatch", level="INFO") as captured:
            dispatch.create_publication(CVID)
        output = "\n".join(captured.output)
        self.assertNotIn("SECRET-TITLE", output)
        self.assertNotIn("SECRET-SCRIPT", output)
        self.assertNotIn("title", dispatch.LOCK_CONTENT_SQL)
        self.assertNotIn("script", dispatch.LOCK_CONTENT_SQL)


# --------------------------------------------------------------------------------------------
# dispatch_due
# --------------------------------------------------------------------------------------------


class DispatchDueTests(DispatchTestCase):
    def test_no_due_publications_returns_zero(self):
        self.prepare_candidates()
        self.assertEqual(dispatch.dispatch_due(), 0)
        self.assertEqual(self.fake_jobs.calls, [])
        self.assertEqual(self.db.tx_statements, [])
        self.assertEqual(self.db.executes, [])

    def test_one_due_publication_is_enqueued_once(self):
        self.prepare_candidates(candidate())
        self.prepare_claim()
        self.assertEqual(dispatch.dispatch_due(), 1)
        self.assertEqual(
            self.fake_jobs.calls, [("publish", {"publication_id": PUB_ID}, None)]
        )
        self.assertEqual(self.db.executes, [])

    def test_publication_id_is_the_only_payload_field(self):
        self.prepare_candidates(candidate())
        self.prepare_claim()
        dispatch.dispatch_due()
        (_kind, payload, run_after) = self.fake_jobs.calls[0]
        self.assertEqual(payload, {"publication_id": PUB_ID})
        self.assertIsNone(run_after)

    def test_candidate_query_is_workspace_scoped_and_limited(self):
        self.prepare_candidates()
        dispatch.dispatch_due()
        (ws, sql, params) = self.db.queries[0]
        self.assertEqual(ws, WS)
        self.assertEqual(sql, dispatch.SELECT_DUE_SQL)
        self.assertEqual(params, (WS, 20))

    def test_default_limit_is_twenty(self):
        self.prepare_candidates()
        dispatch.dispatch_due()
        self.assertEqual(self.db.queries[0][2], (WS, 20))

    def test_limit_is_forwarded(self):
        self.prepare_candidates()
        dispatch.dispatch_due(limit=3)
        self.assertEqual(self.db.queries[0][2], (WS, 3))

    def test_limit_is_clamped_to_the_maximum(self):
        self.prepare_candidates()
        dispatch.dispatch_due(limit=10000)
        self.assertEqual(
            self.db.queries[0][2], (WS, dispatch.MAX_DISPATCH_LIMIT)
        )

    def test_limit_zero_does_nothing(self):
        self.assertEqual(dispatch.dispatch_due(limit=0), 0)
        self.assertEqual(self.db.all_statements(), [])

    def test_negative_limit_is_refused(self):
        for bad in (-1, -100):
            with self.subTest(limit=bad):
                with self.assertRaises(ValueError):
                    dispatch.dispatch_due(limit=bad)
                self.assertEqual(self.db.all_statements(), [])

    def test_non_integer_limit_is_refused(self):
        for bad in ("many", object(), None):
            with self.subTest(limit=bad):
                with self.assertRaises(ValueError):
                    dispatch.dispatch_due(limit=bad)
                self.assertEqual(self.db.all_statements(), [])

    def test_boolean_limit_is_refused(self):
        with self.assertRaises(ValueError):
            dispatch.dispatch_due(limit=True)
        self.assertEqual(self.db.all_statements(), [])

    def test_two_due_publications_are_enqueued_in_due_order(self):
        self.prepare_candidates(candidate(), candidate(PUB_ID_2, APPROVAL_ID_2))
        self.prepare_claim(PUB_ID, APPROVAL_ID)
        self.prepare_claim(PUB_ID_2, APPROVAL_ID_2)
        self.assertEqual(dispatch.dispatch_due(), 2)
        self.assertEqual(
            [call[1]["publication_id"] for call in self.fake_jobs.calls],
            [PUB_ID, PUB_ID_2],
        )
        self.assertEqual(len(self.db.tx_statements), 4)

    def test_candidate_query_excludes_publications_with_a_live_publish_job(self):
        sql = dispatch.SELECT_DUE_SQL
        self.assertIn("p.state = 'scheduled'", sql)
        self.assertIn("p.due_at IS NOT NULL", sql)
        self.assertIn("p.due_at <= now()", sql)
        self.assertIn("NOT EXISTS", sql)
        self.assertIn("j.kind = 'publish'", sql)
        self.assertIn("j.status IN ('queued', 'running')", sql)
        self.assertIn("j.payload->>'publication_id' = p.id::text", sql)
        self.assertIn("ORDER BY p.due_at", sql)
        self.assertIn("LIMIT %s::integer", sql)
        self.assertIn("workspace_scope AS (SELECT %s::uuid AS id)", sql)
        self.assertIn("p.workspace_id = (SELECT id FROM workspace_scope)", sql)
        self.assertIn("AND NOT p.owner_retry_used", sql)

    def test_claim_uses_for_update_skip_locked_and_rechecks_due_state(self):
        sql = dispatch.LOCK_DUE_SQL
        self.assertIn("FOR UPDATE SKIP LOCKED", sql)
        self.assertIn("p.state = 'scheduled'", sql)
        self.assertIn("p.due_at <= now()", sql)
        self.assertIn("p.id = %s::uuid", sql)
        self.assertIn("workspace_id = %s::uuid", sql)

    def test_active_job_guard_sql_is_parameterized_and_workspace_scoped(self):
        sql = dispatch.SELECT_ACTIVE_JOB_SQL
        self.assertIn("workspace_id = %s::uuid", sql)
        self.assertIn("kind = 'publish'", sql)
        self.assertIn("status IN ('queued', 'running')", sql)
        self.assertIn("payload->>'publication_id' = %s", sql)

    def test_enqueue_happens_while_the_publication_row_lock_is_held(self):
        self.prepare_candidates(candidate())
        self.prepare_claim()
        dispatch.dispatch_due()
        self.assertEqual(self.fake_jobs.tx_open_at_call, [True])
        self.assertEqual(
            self.db.tx_sql(),
            [dispatch.LOCK_DUE_SQL, dispatch.SELECT_ACTIVE_JOB_SQL],
        )

    def test_invalid_approval_fails_the_publication_and_skips_it(self):
        self.prepare_candidates(candidate())
        self.fake_approval.valid = False
        self.assertEqual(dispatch.dispatch_due(), 0)
        self.assertEqual(self.fake_jobs.calls, [])
        self.assertEqual(self.db.tx_statements, [])
        self.assertEqual(
            self.db.executes,
            [
                (
                    WS,
                    dispatch.FAIL_PUBLICATION_SQL,
                    (dispatch.INVALID_APPROVAL_ERROR, WS, PUB_ID),
                )
            ],
        )

    def test_invalid_approval_error_text_is_the_documented_safe_message(self):
        self.assertEqual(
            dispatch.INVALID_APPROVAL_ERROR, "approval invalidated or expired"
        )
        self.assertIn("state = 'scheduled'", dispatch.FAIL_PUBLICATION_SQL)
        self.assertIn("state = 'failed'", dispatch.FAIL_PUBLICATION_SQL)
        self.assertIn("last_error = %s", dispatch.FAIL_PUBLICATION_SQL)

    def test_approval_check_that_raises_fails_the_publication_closed(self):
        self.prepare_candidates(candidate())
        self.fake_approval.error = RuntimeError("approval store down")
        self.assertEqual(dispatch.dispatch_due(), 0)
        self.assertEqual(self.fake_jobs.calls, [])
        (params,) = self.db.params_for(dispatch.FAIL_PUBLICATION_SQL)
        self.assertEqual(params, (dispatch.INVALID_APPROVAL_ERROR, WS, PUB_ID))

    def test_publication_without_an_approval_is_failed_honestly(self):
        self.prepare_candidates(candidate(approval_id=None))
        self.assertEqual(dispatch.dispatch_due(), 0)
        self.assertEqual(self.fake_approval.calls, [])
        self.assertEqual(self.fake_jobs.calls, [])
        (params,) = self.db.params_for(dispatch.FAIL_PUBLICATION_SQL)
        self.assertEqual(params, (dispatch.NO_APPROVAL_ERROR, WS, PUB_ID))

    def test_publication_is_validated_against_its_own_approval_id(self):
        self.prepare_candidates(candidate(PUB_ID, APPROVAL_ID))
        self.prepare_claim(PUB_ID, APPROVAL_ID)
        dispatch.dispatch_due()
        self.assertEqual(self.fake_approval.calls, [APPROVAL_ID])

    def test_claim_by_another_worker_skips_and_does_not_enqueue(self):
        self.prepare_candidates(candidate())
        self.prepare_claim(claimable=False)
        self.assertEqual(dispatch.dispatch_due(), 0)
        self.assertEqual(self.fake_jobs.calls, [])
        self.assertEqual(self.db.executes, [])
        self.assertEqual(
            self.db.tx_sql(), [dispatch.LOCK_DUE_SQL]
        )

    def test_active_publish_job_blocks_a_second_enqueue(self):
        self.prepare_candidates(candidate())
        self.prepare_claim(active_job=True)
        self.assertEqual(dispatch.dispatch_due(), 0)
        self.assertEqual(self.fake_jobs.calls, [])
        self.assertEqual(self.db.executes, [])
        self.assertEqual(
            self.db.tx_sql(),
            [dispatch.LOCK_DUE_SQL, dispatch.SELECT_ACTIVE_JOB_SQL],
        )

    def test_two_dispatchers_do_not_double_enqueue(self):
        self.prepare_candidates(candidate())
        self.prepare_claim(PUB_ID, APPROVAL_ID)
        self.prepare_candidates(candidate())
        self.prepare_claim(claimable=False)  # the racing worker held the row
        self.assertEqual(dispatch.dispatch_due(), 1)
        self.assertEqual(dispatch.dispatch_due(), 0)
        self.assertEqual(len(self.fake_jobs.calls), 1)

    def test_enqueue_error_leaves_the_row_scheduled_and_continues(self):
        self.prepare_candidates(candidate(), candidate(PUB_ID_2, APPROVAL_ID_2))
        self.prepare_claim(PUB_ID, APPROVAL_ID)
        self.prepare_claim(PUB_ID_2, APPROVAL_ID_2)
        self.fake_jobs.fail_times = 1
        self.assertEqual(dispatch.dispatch_due(), 1)
        self.assertEqual(len(self.fake_jobs.calls), 2)
        self.assertEqual(self.fake_jobs.calls[1][1], {"publication_id": PUB_ID_2})
        self.assertEqual(self.db.executes, [])

    def test_one_invalid_and_one_valid_candidate(self):
        self.fake_approval.valid = lambda approval_id: approval_id == APPROVAL_ID_2
        self.prepare_candidates(
            candidate(PUB_ID, APPROVAL_ID), candidate(PUB_ID_2, APPROVAL_ID_2)
        )
        self.prepare_claim(PUB_ID_2, APPROVAL_ID_2)
        self.assertEqual(dispatch.dispatch_due(), 1)
        self.assertEqual(len(self.db.executes), 1)
        self.assertEqual(
            self.fake_jobs.calls, [("publish", {"publication_id": PUB_ID_2}, None)]
        )

    def test_dispatch_never_interpolates_ids_or_workspace_into_sql(self):
        self.prepare_candidates(candidate())
        self.prepare_claim()
        dispatch.dispatch_due()
        for _ws, sql, _params in self.db.all_statements():
            self.assertNotIn(PUB_ID, sql)
            self.assertNotIn(APPROVAL_ID, sql)
            self.assertNotIn(WS, sql)
            self.assertNotIn("11111111", sql)

    def test_every_statement_is_workspace_scoped(self):
        self.prepare_candidates(candidate())
        self.prepare_claim()
        dispatch.dispatch_due()
        for ws, sql, _params in self.db.all_statements():
            self.assertEqual(ws, WS)
            if sql == dispatch.SELECT_DUE_SQL:
                self.assertEqual(sql.count("p.workspace_id = (SELECT id FROM workspace_scope)"), 2)
            else:
                self.assertIn("workspace_id = %s::uuid", sql)

    def test_candidate_rows_without_an_id_are_skipped(self):
        self.prepare_candidates({"id": None, "approval_id": APPROVAL_ID})
        self.assertEqual(dispatch.dispatch_due(), 0)
        self.assertEqual(self.fake_jobs.calls, [])
        self.assertEqual(self.fake_approval.calls, [])

    def test_returns_an_int(self):
        self.prepare_candidates()
        self.assertIsInstance(dispatch.dispatch_due(), int)


# --------------------------------------------------------------------------------------------
# cancel_publication
# --------------------------------------------------------------------------------------------


class CancelPublicationTests(DispatchTestCase):
    def test_cancels_a_scheduled_publication(self):
        self.db.give_row(
            dispatch.CANCEL_PUBLICATION_SQL,
            publication_row(state="failed", last_error="operator cancelled"),
        )
        result = dispatch.cancel_publication(PUB_ID, "operator cancelled")
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["last_error"], "operator cancelled")
        self.assertEqual(
            self.db.params_for(dispatch.CANCEL_PUBLICATION_SQL),
            [("operator cancelled", WS, PUB_ID)],
        )

    def test_only_scheduled_publications_are_cancelled(self):
        sql = dispatch.CANCEL_PUBLICATION_SQL
        self.assertIn("state = 'failed'", sql)
        self.assertIn("AND state = 'scheduled'", sql)
        self.assertIn("workspace_id = %s::uuid", sql)
        self.assertIn("last_error = %s", sql)
        self.assertIn("RETURNING", sql)

    def test_default_reason_is_empty(self):
        self.db.give_row(dispatch.CANCEL_PUBLICATION_SQL, publication_row(state="failed"))
        dispatch.cancel_publication(PUB_ID)
        self.assertEqual(
            self.db.params_for(dispatch.CANCEL_PUBLICATION_SQL), [("", WS, PUB_ID)]
        )

    def test_none_reason_is_empty(self):
        self.db.give_row(dispatch.CANCEL_PUBLICATION_SQL, publication_row(state="failed"))
        dispatch.cancel_publication(PUB_ID, None)
        self.assertEqual(
            self.db.params_for(dispatch.CANCEL_PUBLICATION_SQL), [("", WS, PUB_ID)]
        )

    def test_reason_is_single_line_and_bounded(self):
        self.db.give_row(dispatch.CANCEL_PUBLICATION_SQL, publication_row(state="failed"))
        dispatch.cancel_publication(PUB_ID, "line one\nline two" + ("x" * 900))
        (params,) = self.db.params_for(dispatch.CANCEL_PUBLICATION_SQL)
        self.assertTrue(params[0].startswith("line one line two"))
        self.assertNotIn("\n", params[0])
        self.assertEqual(len(params[0]), dispatch.ERROR_CHARS)

    def test_non_scheduled_publication_is_refused_with_its_state(self):
        self.db.give_row(dispatch.CANCEL_PUBLICATION_SQL, None)
        self.db.give_rows(
            dispatch.SELECT_PUBLICATION_SQL, [publication_row(state="processing")]
        )
        with self.assertRaises(ValueError) as ctx:
            dispatch.cancel_publication(PUB_ID, "too late")
        self.assertIn("processing", str(ctx.exception))
        self.assertEqual(len(self.db.tx_statements), 1)
        self.assertEqual(self.db.executes, [])

    def test_dispatching_publication_is_refused(self):
        self.db.give_row(dispatch.CANCEL_PUBLICATION_SQL, None)
        self.db.give_rows(
            dispatch.SELECT_PUBLICATION_SQL, [publication_row(state="dispatching")]
        )
        with self.assertRaises(ValueError) as ctx:
            dispatch.cancel_publication(PUB_ID)
        self.assertIn("dispatching", str(ctx.exception))

    def test_missing_publication_is_refused(self):
        self.db.give_row(dispatch.CANCEL_PUBLICATION_SQL, None)
        self.db.give_rows(dispatch.SELECT_PUBLICATION_SQL, [])
        with self.assertRaises(ValueError) as ctx:
            dispatch.cancel_publication(PUB_ID)
        self.assertIn("not found", str(ctx.exception))

    def test_invalid_publication_id_raises_value_error_without_sql(self):
        for bad in ("", "   ", "not-a-uuid", None):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    dispatch.cancel_publication(bad)
                self.assertEqual(self.db.all_statements(), [])

    def test_cancel_is_workspace_scoped_and_ids_are_parameters(self):
        self.db.give_row(dispatch.CANCEL_PUBLICATION_SQL, publication_row(state="failed"))
        dispatch.cancel_publication(PUB_ID, "dup")
        for ws, sql, _params in self.db.tx_statements:
            self.assertEqual(ws, WS)
            self.assertNotIn(PUB_ID, sql)
            self.assertNotIn(WS, sql)


# --------------------------------------------------------------------------------------------
# Module surface
# --------------------------------------------------------------------------------------------


class InterfaceTests(unittest.TestCase):
    def test_public_functions_are_exported(self):
        self.assertTrue(callable(dispatch.create_publication))
        self.assertTrue(callable(dispatch.dispatch_due))
        self.assertTrue(callable(dispatch.cancel_publication))
        for name in dispatch.__all__:
            self.assertTrue(hasattr(dispatch, name), name)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
