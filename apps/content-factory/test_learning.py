"""Unit tests for learning.py.

Stdlib ``unittest`` only -- no pytest, no network, no Postgres. Run from the app
directory with::

    python -m unittest test_learning -v

The suite installs a fake database by monkeypatching ``db.query`` /
``db.execute`` (and the names ``learning`` imported from ``db``), so no
connection is ever opened. When the real psycopg driver is not installed (e.g.
the plain host Python), a stub module is registered before ``db`` is imported;
the fake DB is what the functions actually call either way.

Covers: add validation (title/body/tag/source/uuid limits and the exact stored
values), rejection instead of silent truncation, tag normalisation and
deduplication, bound parameters (no interpolation), list_notes ordering/limit/
window, delete_note workspace scoping, top_learnings matching report.py's shape,
summary_for_content filtering, safe error messages, and the workspace predicate
on every emitted statement. Fixtures are fake notes, no secrets and no
production data.
"""

from __future__ import annotations

import pathlib
import sys
import types
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest import mock


def _stub_psycopg_if_missing() -> None:
    """Register a psycopg stub only when the real driver is unavailable."""
    try:
        import psycopg  # noqa: F401
        import psycopg.rows  # noqa: F401
    except ModuleNotFoundError:
        psycopg_stub = types.ModuleType("psycopg")
        rows_stub = types.ModuleType("psycopg.rows")
        rows_stub.dict_row = lambda cursor: dict  # exported name only, never used
        psycopg_stub.rows = rows_stub
        psycopg_stub.connect = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("test_learning: a real connection must never be opened")
        )
        psycopg_stub.Error = type("Error", (Exception,), {})
        sys.modules.setdefault("psycopg", psycopg_stub)
        sys.modules.setdefault("psycopg.rows", rows_stub)


_stub_psycopg_if_missing()

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import db  # noqa: E402  (after the psycopg stub)
import learning  # noqa: E402

WS = db.WS
UUID_RE = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"

