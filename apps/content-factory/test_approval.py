"""Unit tests for approval.py.

Stdlib ``unittest`` only -- no pytest, no network, no Postgres. Run from the app
directory with::

    python -m unittest test_approval -v

The suite installs a fake database by monkeypatching ``db.query`` /
``db.execute`` / ``db.tx`` (and the names ``approval`` imported from ``db``),
so no connection is ever opened. When the real psycopg driver is not installed
(e.g. the plain host Python), a stub module is registered before ``db`` is
imported; the fake DB is what the functions actually call either way.

Covers: snapshot determinism/canonicalisation, request_approval, decide (all
statuses + expiry), is_valid fail-closed behaviour, expire_stale, and the
workspace predicate on every emitted statement. Fixtures use fake content, no
secrets and no production data.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import pathlib
import sys
import types
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest import mock

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import approval  # noqa: E402  (after the psycopg stub)
import db  # noqa: E402

WS = db.WS


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


class FakeCursor:
    """Minimal dict-row cursor: execute() + fetchone()/fetchall()/rowcount."""

    def __init__(self, fake: "FakeDB", ws: str):
        self._fake = fake
        self._ws = ws
        self._rows: list[dict] = []
        self.rowcount = -1

    def execute(self, sql, params=()):
        self._fake._record("cursor", self._ws, sql, params)
        self._rows, self.rowcount = self._fake.dispatch(sql, params, self._ws)
        return None

    def fetchone(self):
        return dict(self._rows[0]) if self._rows else None

    def fetchall(self):
        return [dict(row) for row in self._rows]


class FakeDB:
    """In-memory stand-in for db.py covering only approval.py's statements.

    Rows are plain dicts; the SQL is dispatched by shape and parameter order,
    which is exactly the contract approval.py is tested against.
    """

    def __init__(self):
        self.workspace_id = WS
        self.now = _now()
        self.content: dict[str, dict] = {}
        self.approvals: dict[str, dict] = {}
        self.calls: list[dict] = []
        self.fail_queries = False

    # -- patched db API ----------------------------------------------------
    def query(self, ws, sql, params=()):
        self._record("query", ws, sql, params)
        if self.fail_queries:
            raise RuntimeError("fake database unavailable")
        return self.dispatch(sql, params, ws)[0]

    def execute(self, ws, sql, params=()):
        self._record("execute", ws, sql, params)
        if self.fail_queries:
            raise RuntimeError("fake database unavailable")
        return self.dispatch(sql, params, ws)[1]

    @contextlib.contextmanager
    def tx(self, ws):
        self._record("tx", ws, "", ())
        if self.fail_queries:
            raise RuntimeError("fake database unavailable")
        yield FakeCursor(self, ws)

    # -- fixtures ----------------------------------------------------------
    def add_content(
        self,
        *,
        title="Launch post",
        script="Say hello to the new series.",
        channel="x",
        asset_ids=(2, 1),
        meta=None,
        workspace_id=None,
    ) -> dict:
        content_id = str(uuid.uuid4())
        row = {
            "id": content_id,
            "workspace_id": workspace_id or self.workspace_id,
            "title": title,
            "script": script,
            "channel": channel,
            "asset_ids": list(asset_ids),
            "meta": dict(meta or {}),
            "status": "review",
            "created_at": self.now,
            "updated_at": self.now,
        }
        self.content[content_id] = row
        return row

    def add_approval(
        self,
        *,
        content_version_id,
        status="pending",
        snapshot_sha256="0" * 64,
        expires_at=None,
        approval_id=None,
        workspace_id=None,
        note="",
        decided_by=None,
        approved_at=None,
    ) -> dict:
        approval_id = str(approval_id or uuid.uuid4())
        row = {
            "id": approval_id,
            "workspace_id": workspace_id or self.workspace_id,
            "content_version_id": str(content_version_id),
            "status": status,
            "snapshot_sha256": snapshot_sha256,
            "requested_by": "",
            "decided_by": decided_by,
            "note": note,
            "expires_at": expires_at,
            "approved_at": approved_at,
            "created_at": self.now,
            "updated_at": self.now,
        }
        self.approvals[approval_id] = row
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
        return [call for call in self.calls if call["kind"] != "tx"]

    # -- SQL dispatch ------------------------------------------------------
    def dispatch(self, sql, params, ws):
        normalized = " ".join(str(sql).split()).lower()
        if "insert into approval" in normalized:
            return [self._insert_approval(params)], 1
        if normalized.startswith("select") and "from approval" in normalized:
            rows = self._select_approval(params)
            if "as practice" in normalized:
                for row in rows:
                    content = self.content.get(row["content_version_id"], {})
                    row["practice"] = (content.get("meta") or {}).get("dry_run") is True
            return rows, len(rows)
        if normalized.startswith("select") and "from content_version" in normalized:
            rows = self._select_content(params)
            return rows, len(rows)
        if normalized.startswith("update approval"):
            if "set status = 'expired'" in normalized:
                if "status in ('pending', 'approved')" in normalized:
                    return [], self._expire_stale(params)
                if "and id = %s::uuid" in normalized:
                    return [], self._expire_one(params)
            if "decided_by = %s" in normalized:
                rows = self._decide(params)
                return rows, len(rows)
        raise AssertionError(f"FakeDB: unexpected SQL: {normalized[:160]}")

    def _select_content(self, params) -> list[dict]:
        ws, content_id = params[0], params[1]
        row = self.content.get(str(content_id))
        if row is None or row.get("workspace_id") != ws:
            return []
        return [dict(row)]

    def _select_approval(self, params) -> list[dict]:
        ws, approval_id = params[0], params[1]
        row = self.approvals.get(str(approval_id))
        if row is None or row.get("workspace_id") != ws:
            return []
        return [dict(row)]

    def _insert_approval(self, params) -> dict:
        ws, content_id, digest, ttl = params[0], params[1], params[2], params[3]
        approval_id = str(uuid.uuid4())
        row = {
            "id": approval_id,
            "workspace_id": ws,
            "content_version_id": content_id,
            "status": "pending",
            "snapshot_sha256": digest,
            "requested_by": "",
            "decided_by": None,
            "note": "",
            "expires_at": self.now + timedelta(minutes=int(ttl)),
            "approved_at": None,
            "created_at": self.now,
            "updated_at": self.now,
        }
        self.approvals[approval_id] = row
        return dict(row)

    def _decide(self, params) -> list[dict]:
        decision, decider, note, ws, approval_id = params
        row = self.approvals.get(str(approval_id))
        if row is None or row.get("workspace_id") != ws:
            return []
        if row.get("status") != "pending":  # SQL guard: status = 'pending'
            return []
        row.update(
            {
                "status": decision,
                "decided_by": decider,
                "note": note,
                "approved_at": _now(),
                "updated_at": _now(),
            }
        )
        return [dict(row)]

    def _expire_one(self, params) -> int:
        ws, approval_id = params[0], params[1]
        row = self.approvals.get(str(approval_id))
        if row is None or row.get("workspace_id") != ws:
            return 0
        if row.get("status") != "pending":
            return 0
        row["status"] = "expired"
        row["updated_at"] = _now()
        return 1

    def _expire_stale(self, params) -> int:
        ws = params[0]
        now = _now()
        changed = 0
        for row in self.approvals.values():
            if row.get("workspace_id") != ws:
                continue
            if row.get("status") not in ("pending", "approved"):
                continue
            expires_at = row.get("expires_at")
            if expires_at is None:
                continue
            if _aware(expires_at) <= now:
                row["status"] = "expired"
                row["updated_at"] = now
                changed += 1
        return changed


class StoreTestCase(unittest.TestCase):
    """Base: install the fake DB on both db and the names approval imported."""

    def setUp(self):
        self.fake = FakeDB()
        self._patches = [
            mock.patch.object(db, "query", self.fake.query),
            mock.patch.object(db, "execute", self.fake.execute),
            mock.patch.object(db, "tx", self.fake.tx),
            mock.patch.object(approval, "query", self.fake.query),
            mock.patch.object(approval, "execute", self.fake.execute),
            mock.patch.object(approval, "tx", self.fake.tx),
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

    @staticmethod
    def snapshot_of(content_row: dict) -> str:
        """Snapshot a fake content row exactly as the module is expected to."""
        meta = content_row.get("meta") or {}
        return approval.snapshot_sha256(
            {
                "title": content_row["title"],
                "script": content_row["script"],
                "channel": content_row["channel"],
                "due_at": meta.get("due_at"),
                "asset_ids": content_row["asset_ids"],
                "visibility": meta.get("visibility"),
                "category": meta.get("category"),
            }
        )


# ---------------------------------------------------------------------------
# snapshot_sha256
# ---------------------------------------------------------------------------
BASE_CONTENT = {
    "title": "Launch post",
    "script": "Say hello to the new series.",
    "channel": "x",
    "due_at": "2026-12-01T09:00:00+00:00",
    "asset_ids": [2, 1],
    "visibility": "private",
    "category": "launch",
}


class SnapshotTests(unittest.TestCase):
    def test_digest_is_stable_hex(self):
        first = approval.snapshot_sha256(BASE_CONTENT)
        second = approval.snapshot_sha256(dict(BASE_CONTENT))
        self.assertEqual(first, second)
        self.assertRegex(first, r"^[0-9a-f]{64}$")

    def test_canonical_json_sorted_compact_unicode(self):
        content = {
            "title": "مرحبا",
            "script": "line one\nline two",
            "channel": "x",
            "due_at": BASE_CONTENT["due_at"],
            "asset_ids": [3, 1],
            "visibility": "public",
            "category": None,
        }
        payload = {
            "title": "مرحبا",
            "script": "line one\nline two",
            "channel": "x",
            "due_at": "2026-12-01T09:00:00+00:00",
            "asset_ids": [1, 3],
            "visibility": "public",
            "category": None,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        self.assertIn("مرحبا", canonical)  # ensure_ascii=False really is in play
        self.assertNotIn(": ", canonical)
        self.assertNotIn(", ", canonical)
        self.assertEqual(
            approval.snapshot_sha256(content),
            hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        )

    def test_asset_order_does_not_change_hash(self):
        a = dict(BASE_CONTENT, asset_ids=[1, 2, 3])
        b = dict(BASE_CONTENT, asset_ids=[3, 1, 2])
        c = dict(BASE_CONTENT, asset_ids=["3", 1, "2"])  # integer-like strings coerce
        self.assertEqual(approval.snapshot_sha256(a), approval.snapshot_sha256(b))
        self.assertEqual(approval.snapshot_sha256(a), approval.snapshot_sha256(c))

    def test_each_approved_field_changes_hash(self):
        base = approval.snapshot_sha256(BASE_CONTENT)
        variants = {
            "title": dict(BASE_CONTENT, title="Other title"),
            "script": dict(BASE_CONTENT, script=""),
            "channel": dict(BASE_CONTENT, channel="linkedin"),
            "due_at": dict(BASE_CONTENT, due_at=None),
            "asset_ids": dict(BASE_CONTENT, asset_ids=[1, 2, 3]),
            "visibility": dict(BASE_CONTENT, visibility="public"),
            "category": dict(BASE_CONTENT, category=None),
        }
        self.assertEqual(set(variants), set(approval.SNAPSHOT_FIELDS))
        for field, variant in variants.items():
            with self.subTest(field=field):
                self.assertNotEqual(base, approval.snapshot_sha256(variant))

    def test_volatile_and_unknown_fields_are_ignored(self):
        noisy = dict(BASE_CONTENT)
        noisy.update(
            {
                "id": "11111111-1111-4111-8111-111111111111",
                "workspace_id": WS,
                "content_version_id": "22222222-2222-4222-8222-222222222222",
                "status": "approved",
                "created_at": "2026-11-01T00:00:00+00:00",
                "updated_at": "2026-11-02T00:00:00+00:00",
                "approved_at": "2026-11-03T00:00:00+00:00",
                "note": "internal",
            }
        )
        self.assertEqual(
            approval.snapshot_sha256(BASE_CONTENT),
            approval.snapshot_sha256(noisy),
        )

    def test_datetime_due_at_matches_iso_string(self):
        as_datetime = dict(BASE_CONTENT, due_at=datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc))
        self.assertEqual(
            approval.snapshot_sha256(BASE_CONTENT),
            approval.snapshot_sha256(as_datetime),
        )

    def test_missing_fields_normalise_like_empty_values(self):
        empty = approval.snapshot_sha256({})
        explicit = approval.snapshot_sha256(
            {
                "title": None,
                "script": "",
                "channel": None,
                "due_at": "",
                "asset_ids": [],
                "visibility": None,
                "category": None,
            }
        )
        self.assertEqual(empty, explicit)

    def test_requires_a_mapping(self):
        for bad in (None, [], "title=launch", 7):
            with self.subTest(value=type(bad).__name__):
                with self.assertRaises(TypeError):
                    approval.snapshot_sha256(bad)  # type: ignore[arg-type]

    def test_asset_ids_reject_text_and_booleans(self):
        for bad in ("1,2", b"1,2", [True], ["x"]):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(TypeError):
                    approval.snapshot_sha256(dict(BASE_CONTENT, asset_ids=bad))

    def test_field_set_contract(self):
        self.assertEqual(
            set(approval.SNAPSHOT_FIELDS),
            {"title", "script", "channel", "due_at", "asset_ids", "visibility", "category"},
        )
        self.assertEqual(approval.VOLATILE_FIELDS, {"created_at", "updated_at"})
        self.assertFalse(set(approval.HASHED_FIELDS) & approval.VOLATILE_FIELDS)


# ---------------------------------------------------------------------------
# request_approval
# ---------------------------------------------------------------------------
class RequestApprovalTests(StoreTestCase):
    def test_practice_draft_cannot_request_approval(self):
        content = self.fake.add_content(meta={"dry_run": True})
        with self.assertRaisesRegex(ValueError, "only accept feedback"):
            approval.request_approval(content["id"])

    def _expected_snapshot(self, meta=None):
        meta = dict(meta or {})
        return approval.snapshot_sha256(
            {
                "title": "Launch post",
                "script": "Say hello to the new series.",
                "channel": "x",
                "due_at": meta.get("due_at"),
                "asset_ids": [1, 2],
                "visibility": meta.get("visibility"),
                "category": meta.get("category"),
            }
        )

    def test_returns_contract_and_inserts_pending_row(self):
        content = self.fake.add_content()

        result = approval.request_approval(content["id"])

        self.assertEqual(set(result), {"approval_id", "snapshot_sha256", "expires_at"})
        self.assertEqual(str(uuid.UUID(result["approval_id"])), result["approval_id"])
        self.assertEqual(result["snapshot_sha256"], self._expected_snapshot())
        self.assertRegex(result["snapshot_sha256"], r"^[0-9a-f]{64}$")

        row = self.fake.approvals[result["approval_id"]]
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["workspace_id"], WS)
        self.assertEqual(row["content_version_id"], content["id"])
        self.assertEqual(row["snapshot_sha256"], result["snapshot_sha256"])
        self.assertIsNotNone(row["expires_at"])
        self.assert_workspace_scoped()

    def test_default_ttl_is_one_day(self):
        content = self.fake.add_content()
        result = approval.request_approval(content["id"])
        expected = self.fake.now + timedelta(minutes=1440)
        delta = abs(_aware(result["expires_at"]) - expected).total_seconds()
        self.assertLess(delta, 10)

    def test_custom_ttl(self):
        content = self.fake.add_content()
        result = approval.request_approval(content["id"], ttl_minutes=30)
        expected = self.fake.now + timedelta(minutes=30)
        delta = abs(_aware(result["expires_at"]) - expected).total_seconds()
        self.assertLess(delta, 10)

    def test_meta_due_at_and_labels_are_hashed(self):
        meta = {
            "due_at": "2026-12-01T09:00:00+00:00",
            "visibility": "private",
            "category": "launch",
        }
        content = self.fake.add_content(meta=meta)
        result = approval.request_approval(content["id"])
        self.assertEqual(result["snapshot_sha256"], self._expected_snapshot(meta))

    def test_explicit_due_at_overrides_meta_for_the_snapshot(self):
        meta = {"due_at": "2026-12-01T09:00:00+00:00"}
        content = self.fake.add_content(meta=meta)

        default = approval.request_approval(content["id"])
        overridden = approval.request_approval(
            content["id"], due_at=datetime(2027, 1, 1, tzinfo=timezone.utc)
        )

        self.assertEqual(default["snapshot_sha256"], self._expected_snapshot(meta))
        self.assertNotEqual(default["snapshot_sha256"], overridden["snapshot_sha256"])
        expected = approval.snapshot_sha256(
            {
                "title": "Launch post",
                "script": "Say hello to the new series.",
                "channel": "x",
                "due_at": "2027-01-01T00:00:00+00:00",
                "asset_ids": [1, 2],
                "visibility": None,
                "category": None,
            }
        )
        self.assertEqual(overridden["snapshot_sha256"], expected)

    def test_missing_content_raises_and_inserts_nothing(self):
        with self.assertRaises(ValueError):
            approval.request_approval(str(uuid.uuid4()))
        self.assertFalse(
            [call for call in self.fake.statements() if "insert into approval" in call["sql"]]
        )

    def test_blank_or_malformed_content_id_raises(self):
        for bad in ("", None, "not-a-uuid"):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(ValueError):
                    approval.request_approval(bad)  # type: ignore[arg-type]

    def test_invalid_ttl_raises(self):
        content = self.fake.add_content()
        for bad in (0, -5, "soon", True):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(ValueError):
                    approval.request_approval(content["id"], ttl_minutes=bad)  # type: ignore[arg-type]

    def test_other_workspace_content_is_invisible(self):
        content = self.fake.add_content(workspace_id=str(uuid.uuid4()))
        with self.assertRaises(ValueError):
            approval.request_approval(content["id"])


# ---------------------------------------------------------------------------
# decide
# ---------------------------------------------------------------------------
class DecideTests(StoreTestCase):
    def test_pending_approval_for_practice_draft_cannot_be_decided(self):
        content, row = self._pending()
        content["meta"]["dry_run"] = True
        with self.assertRaisesRegex(ValueError, "only accept feedback"):
            approval.decide(row["id"], True)

    def _pending(self, expires_at=None, **kwargs):
        content = self.fake.add_content()
        row = self.fake.add_approval(
            content_version_id=content["id"],
            expires_at=expires_at if expires_at is not None else _now() + timedelta(hours=1),
            **kwargs,
        )
        return content, row

    def test_approve_returns_updated_row(self):
        _content, row = self._pending()
        result = approval.decide(row["id"], approved=True, note="looks good")

        self.assertEqual(result["id"], row["id"])
        self.assertEqual(result["status"], "approved")
        self.assertEqual(result["decided_by"], "owner")
        self.assertEqual(result["note"], "looks good")
        self.assertIsNotNone(result["approved_at"])
        self.assertEqual(self.fake.approvals[row["id"]]["status"], "approved")
        self.assert_workspace_scoped()

    def test_reject_with_explicit_decider(self):
        _content, row = self._pending()
        result = approval.decide(row["id"], approved=False, note="off brand", decided_by="alice")
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["decided_by"], "alice")
        self.assertEqual(result["note"], "off brand")
        self.assertIsNotNone(result["approved_at"])  # decision timestamp, per contract

    def test_defaults(self):
        _content, row = self._pending()
        result = approval.decide(row["id"], approved=True)
        self.assertEqual(result["decided_by"], "owner")
        self.assertEqual(result["note"], "")

    def test_missing_approval_raises(self):
        with self.assertRaises(ValueError):
            approval.decide(str(uuid.uuid4()), approved=True)
        self.assertFalse(
            [call for call in self.fake.statements() if call["sql"].lower().startswith("update approval")]
        )

    def test_malformed_approval_id_raises_value_error(self):
        with self.assertRaises(ValueError):
            approval.decide("not-a-uuid", approved=True)

    def test_non_pending_approval_raises(self):
        content = self.fake.add_content()
        for status in ("approved", "rejected", "expired", "revoked"):
            with self.subTest(status=status):
                row = self.fake.add_approval(
                    content_version_id=content["id"],
                    status=status,
                    expires_at=_now() + timedelta(hours=1),
                )
                with self.assertRaises(ValueError):
                    approval.decide(row["id"], approved=True)
                self.assertEqual(self.fake.approvals[row["id"]]["status"], status)

    def test_expired_pending_is_marked_then_raises(self):
        _content, row = self._pending(expires_at=_now() - timedelta(hours=1))

        with self.assertRaises(ValueError) as raised:
            approval.decide(row["id"], approved=True)
        self.assertIn("expired", str(raised.exception))

        stored = self.fake.approvals[row["id"]]
        self.assertEqual(stored["status"], "expired")  # marked, not silently left pending
        self.assertIsNone(stored["decided_by"])
        self.assertFalse(
            [call for call in self.fake.statements() if "set status = %s" in call["sql"].lower()]
        )

    def test_approved_must_be_boolean(self):
        _content, row = self._pending()
        for bad in ("yes", None, 2):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(TypeError):
                    approval.decide(row["id"], approved=bad)  # type: ignore[arg-type]
        self.assertEqual(self.fake.approvals[row["id"]]["status"], "pending")

    def test_other_workspace_approval_is_invisible(self):
        content = self.fake.add_content()
        row = self.fake.add_approval(
            content_version_id=content["id"],
            workspace_id=str(uuid.uuid4()),
            expires_at=_now() + timedelta(hours=1),
        )
        with self.assertRaises(ValueError):
            approval.decide(row["id"], approved=True)

    def test_only_one_decision_wins(self):
        _content, row = self._pending()
        approval.decide(row["id"], approved=True)
        with self.assertRaises(ValueError):
            approval.decide(row["id"], approved=False)
        self.assertEqual(self.fake.approvals[row["id"]]["status"], "approved")


# ---------------------------------------------------------------------------
# is_valid
# ---------------------------------------------------------------------------
class IsValidTests(StoreTestCase):
    def test_practice_marker_invalidates_even_a_preexisting_approval(self):
        content, row = self._approved()
        content["meta"]["dry_run"] = True
        self.assertFalse(approval.is_valid(row["id"]))

    def _approved(self, *, expires_at=None, status="approved", snapshot=None, workspace_id=None):
        content = self.fake.add_content(
            meta={"visibility": "private", "category": "launch"}
        )
        digest = snapshot if snapshot is not None else self.snapshot_of(content)
        row = self.fake.add_approval(
            content_version_id=content["id"],
            status=status,
            snapshot_sha256=digest,
            expires_at=expires_at,
            workspace_id=workspace_id,
        )
        return content, row

    def test_approved_unchanged_content_is_valid(self):
        _content, row = self._approved(expires_at=_now() + timedelta(hours=1))
        self.assertTrue(approval.is_valid(row["id"]))
        self.assert_workspace_scoped()

    def test_no_expiry_means_never_expires(self):
        _content, row = self._approved(expires_at=None)
        self.assertTrue(approval.is_valid(row["id"]))

    def test_missing_or_malformed_ids_are_false(self):
        for bad in (str(uuid.uuid4()), "", None, "nope"):
            with self.subTest(value=repr(bad)):
                self.assertFalse(approval.is_valid(bad))  # type: ignore[arg-type]

    def test_only_approved_status_is_valid(self):
        content = self.fake.add_content()
        for status in ("pending", "rejected", "expired", "revoked"):
            with self.subTest(status=status):
                row = self.fake.add_approval(
                    content_version_id=content["id"],
                    status=status,
                    snapshot_sha256=self.snapshot_of(content),
                    expires_at=_now() + timedelta(hours=1),
                )
                self.assertFalse(approval.is_valid(row["id"]))

    def test_expired_approval_is_invalid(self):
        _content, row = self._approved(expires_at=_now() - timedelta(seconds=1))
        self.assertFalse(approval.is_valid(row["id"]))

    def test_content_edit_invalidates(self):
        content, row = self._approved(expires_at=_now() + timedelta(hours=1))
        content["title"] = "Edited after approval"
        self.assertFalse(approval.is_valid(row["id"]))

    def test_asset_reordering_does_not_invalidate(self):
        content, row = self._approved(expires_at=_now() + timedelta(hours=1))
        content["asset_ids"] = list(reversed(content["asset_ids"]))
        self.assertTrue(approval.is_valid(row["id"]))

    def test_deleted_content_is_invalid(self):
        content, row = self._approved(expires_at=_now() + timedelta(hours=1))
        del self.fake.content[content["id"]]
        self.assertFalse(approval.is_valid(row["id"]))

    def test_tampered_snapshot_is_invalid(self):
        _content, row = self._approved(
            expires_at=_now() + timedelta(hours=1), snapshot="f" * 64
        )
        self.assertFalse(approval.is_valid(row["id"]))

    def test_other_workspace_approval_is_invalid(self):
        _content, row = self._approved(
            expires_at=_now() + timedelta(hours=1), workspace_id=str(uuid.uuid4())
        )
        self.assertFalse(approval.is_valid(row["id"]))

    def test_database_error_fails_closed(self):
        content = self.fake.add_content()
        row = self.fake.add_approval(
            content_version_id=content["id"],
            status="approved",
            snapshot_sha256=self.snapshot_of(content),
            expires_at=_now() + timedelta(hours=1),
        )
        self.fake.fail_queries = True
        with self.assertLogs("approval", level="WARNING"):
            self.assertFalse(approval.is_valid(row["id"]))


# ---------------------------------------------------------------------------
# expire_stale
# ---------------------------------------------------------------------------
class ExpireStaleTests(StoreTestCase):
    def test_marks_only_stale_pending_and_approved_rows(self):
        content = self.fake.add_content()
        stale_pending = self.fake.add_approval(
            content_version_id=content["id"], status="pending",
            expires_at=_now() - timedelta(hours=2),
        )
        stale_approved = self.fake.add_approval(
            content_version_id=content["id"], status="approved",
            expires_at=_now() - timedelta(minutes=5),
        )
        fresh_pending = self.fake.add_approval(
            content_version_id=content["id"], status="pending",
            expires_at=_now() + timedelta(hours=1),
        )
        rejected_past = self.fake.add_approval(
            content_version_id=content["id"], status="rejected",
            expires_at=_now() - timedelta(hours=1),
        )
        no_expiry = self.fake.add_approval(
            content_version_id=content["id"], status="approved", expires_at=None,
        )
        already_expired = self.fake.add_approval(
            content_version_id=content["id"], status="expired",
            expires_at=_now() - timedelta(hours=1),
        )
        foreign = self.fake.add_approval(
            content_version_id=content["id"],
            workspace_id=str(uuid.uuid4()),
            status="pending",
            expires_at=_now() - timedelta(hours=1),
        )

        changed = approval.expire_stale()

        self.assertEqual(changed, 2)
        self.assertEqual(self.fake.approvals[stale_pending["id"]]["status"], "expired")
        self.assertEqual(self.fake.approvals[stale_approved["id"]]["status"], "expired")
        for untouched in (fresh_pending, rejected_past, no_expiry, already_expired):
            self.assertEqual(
                self.fake.approvals[untouched["id"]]["status"], untouched["status"]
            )
        self.assertEqual(self.fake.approvals[foreign["id"]]["status"], "pending")
        self.assert_workspace_scoped()

    def test_returns_zero_when_nothing_is_stale(self):
        content = self.fake.add_content()
        self.fake.add_approval(
            content_version_id=content["id"], status="pending",
            expires_at=_now() + timedelta(hours=1),
        )
        self.assertEqual(approval.expire_stale(), 0)


# ---------------------------------------------------------------------------
# end to end through the fake: request -> decide -> is_valid -> sweep
# ---------------------------------------------------------------------------
class ApprovalFlowTests(StoreTestCase):
    def test_happy_path_and_invalidation(self):
        content = self.fake.add_content()

        requested = approval.request_approval(content["id"])
        self.assertFalse(approval.is_valid(requested["approval_id"]))  # still pending

        decided = approval.decide(requested["approval_id"], approved=True, note="ship it")
        self.assertEqual(decided["status"], "approved")
        self.assertTrue(approval.is_valid(requested["approval_id"]))

        content["script"] = "Rewrite that was never approved."
        self.assertFalse(approval.is_valid(requested["approval_id"]))

    def test_expired_approval_never_becomes_valid(self):
        content = self.fake.add_content()
        requested = approval.request_approval(content["id"])
        approval.decide(requested["approval_id"], approved=True)

        self.fake.approvals[requested["approval_id"]]["expires_at"] = (
            _now() - timedelta(minutes=1)
        )
        self.assertFalse(approval.is_valid(requested["approval_id"]))
        self.assertEqual(approval.expire_stale(), 1)
        self.assertEqual(
            self.fake.approvals[requested["approval_id"]]["status"], "expired"
        )
        self.assertFalse(approval.is_valid(requested["approval_id"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)

class LearnFromReject(unittest.TestCase):
    def test_owner_reason_becomes_an_avoid_lesson(self):
        import learning
        with mock.patch.object(learning, "add") as add:
            approval._learn_from_reject({"content_version_id": None}, "  too salesy  ", "owner")
            add.assert_called_once()
            self.assertEqual(add.call_args[0][0], "Avoid: too salesy")

    def test_labels_and_non_owner_decisions_are_ignored(self):
        import learning
        with mock.patch.object(learning, "add") as add:
            approval._learn_from_reject({}, "via Telegram", "owner:telegram")
            approval._learn_from_reject({}, "", "owner")
            approval._learn_from_reject({}, "off brand", "system")
            add.assert_not_called()

    def test_a_failing_note_never_breaks_the_decision(self):
        import learning
        with mock.patch.object(learning, "add", side_effect=RuntimeError("db")):
            approval._learn_from_reject({}, "off brand", "owner")