NOTE_KEYS = {
    "id",
    "workspace_id",
    "content_version_id",
    "title",
    "body",
    "tags",
    "source",
    "created_at",
    "updated_at",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _ordered(rows: list[dict]) -> list[dict]:
    """Newest first, id DESC as the tiebreaker, undated rows last (NULLS LAST)."""
    dated = [row for row in rows if row.get("created_at") is not None]
    undated = [row for row in rows if row.get("created_at") is None]
    dated.sort(key=lambda row: (_aware(row["created_at"]), str(row.get("id"))), reverse=True)
    return dated + undated


# "not given" is distinct from an explicit None (an undated row).
_UNSET = object()


class FakeDB:
    """In-memory stand-in for db.py covering only learning.py's statements.

    The SQL is dispatched by shape and parameter order -- the same contract the
    real helpers offer -- so the tests assert the module's statements, not just
    its return values.
    """

    def __init__(self):
        self.workspace_id = WS
        self.now = _now()
        self.notes: dict[str, dict] = {}
        self.calls: list[dict] = []
        self.fail = False
        self.suppress_insert_returning = False

    # -- patched db API ----------------------------------------------------
    def query(self, ws, sql, params=()):
        self._record("query", ws, sql, params)
        if self.fail:
            raise RuntimeError("fake database unavailable")
        return self.dispatch(sql, params, ws)[0]

    def execute(self, ws, sql, params=()):
        self._record("execute", ws, sql, params)
        if self.fail:
            raise RuntimeError("fake database unavailable")
        return self.dispatch(sql, params, ws)[1]

    # -- fixtures ----------------------------------------------------------
    def seed(
        self,
        title="Wrote the hook as a question",
        *,
        body="",
        tags=None,
        content_version_id=None,
        source="human",
        workspace_id=None,
        created_at=_UNSET,
        note_id=None,
    ) -> dict:
        note_id = str(note_id or uuid.uuid4())
        created = (
            self.now - timedelta(minutes=len(self.notes)) if created_at is _UNSET else created_at
        )
        row = {
            "id": note_id,
            "workspace_id": workspace_id or self.workspace_id,
            "content_version_id": content_version_id,
            "title": title,
            "body": body,
            "tags": list(tags or []),
            "source": source,
            "created_at": created,
            "updated_at": created,
        }
        self.notes[note_id] = row
        return row

    # -- recording / assertions -------------------------------------------
    def _record(self, kind, ws, sql, params):
        self.calls.append(
            {
                "kind": kind,
                "ws": ws,
                "sql": " ".join(str(sql).split()),
                "params": tuple(params),
            }
        )

    def statements(self) -> list[dict]:
        return list(self.calls)

    def last_sql(self) -> str:
        return self.calls[-1]["sql"]

    # -- SQL dispatch ------------------------------------------------------
    def dispatch(self, sql, params, ws):
        flat = " ".join(str(sql).split()).lower()
        if "insert into learning_note" in flat:
            return self._insert(params, ws), 1
        if flat.startswith("delete from learning_note"):
            return [], self._delete(params, ws)
        if flat.startswith("select title, created_at"):
            return self._select_top(params, ws), len(params)
        if flat.startswith("select") and "from learning_note" in flat:
            return self._select_notes(flat, params, ws), len(params)
        raise AssertionError(f"FakeDB: unexpected SQL: {flat[:160]}")

    def _insert(self, params, ws) -> list[dict]:
        ws, content_id, title, body, tags, source = params
        if self.suppress_insert_returning:
            return []
        note_id = str(uuid.uuid4())
        row = {
            "id": note_id,
            "workspace_id": ws,
            "content_version_id": content_id,
            "title": title,
            "body": body,
            "tags": list(tags or []),
            "source": source,
            "created_at": self.now,
            "updated_at": self.now,
        }
        self.notes[note_id] = row
        return [dict(row)]

    def _delete(self, params, ws) -> int:
        ws, note_id = params[0], str(params[1])
        row = self.notes.get(note_id)
        if row is None or row.get("workspace_id") != ws:
            return 0
        del self.notes[note_id]
        return 1

    def _workspace_rows(self, ws) -> list[dict]:
        return [dict(row) for row in self.notes.values() if row.get("workspace_id") == ws]

    def _select_notes(self, flat, params, ws) -> list[dict]:
        rows = self._workspace_rows(params[0])
        if "make_interval" in flat:
            days = int(params[1])
            cutoff = self.now - timedelta(days=days)
            rows = [
                row
                for row in rows
                if row.get("created_at") is not None and _aware(row["created_at"]) >= cutoff
            ]
        if "content_version_id = %s::uuid" in flat:
            target = str(params[1])
            rows = [row for row in rows if row.get("content_version_id") == target]
        return _ordered(rows)[: int(params[-1])]

    def _select_top(self, params, ws) -> list[dict]:
        rows = _ordered(self._workspace_rows(params[0]))[: int(params[-1])]
        return [{"title": row.get("title"), "created_at": row.get("created_at")} for row in rows]


class StoreTestCase(unittest.TestCase):
    """Base: install the fake DB on both db and the names learning imported."""

    def setUp(self):
        self.fake = FakeDB()
        self._patches = [
            mock.patch.object(db, "query", self.fake.query),
            mock.patch.object(db, "execute", self.fake.execute),
            mock.patch.object(learning, "query", self.fake.query),
            mock.patch.object(learning, "execute", self.fake.execute),
        ]
        for patch in self._patches:
            patch.start()
        self.addCleanup(self._stop_patches)

    def _stop_patches(self):
        for patch in reversed(self._patches):
            patch.stop()

    def assert_workspace_scoped(self):
        """Every statement must be bound to the single workspace."""
        statements = self.fake.statements()
        self.assertTrue(statements, "expected at least one SQL statement")
        for call in statements:
            self.assertIn("workspace_id", call["sql"], f"unscoped SQL: {call['sql']}")
            self.assertEqual(call["ws"], WS)
            self.assertIn(WS, call["params"], f"workspace id missing from params: {call['sql']}")

    def assert_no_statement(self):
        self.assertEqual(self.fake.calls, [], "validation must not touch the database")

    def assert_safe_message(self, message: str):
        self.assertTrue(message, "ValueError must carry a message")
        lowered = message.lower()
        for forbidden in ("select", "insert", "update", "delete", "%s", "psycopg", "sqlstate"):
            self.assertNotIn(forbidden, lowered, f"unsafe driver/SQL text leaked: {message!r}")


# ---------------------------------------------------------------------------
# add: validation, normalisation, bound parameters
# ---------------------------------------------------------------------------
class AddTests(StoreTestCase):
    def test_stores_and_returns_the_row(self):
        note = learning.add(
            "Hooks as questions",
            body="Questions beat statements.",
            tags=["Hook", "Hook ", "CTA"],
            source="human",
        )

        self.assertEqual(set(note), NOTE_KEYS)
        self.assertEqual(note["title"], "Hooks as questions")
        self.assertEqual(note["body"], "Questions beat statements.")
        self.assertEqual(note["tags"], ["hook", "cta"])
        self.assertEqual(note["source"], "human")
        self.assertEqual(note["workspace_id"], WS)
        self.assertIsNone(note["content_version_id"])
        self.assertRegex(note["id"], UUID_RE)
        self.assertIn(note["id"], self.fake.notes)
        self.assert_workspace_scoped()

    def test_returned_row_is_json_safe(self):
        note = learning.add("Everything as text")
        datetime.fromisoformat(note["created_at"])  # ISO 8601, not a datetime object
        datetime.fromisoformat(note["updated_at"])
        self.assertIsInstance(note["tags"], list)
        self.assertIsInstance(note["id"], str)
        self.assertIsInstance(note["workspace_id"], str)

    def test_title_is_stripped(self):
        self.assertEqual(learning.add("  Hook as question  ")["title"], "Hook as question")

    def test_title_required(self):
        for bad in ("", "   ", None, "\t\n"):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(ValueError) as raised:
                    learning.add(bad)  # type: ignore[arg-type]
                self.assertIn("title", str(raised.exception))
        self.assert_no_statement()

    def test_title_must_be_text(self):
        for bad in (123, 1.5, {"title": "x"}, ["title"], True):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(ValueError):
                    learning.add(bad)  # type: ignore[arg-type]
        self.assert_no_statement()

    def test_title_length_boundaries(self):
        self.assertEqual(len(learning.add("t" * learning.MAX_TITLE_CHARS)["title"]), 200)
        with self.assertRaises(ValueError) as raised:
            learning.add("t" * (learning.MAX_TITLE_CHARS + 1))
        self.assertIn("200", str(raised.exception))
        self.assertEqual(len(self.fake.notes), 1)  # the rejected one was not stored

    def test_body_defaults_to_empty(self):
        self.assertEqual(learning.add("Hook")["body"], "")

    def test_body_length_boundaries(self):
        stored = learning.add("Hook", body="b" * learning.MAX_BODY_CHARS)
        self.assertEqual(len(stored["body"]), learning.MAX_BODY_CHARS)
        with self.assertRaises(ValueError) as raised:
            learning.add("Hook", body="b" * (learning.MAX_BODY_CHARS + 1))
        self.assertIn("4000", str(raised.exception))
        self.assertEqual(len(self.fake.notes), 1)  # rejected instead of truncated

    def test_body_must_be_text(self):
        for bad in (12, {"body": "x"}, ["x"]):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(ValueError):
                    learning.add("Hook", body=bad)  # type: ignore[arg-type]

    def test_tags_are_lowercased_deduped_first_seen_order(self):
        note = learning.add("Hook", tags=["Retention", "RETENTION", " hook ", "CTA"])
        self.assertEqual(note["tags"], ["retention", "hook", "cta"])

    def test_tags_default_to_empty_list(self):
        self.assertEqual(learning.add("Hook")["tags"], [])
        self.assertEqual(learning.add("Hook", tags=[])["tags"], [])

    def test_blank_tags_are_dropped(self):
        self.assertEqual(learning.add("Hook", tags=["", "   ", "\t", "hook"])["tags"], ["hook"])

    def test_ten_tags_accepted(self):
        tags = [f"tag-{index}" for index in range(learning.MAX_TAGS)]
        self.assertEqual(learning.add("Hook", tags=tags)["tags"], tags)

    def test_more_than_ten_tags_rejected(self):
        tags = [f"tag-{index}" for index in range(learning.MAX_TAGS + 1)]
        with self.assertRaises(ValueError) as raised:
            learning.add("Hook", tags=tags)
        self.assertIn("10", str(raised.exception))
        self.assert_no_statement()

    def test_tag_length_boundaries(self):
        longest = "t" * learning.MAX_TAG_CHARS
        self.assertEqual(learning.add("Hook", tags=[longest])["tags"], [longest])
        with self.assertRaises(ValueError) as raised:
            learning.add("Hook", tags=["t" * (learning.MAX_TAG_CHARS + 1)])
        self.assertIn("32", str(raised.exception))
        self.assertEqual(len(self.fake.notes), 1)  # rejected instead of truncated

    def test_tags_must_be_a_list(self):
        for bad in ("hook,cta", b"hook", 42, {"hook"}, [["hook"]]):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(ValueError):
                    learning.add("Hook", tags=bad)  # type: ignore[arg-type]
        self.assert_no_statement()

    def test_tag_items_must_be_text(self):
        for bad in ([1], [None], [True], ["hook", 2]):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(ValueError):
                    learning.add("Hook", tags=bad)  # type: ignore[arg-type]

    def test_content_version_id_optional_and_validated(self):
        content_id = str(uuid.uuid4())
        self.assertEqual(learning.add("Hook", content_version_id=content_id)["content_version_id"], content_id)
        self.assertIsNone(learning.add("Hook", content_version_id=None)["content_version_id"])
        self.assertIsNone(learning.add("Hook", content_version_id="")["content_version_id"])
        uuid_object = uuid.uuid4()
        self.assertEqual(
            learning.add("Hook", content_version_id=uuid_object)["content_version_id"],  # type: ignore[arg-type]
            str(uuid_object),
        )
        for bad in ("not-a-uuid", "1234", 5):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(ValueError) as raised:
                    learning.add("Hook", content_version_id=bad)  # type: ignore[arg-type]
                self.assertIn("content_version_id", str(raised.exception))

    def test_content_version_id_is_a_bound_string_parameter(self):
        content_id = str(uuid.uuid4())
        learning.add("Hook", content_version_id=content_id)
        insert_params = self.fake.statements()[-1]["params"]
        self.assertEqual(insert_params[1], content_id)
        self.assertIsInstance(insert_params[1], str)

    def test_source_defaults_trims_and_bounds(self):
        self.assertEqual(learning.add("Hook")["source"], "human")
        self.assertEqual(learning.add("Hook", source=None)["source"], "human")  # type: ignore[arg-type]
        self.assertEqual(learning.add("Hook", source="   ")["source"], "human")
        self.assertEqual(learning.add("Hook", source="  report  ")["source"], "report")
        with self.assertRaises(ValueError) as raised:
            learning.add("Hook", source="s" * (learning.MAX_SOURCE_CHARS + 1))
        self.assertIn("40", str(raised.exception))
        with self.assertRaises(ValueError):
            learning.add("Hook", source=5)  # type: ignore[arg-type]

    def test_values_are_bound_not_interpolated(self):
        payload = "Robert'); DROP TABLE learning_note;--"
        note = learning.add(payload, body=payload, tags=["Hook"])
        self.assertEqual(note["title"], payload)
        self.assertEqual(note["body"], payload)
        for call in self.fake.statements():
            self.assertNotIn("DROP TABLE", call["sql"])
            self.assertIn(payload, call["params"])

    def test_insert_without_returning_raises_safe_error(self):
        self.fake.suppress_insert_returning = True
        with self.assertRaises(ValueError) as raised:
            learning.add("Hook")
        self.assert_safe_message(str(raised.exception))

    def test_database_error_is_not_swallowed(self):
        self.fake.fail = True
        with self.assertRaises(RuntimeError):
            learning.add("Hook")

    def test_validation_messages_are_safe(self):
        cases = [
            lambda: learning.add(""),
            lambda: learning.add("x" * 201),
            lambda: learning.add("Hook", body="b" * 4001),
            lambda: learning.add("Hook", tags=["t" * 33]),
            lambda: learning.add("Hook", tags=[f"t{index}" for index in range(11)]),
            lambda: learning.add("Hook", content_version_id="nope"),
            lambda: learning.add("Hook", source="s" * 41),
            lambda: learning.list_notes(limit=0),
            lambda: learning.list_notes(days=0),
            lambda: learning.top_learnings(limit=0),
            lambda: learning.delete_note("nope"),
            lambda: learning.summary_for_content("nope"),
        ]
        for index, case in enumerate(cases):
            with self.subTest(case=index):
                with self.assertRaises(ValueError) as raised:
                    case()
                self.assert_safe_message(str(raised.exception))


# ---------------------------------------------------------------------------
# list_notes
# ---------------------------------------------------------------------------
class ListNotesTests(StoreTestCase):
    def test_newest_first(self):
        first = self.fake.seed("oldest", created_at=self.fake.now - timedelta(hours=2))
        second = self.fake.seed("middle", created_at=self.fake.now - timedelta(hours=1))
        third = self.fake.seed("newest", created_at=self.fake.now)
        self.assertEqual(
            [note["id"] for note in learning.list_notes()],
            [third["id"], second["id"], first["id"]],
        )

    def test_limit_is_applied(self):
        for index in range(5):
            self.fake.seed(f"note {index}", created_at=self.fake.now - timedelta(minutes=index))
        self.assertEqual(len(learning.list_notes(limit=2)), 2)
        self.assertEqual(len(learning.list_notes(limit=5)), 5)

    def test_default_limit_is_fifty(self):
        for index in range(60):
            self.fake.seed(f"note {index}", created_at=self.fake.now - timedelta(minutes=index))
        self.assertEqual(len(learning.list_notes()), 50)

    def test_numeric_string_limit_is_accepted(self):
        for index in range(3):
            self.fake.seed(f"note {index}", created_at=self.fake.now - timedelta(minutes=index))
        self.assertEqual(len(learning.list_notes(limit="2")), 2)  # type: ignore[arg-type]

    def test_limit_validation(self):
        for bad in (0, -1, True, "ten", learning.MAX_LIST_LIMIT + 1):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(ValueError):
                    learning.list_notes(limit=bad)  # type: ignore[arg-type]
        self.assert_no_statement()

    def test_days_window_excludes_older_notes(self):
        recent = self.fake.seed("recent", created_at=self.fake.now - timedelta(hours=6))
        old = self.fake.seed("old", created_at=self.fake.now - timedelta(days=10))
        returned = {note["id"] for note in learning.list_notes(days=7)}
        self.assertIn(recent["id"], returned)
        self.assertNotIn(old["id"], returned)

    def test_days_none_and_blank_mean_no_window(self):
        self.fake.seed("old", created_at=self.fake.now - timedelta(days=10))
        self.assertEqual(len(learning.list_notes(days=None)), 1)
        self.assertEqual(len(learning.list_notes(days="")), 1)  # type: ignore[arg-type]

    def test_days_validation(self):
        for bad in (0, -1, True, "week", learning.MAX_WINDOW_DAYS + 1):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(ValueError):
                    learning.list_notes(days=bad)  # type: ignore[arg-type]

    def test_row_shape_is_json_safe(self):
        self.fake.seed("Hook", body="body", tags=["hook"], content_version_id=str(uuid.uuid4()))
        (note,) = learning.list_notes()
        self.assertEqual(set(note), NOTE_KEYS)
        self.assertIsInstance(note["id"], str)
        self.assertIsInstance(note["tags"], list)
        datetime.fromisoformat(note["created_at"])
        datetime.fromisoformat(note["updated_at"])

    def test_returns_empty_list_when_nothing_is_stored(self):
        self.assertEqual(learning.list_notes(), [])

    def test_workspace_scoped(self):
        self.fake.seed("mine")
        self.fake.seed("theirs", workspace_id=str(uuid.uuid4()))
        self.assertEqual(len(learning.list_notes()), 1)
        self.assert_workspace_scoped()


# ---------------------------------------------------------------------------
# delete_note
# ---------------------------------------------------------------------------
class DeleteNoteTests(StoreTestCase):
    def test_removes_and_returns_true(self):
        note = self.fake.seed("Hook")
        self.assertTrue(learning.delete_note(note["id"]))
        self.assertNotIn(note["id"], self.fake.notes)
        self.assert_workspace_scoped()

    def test_missing_note_returns_false(self):
        self.assertFalse(learning.delete_note(str(uuid.uuid4())))

    def test_foreign_workspace_note_is_not_deleted(self):
        note = self.fake.seed("theirs", workspace_id=str(uuid.uuid4()))
        self.assertFalse(learning.delete_note(note["id"]))
        self.assertIn(note["id"], self.fake.notes)

    def test_malformed_id_raises_without_a_statement(self):
        for bad in ("not-a-uuid", "", None, 5):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(ValueError) as raised:
                    learning.delete_note(bad)  # type: ignore[arg-type]
                self.assertIn("note_id", str(raised.exception))
        self.assert_no_statement()


# ---------------------------------------------------------------------------
# top_learnings: report.py's shape
# ---------------------------------------------------------------------------
class TopLearningsTests(StoreTestCase):
    def test_shape_is_title_and_iso_created_at(self):
        self.fake.seed("Hooks as questions")
        (learning_row,) = learning.top_learnings()
        self.assertEqual(set(learning_row), {"title", "created_at"})
        self.assertEqual(learning_row["title"], "Hooks as questions")
        self.assertIsInstance(learning_row["created_at"], str)
        datetime.fromisoformat(learning_row["created_at"])

    def test_newest_first_and_default_limit_three(self):
        seeded = [
            self.fake.seed(f"note {index}", created_at=self.fake.now - timedelta(hours=index))
            for index in range(5)
        ]
        titles = [row["title"] for row in learning.top_learnings()]
        self.assertEqual(titles, [seeded[0]["title"], seeded[1]["title"], seeded[2]["title"]])

    def test_explicit_limit(self):
        for index in range(5):
            self.fake.seed(f"note {index}", created_at=self.fake.now - timedelta(hours=index))
        self.assertEqual(len(learning.top_learnings(limit=2)), 2)

    def test_limit_validation(self):
        for bad in (0, -1, True, "three", learning.MAX_TOP_LIMIT + 1):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(ValueError):
                    learning.top_learnings(limit=bad)  # type: ignore[arg-type]

    def test_nulls_tolerated_and_sorted_last(self):
        self.fake.seed("undated", created_at=None)
        self.fake.seed("dated", created_at=self.fake.now - timedelta(hours=1))
        rows = learning.top_learnings()
        self.assertEqual(rows[0]["title"], "dated")
        self.assertEqual(rows[1]["title"], "undated")
        self.assertIsNone(rows[1]["created_at"])

    def test_null_title_becomes_empty_string(self):
        self.fake.seed(None)
        self.assertEqual(learning.top_learnings()[0]["title"], "")

    def test_order_clause_matches_report_sql(self):
        try:
            import report  # noqa: F401
        except Exception:  # pragma: no cover - report is optional in this suite
            self.skipTest("report.py unavailable")

        def order_clause(sql: str) -> str:
            flat = " ".join(str(sql).split()).lower()
            return flat[flat.index("order by") : flat.index("limit")]

        learning.top_learnings()
        self.assertEqual(
            order_clause(self.fake.statements()[-1]["sql"]),
            order_clause(report._TOP_LEARNINGS_SQL),  # type: ignore[attr-defined]
        )

    def test_workspace_scoped(self):
        self.fake.seed("mine")
        self.fake.seed("theirs", workspace_id=str(uuid.uuid4()))
        self.assertEqual([row["title"] for row in learning.top_learnings()], ["mine"])
        self.assert_workspace_scoped()


# ---------------------------------------------------------------------------
# summary_for_content
# ---------------------------------------------------------------------------
class SummaryForContentTests(StoreTestCase):
    def _two_contents(self):
        content_a, content_b = str(uuid.uuid4()), str(uuid.uuid4())
        older = self.fake.seed(
            "older for A",
            content_version_id=content_a,
            created_at=self.fake.now - timedelta(hours=2),
        )
        newer = self.fake.seed(
            "newer for A",
            content_version_id=content_a,
            created_at=self.fake.now - timedelta(hours=1),
        )
        other = self.fake.seed("for B", content_version_id=content_b)
        loose = self.fake.seed("unattached")
        return content_a, content_b, older, newer, other, loose

    def test_only_notes_for_that_content(self):
        content_a, _content_b, older, newer, _other, _loose = self._two_contents()
        ids = [note["id"] for note in learning.summary_for_content(content_a)]
        self.assertEqual(ids, [newer["id"], older["id"]])

    def test_other_workspace_notes_excluded(self):
        content_id = str(uuid.uuid4())
        self.fake.seed(
            "theirs", content_version_id=content_id, workspace_id=str(uuid.uuid4())
        )
        self.assertEqual(learning.summary_for_content(content_id), [])

    def test_nothing_attached_returns_empty_list(self):
        self.assertEqual(learning.summary_for_content(str(uuid.uuid4())), [])

    def test_result_rows_are_json_safe(self):
        content_id = str(uuid.uuid4())
        self.fake.seed("Hook", content_version_id=content_id, tags=["hook"])
        (note,) = learning.summary_for_content(content_id)
        self.assertEqual(set(note), NOTE_KEYS)
        datetime.fromisoformat(note["created_at"])

    def test_malformed_id_raises_without_a_statement(self):
        for bad in ("not-a-uuid", "", None):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(ValueError) as raised:
                    learning.summary_for_content(bad)  # type: ignore[arg-type]
                self.assertIn("content_version_id", str(raised.exception))
        self.assert_no_statement()

    def test_workspace_scoped(self):
        content_id = str(uuid.uuid4())
        self.fake.seed("mine", content_version_id=content_id)
        learning.summary_for_content(content_id)
        self.assert_workspace_scoped()


# ---------------------------------------------------------------------------
# end to end through the fake: add -> list -> top -> delete
# ---------------------------------------------------------------------------
class LearningFlowTests(StoreTestCase):
    def test_round_trip(self):
        content_id = str(uuid.uuid4())
        note = learning.add(
            "Shorter hooks held attention",
            body="The 4 s cut beat the 9 s cut on the same topic.",
            tags=["Hooks", "retention"],
            content_version_id=content_id,
        )

        self.assertEqual([row["id"] for row in learning.list_notes()], [note["id"]])
        self.assertEqual(
            [row["title"] for row in learning.summary_for_content(content_id)],
            ["Shorter hooks held attention"],
        )
        self.assertEqual(learning.top_learnings()[0]["title"], "Shorter hooks held attention")

        self.assertTrue(learning.delete_note(note["id"]))
        self.assertFalse(learning.delete_note(note["id"]))
        self.assertEqual(learning.list_notes(), [])
        self.assertEqual(learning.top_learnings(), [])
        self.assert_workspace_scoped()


if __name__ == "__main__":
    unittest.main(verbosity=2)
