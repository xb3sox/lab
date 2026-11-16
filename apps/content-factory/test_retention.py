"""Hermetic unit tests for retention.py (stdlib ``unittest``, no Postgres, no real media churn).

Run from the app directory::

    python -m unittest test_retention -v

The host python has no psycopg installed (the app installs it in the container) and these tests
never connect anyway, so a tiny ``psycopg`` stub is registered in ``sys.modules`` before ``db`` is
imported. ``retention.query`` is replaced with an SQL-routing fake, ``retention._now`` with a fixed
clock, and every file operation happens inside a temporary MEDIA directory. Deleting is only ever
exercised against those temp files; the real ``/media`` is never touched.

What is covered: plan classification (referenced via asset / content_version.meta / jobs.payload /
publication, referenced subtitle companions, old vs recent orphans, protected patterns,
symlinks, unreadable entries), the 500-entry report cap, dry-run vs real apply, the per-run limit,
limit 0, the two-phase reference reload (a reference written after the scan wins), mtime/size
change refusal, delete-failure reporting, fail-closed behaviour for a broken reference scan or
unparsable JSON, root validation, ``describe``, ``cleanup_job`` re-arm/never-raise behaviour, and
the "no SQL writes + explicit job registration only" invariants.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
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
import retention  # noqa: E402

WS = db.WS
#: Fixed epoch the module clock is pinned to (2030-03-17T17:46:40Z); nothing else depends on it.
FIXED_NOW = 1_900_000_000.0
FIXED_DATETIME = dt.datetime(2030, 3, 17, 17, 46, 40, tzinfo=dt.timezone.utc)

#: Captured at import time: importing retention.py must not register a job kind.
CLEANUP_HANDLER_AT_IMPORT = jobs._handler(retention.CLEANUP_JOB_KIND)


# --------------------------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------------------------


class FakeDB:
    """SQL-routing stand-in for ``retention.query`` (the module never executes writes)."""

    def __init__(self):
        self.assets: list[dict] = []
        self.assets_plan: list[list[dict]] | None = None
        self.asset_calls = 0
        self.meta: list = []           # str (JSON text) / dict / list
        self.payloads: list = []       # str (JSON text) / dict / list
        self.publications: list[dict] = []
        self.errors: dict = {}
        self.queries: list = []

    # -- fixtures -----------------------------------------------------------------------
    def asset(self, file: str, asset_id: int = 1) -> None:
        self.assets.append({"id": asset_id, "file": file})

    def meta_row(self, value, content_id: int = 1) -> None:
        self.meta.append({"id": content_id, "value": value})

    def payload(self, value, job_id: int = 1) -> None:
        self.payloads.append({"id": job_id, "value": value})

    def publication(self, provider_id=None, external_url=None, publication_id: int = 1) -> None:
        self.publications.append(
            {"id": publication_id, "provider_id": provider_id, "external_url": external_url}
        )

    # -- db surface ---------------------------------------------------------------------
    def query(self, ws, sql, params=()):
        self.queries.append((ws, sql, tuple(params)))
        if sql in self.errors:
            raise self.errors[sql]
        if sql == retention.SELECT_ASSET_FILES_SQL:
            return self._asset_rows()
        if sql == retention.SELECT_CONTENT_META_SQL:
            return [self._file_json_row(row, "meta_text") for row in self.meta]
        if sql == retention.SELECT_JOB_PAYLOADS_SQL:
            return [self._file_json_row(row, "payload_text") for row in self.payloads]
        if sql == retention.SELECT_PUBLICATION_REFS_SQL:
            return [dict(row) for row in self.publications]
        raise AssertionError(f"unexpected query in a retention test: {sql.strip()[:90]!r}")

    def execute(self, ws, sql, params=()):  # pragma: no cover - retention must never call it
        raise AssertionError("retention must not execute write SQL")

    # -- internals ----------------------------------------------------------------------
    def _asset_rows(self):
        if self.assets_plan is not None:
            index = min(self.asset_calls, len(self.assets_plan) - 1)
            self.asset_calls += 1
            return [dict(row) for row in self.assets_plan[index]]
        return [dict(row) for row in self.assets]

    @staticmethod
    def _file_json_row(row, key):
        value = row["value"]
        text = value if isinstance(value, str) else json.dumps(value)
        return {"id": row["id"], key: text}

    def statements(self):
        return [sql for (_ws, sql, _params) in self.queries]


def _empty_refs() -> retention._References:
    return retention._References()


# --------------------------------------------------------------------------------------------
# Base test case: temp MEDIA + fake DB + fixed clock
# --------------------------------------------------------------------------------------------


class RetentionCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="retention-test-")
        self.root = pathlib.Path(self._tmp.name)
        self.db = FakeDB()
        self._orig_query = retention.query
        self._orig_now = retention._now
        retention.query = self.db.query
        retention._now = lambda: FIXED_NOW

    def tearDown(self):
        retention.query = self._orig_query
        retention._now = self._orig_now
        self._tmp.cleanup()

    # -- helpers ------------------------------------------------------------------------
    def make_file(self, rel: str, age_days: float = 0.0, data: bytes = b"x") -> pathlib.Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        timestamp = FIXED_NOW - float(age_days) * 86400.0
        os.utime(path, (timestamp, timestamp))
        return path

    def plan(self, days: int = 30) -> dict:
        return retention.plan(days=days, root=str(self.root))

    def apply(self, days: int = 30, dry_run: bool = True, limit: int = 200) -> dict:
        return retention.apply(
            days=days, dry_run=dry_run, limit=limit, root=str(self.root)
        )


# --------------------------------------------------------------------------------------------
# plan(): classification
# --------------------------------------------------------------------------------------------


class PlanClassificationTests(RetentionCase):
    def build_fixture(self):
        db_ = self.db

        # referenced: asset.file (plain name)
        self.make_file("ref_asset.png", age_days=90)
        db_.asset("ref_asset.png")

        # referenced: asset.file with a media-relative subdirectory
        self.make_file("renders/ref_path.png", age_days=90)
        db_.asset("renders/ref_path.png", asset_id=2)

        # referenced: nested content_version.meta strings (render / render_meta / subtitles)
        self.make_file("renders/ref_meta.mp4", age_days=90)
        self.make_file("renders/ref_meta.srt", age_days=90)
        db_.meta_row(
            {
                "render": "renders/ref_meta.mp4",
                "render_meta": {"audio": "renders/ref_meta.wav",
                                "subtitles": {"file": "renders/ref_meta.srt"}},
                "render_status": "ready",
            }
        )

        # referenced: jobs payload JSON text
        self.make_file("music_ref.flac", age_days=90)
        db_.payload({"file": "music_ref.flac", "content_version_id": "x"})

        # referenced: publication external_url basename (and a provider id that is not a file)
        self.make_file("pub_ref.png", age_days=90)
        db_.publication(provider_id="buf-post-1", external_url="https://cdn.example/pub_ref.png")

        # referenced: a basename embedded inside prose in meta ("string match on basenames")
        self.make_file("embedded.png", age_days=90)
        db_.meta_row({"note": "archived: embedded.png (owner asked to keep the original)"}, content_id=2)

        # orphans / recent / protected / smoke residue
        self.make_file("old_orphan.bin", age_days=40, data=b"12345")
        self.make_file("subdir/nested_old.bin", age_days=40, data=b"ab")
        self.make_file("recent_orphan.bin", age_days=1)
        self.make_file(".env", age_days=400, data=b"SECRET=1")
        self.make_file("api.pem", age_days=400, data=b"-----BEGIN-----")
        self.make_file("tts-smoke.wav", age_days=40, data=b"sm")
        self.make_file("music-smoke.flac", age_days=1, data=b"sm2")

    def test_classification_counts_and_lists(self):
        self.build_fixture()
        report = self.plan(days=30)

        # 14 regular files: 7 referenced + 3 old orphans + 2 recent + 2 protected.
        self.assertEqual(report["scanned"], 14)
        self.assertEqual(report["referenced"], 7)
        self.assertEqual(report["orphan_older_than"], 3)  # old_orphan, nested, tts-smoke
        self.assertEqual(report["keep_recent"], 2)        # recent_orphan, music-smoke
        self.assertEqual(report["protected_count"], 2)    # .env, api.pem
        self.assertEqual(report["unreadable_count"], 0)
        self.assertEqual(report["days"], 30)
        self.assertTrue(report["root"].endswith(str(self.root.name)))

        orphan_files = [entry["file"] for entry in report["orphans"]]
        self.assertEqual(
            orphan_files, ["old_orphan.bin", "subdir/nested_old.bin", "tts-smoke.wav"]
        )
        self.assertEqual(report["orphans"][0]["size"], 5)
        self.assertAlmostEqual(report["orphans"][0]["age_days"], 40.0, places=2)
        self.assertEqual(report["orphan_reclaimable_bytes"], 5 + 2 + 2)
        self.assertEqual(report["smoke_candidates"], 1)

        protected = {entry["file"]: entry["reason"] for entry in report["protected"]}
        self.assertIn("protected pattern", protected[".env"])
        self.assertIn("protected pattern", protected["api.pem"])

        # No directory ever appears in the orphan/protected lists.
        for entry in report["orphans"] + report["protected"]:
            self.assertFalse((self.root / entry["file"]).is_dir())

    def test_plan_never_touches_anything(self):
        self.make_file("old.bin", age_days=40)
        self.db.asset("keep.png")
        self.make_file("keep.png", age_days=90)
        before = sorted(path.relative_to(self.root).as_posix()
                        for path in self.root.rglob("*") if path.is_file())
        report = self.plan()
        after = sorted(path.relative_to(self.root).as_posix()
                       for path in self.root.rglob("*") if path.is_file())
        self.assertEqual(before, after)
        self.assertEqual(report["orphan_older_than"], 1)

    def test_plan_only_issues_selects_and_module_has_no_write_helper(self):
        self.make_file("a.bin", age_days=40)
        self.plan()
        self.assertTrue(self.db.queries)
        for statement in self.db.statements():
            lowered = " ".join(statement.split()).lower()
            self.assertTrue(lowered.startswith("select"), lowered[:60])
            for verb in ("insert ", "update ", "delete ", "drop ", "truncate ", "alter "):
                self.assertNotIn(verb, lowered)
        # retention imports only db.query; there is no write path to abuse.
        self.assertFalse(hasattr(retention, "execute"))

    def test_asset_relative_path_and_absolute_meta_path_both_match(self):
        self.make_file("renders/abc.mp4", age_days=90)
        self.db.asset("renders/abc.mp4")
        self.make_file("renders/def.mp4", age_days=90)
        self.db.meta_row({"render": "/media/renders/def.mp4"})
        report = self.plan()
        self.assertEqual(report["referenced"], 2)
        self.assertEqual(report["orphan_older_than"], 0)

    def test_windows_style_meta_path_matches_basename(self):
        self.make_file("renders/win.mp4", age_days=90)
        self.db.meta_row(
            {"render": "D:\\\\lab-data\\\\media\\\\content-factory\\\\renders\\\\win.mp4"}
        )
        report = self.plan()
        self.assertEqual(report["referenced"], 1)
        self.assertEqual(report["orphan_older_than"], 0)

    def test_days_zero_makes_any_orphan_eligible(self):
        self.make_file("half_day.bin", age_days=0.5)
        report = self.plan(days=0)
        self.assertEqual(report["orphan_older_than"], 1)

    def test_recent_orphan_is_kept_by_default_window(self):
        self.make_file("new.bin", age_days=2)
        report = self.plan(days=30)
        self.assertEqual(report["orphan_older_than"], 0)
        self.assertEqual(report["keep_recent"], 1)
        self.assertEqual(report["orphans"], [])


class PlanCapTests(RetentionCase):
    def test_orphan_list_is_capped_but_counts_are_exact(self):
        for index in range(505):
            self.make_file(f"cap_{index:03d}.bin", age_days=40, data=b"x")
        report = self.plan(days=30)
        self.assertEqual(report["orphan_older_than"], 505)
        self.assertEqual(len(report["orphans"]), retention.MAX_PLAN_ORPHANS)
        self.assertTrue(report["orphans_truncated"])
        self.assertEqual(report["orphan_reclaimable_bytes"], 505)


# --------------------------------------------------------------------------------------------
# plan(): reference safety edge cases
# --------------------------------------------------------------------------------------------


class ReferenceSafetyTests(RetentionCase):
    def test_srt_kept_while_same_stem_video_exists(self):
        self.make_file("renders/a.mp4", age_days=40, data=b"v" * 10)
        self.make_file("renders/a.srt", age_days=40, data=b"1\n00:00 --> 00:01\nhi\n")
        report = self.plan()
        self.assertEqual(report["referenced"], 1)          # the .srt companion
        self.assertEqual(
            [entry["file"] for entry in report["orphans"]], ["renders/a.mp4"]
        )

        result = self.apply(dry_run=False)
        self.assertEqual(result["deleted"], 1)
        self.assertFalse((self.root / "renders" / "a.mp4").exists())
        self.assertTrue((self.root / "renders" / "a.srt").exists())

        # With the video gone and no DB reference, the subtitle is a normal old orphan now.
        second = self.plan()
        self.assertEqual([entry["file"] for entry in second["orphans"]], ["renders/a.srt"])

    def test_srt_kept_when_companion_video_is_referenced_but_absent(self):
        self.make_file("renders/x.srt", age_days=40)
        self.db.meta_row({"render": "renders/x.mp4"})
        report = self.plan()
        self.assertEqual(report["referenced"], 1)
        self.assertEqual(report["orphan_older_than"], 0)

    def test_srt_without_companion_is_ordinary_orphan(self):
        self.make_file("renders/lonely.srt", age_days=40)
        report = self.plan()
        self.assertEqual(report["referenced"], 0)
        self.assertEqual([entry["file"] for entry in report["orphans"]], ["renders/lonely.srt"])

    def test_embedded_basename_in_meta_prose_is_conservative(self):
        self.make_file("prose.png", age_days=200)
        self.db.meta_row({"note": "please keep prose.png; it is the approved cover"})
        report = self.plan()
        self.assertEqual(report["referenced"], 1)
        self.assertEqual(report["orphan_older_than"], 0)

    def test_meta_list_and_scalar_values_are_walked(self):
        self.make_file("listed.png", age_days=90)
        self.make_file("nested.flac", age_days=90)
        self.db.meta_row(
            {"tags": ["listed.png", {"deep": {"file": "nested.flac"}}], "count": 3}
        )
        report = self.plan()
        self.assertEqual(report["referenced"], 2)

    def test_publication_provider_id_and_url_path_basename(self):
        self.make_file("provider.png", age_days=90)
        self.make_file("url.png", age_days=90)
        self.db.publication(provider_id="provider.png",
                            external_url="https://cdn.example/a/b/url.png?x=1")
        report = self.plan()
        self.assertEqual(report["referenced"], 2)

    def test_unparsable_content_meta_fails_closed(self):
        self.make_file("orphan.bin", age_days=40)
        self.db.meta = [{"id": 1, "value": "{not valid json"}]
        with self.assertRaises(retention.ReferenceScanError) as raised:
            self.plan()
        self.assertIn("not valid JSON", str(raised.exception))
        # ... and apply refuses as well: the file is still there.
        with self.assertRaises(retention.ReferenceScanError):
            self.apply(dry_run=False)
        self.assertTrue((self.root / "orphan.bin").exists())

    def test_database_failure_fails_closed(self):
        self.make_file("orphan.bin", age_days=40)
        self.db.errors[retention.SELECT_ASSET_FILES_SQL] = RuntimeError("db is down")
        with self.assertRaises(retention.ReferenceScanError) as raised:
            self.plan()
        self.assertIn("refusing to classify files", str(raised.exception))
        with self.assertRaises(retention.ReferenceScanError):
            self.apply(dry_run=False)
        self.assertTrue((self.root / "orphan.bin").exists())

    def test_reference_added_after_scan_is_honoured(self):
        self.make_file("late.png", age_days=90)
        # First asset query (the scan) sees nothing; the pre-delete reload sees the new row.
        self.db.assets_plan = [[], [{"id": 7, "file": "late.png"}]]
        result = self.apply(dry_run=False)
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["skipped"], 1)
        self.assertTrue((self.root / "late.png").exists())
        self.assertEqual(self.db.asset_calls, 2)


# --------------------------------------------------------------------------------------------
# apply(): dry-run / real / limit / protection / failure handling
# --------------------------------------------------------------------------------------------


class ApplyTests(RetentionCase):
    def test_dry_run_is_the_default_and_changes_nothing(self):
        self.make_file("old.bin", age_days=40, data=b"0123456789")
        result = retention.apply(days=30, root=str(self.root))  # dry_run omitted -> True
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["freed_bytes"], 0)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["would_delete"], 1)
        self.assertEqual(result["would_free_bytes"], 10)
        self.assertEqual(result["candidates"], [{"file": "old.bin", "size": 10, "age_days": 40.0}])
        self.assertTrue((self.root / "old.bin").exists())

    def test_real_apply_deletes_only_the_old_orphan(self):
        self.make_file("gfw/keep.png", age_days=400)
        self.db.asset("gfw/keep.png")
        self.make_file("old.bin", age_days=40, data=b"12345")
        self.make_file("recent.bin", age_days=1)
        self.make_file(".env", age_days=400)
        empty_dir = self.root / "renders"
        empty_dir.mkdir()

        result = self.apply(dry_run=False)
        self.assertFalse(result["dry_run"])
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(result["freed_bytes"], 5)
        self.assertEqual(result["skipped"], 0)
        self.assertEqual(result["errors"], [])
        self.assertFalse((self.root / "old.bin").exists())
        self.assertTrue((self.root / "gfw" / "keep.png").exists())
        self.assertTrue((self.root / "recent.bin").exists())
        self.assertTrue((self.root / ".env").exists())
        self.assertTrue(empty_dir.is_dir())  # directories are never deleted

    def test_apply_limit_oldest_first_and_reports_deferred(self):
        self.make_file("age10.bin", age_days=10 + 30)   # 40 days
        self.make_file("age20.bin", age_days=20 + 30)   # 50 days
        self.make_file("age30.bin", age_days=30 + 30)   # 60 days (oldest)
        result = self.apply(dry_run=False, limit=2)
        self.assertEqual(result["deleted"], 2)
        self.assertEqual(result["deferred"], 1)
        self.assertEqual(result["skipped"], 1)
        self.assertFalse((self.root / "age30.bin").exists())
        self.assertFalse((self.root / "age20.bin").exists())
        self.assertTrue((self.root / "age10.bin").exists())  # over the limit this run
        self.assertEqual([item["file"] for item in result["candidates"]],
                         ["age30.bin", "age20.bin"])

    def test_apply_limit_zero_deletes_nothing(self):
        self.make_file("old.bin", age_days=40)
        result = self.apply(dry_run=False, limit=0)
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["deferred"], 1)
        self.assertEqual(result["limit"], 0)
        self.assertTrue((self.root / "old.bin").exists())

    def test_limit_and_days_are_clamped(self):
        result = retention.apply(
            days=10 ** 9, dry_run=True, limit=10 ** 9, root=str(self.root)
        )
        self.assertEqual(result["days"], retention.MAX_DAYS)
        self.assertEqual(result["limit"], retention.MAX_LIMIT)

    def test_invalid_arguments_are_rejected_before_any_scan(self):
        with self.assertRaises(ValueError):
            retention.apply(days=True, root=str(self.root))
        with self.assertRaises(ValueError):
            retention.apply(days=-1, root=str(self.root))
        with self.assertRaises(ValueError):
            retention.apply(limit="many", root=str(self.root))
        with self.assertRaises(ValueError):
            retention.apply(dry_run="maybe", root=str(self.root))

    def test_protected_patterns_survive_a_real_run(self):
        protected = [".env", ".env.production", "id_rsa.pem", "server.key", "state.db"]
        for name in protected:
            self.make_file(name, age_days=400)
        self.make_file("normal.bin", age_days=40)

        report = self.plan()
        self.assertEqual(report["protected_count"], len(protected))
        self.assertEqual(report["orphan_older_than"], 1)

        result = self.apply(dry_run=False)
        self.assertEqual(result["deleted"], 1)
        for name in protected:
            self.assertTrue((self.root / name).exists(), name)
        self.assertFalse((self.root / "normal.bin").exists())

    def test_smoke_residue_is_deletable_once_old(self):
        self.make_file("tts-smoke.wav", age_days=40)
        self.make_file("music-smoke.flac", age_days=40)
        report = self.plan()
        self.assertEqual(report["protected_count"], 0)
        self.assertEqual(report["smoke_candidates"], 2)
        result = self.apply(dry_run=False)
        self.assertEqual(result["deleted"], 2)
        self.assertFalse((self.root / "tts-smoke.wav").exists())
        self.assertFalse((self.root / "music-smoke.flac").exists())

    def test_changed_file_is_not_deleted(self):
        path = self.make_file("volatile.bin", age_days=40, data=b"12345")
        stale_item = {
            "file": "volatile.bin",
            "size": 999,          # does not match the file on disk any more
            "age_days": 40.0,
            "mtime_ns": 1,
            "_path": path,
        }
        report = {"scanned": 1, "referenced": 0, "protected_count": 0}
        original_scan, original_refs = retention._scan, retention._load_references
        retention._scan = lambda days, root=None: (dict(report), [stale_item], _empty_refs(), self.root)
        retention._load_references = _empty_refs
        try:
            result = self.apply(dry_run=False)
        finally:
            retention._scan, retention._load_references = original_scan, original_refs
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["skipped"], 1)
        self.assertTrue(path.exists())

    def test_delete_failure_is_reported_and_does_not_abort_the_run(self):
        self.make_file("first.bin", age_days=40)
        self.make_file("second.bin", age_days=39)
        with mock.patch.object(
            pathlib.Path, "unlink", side_effect=PermissionError(13, "denied")
        ):
            result = self.apply(dry_run=False)
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(len(result["errors"]), 2)
        self.assertEqual(result["errors"][0]["error"], "PermissionError")
        self.assertTrue((self.root / "first.bin").exists())
        self.assertTrue((self.root / "second.bin").exists())

    def test_unreadable_file_is_reported_and_never_deleted(self):
        self.make_file("locked.bin", age_days=40)
        self.make_file("normal.bin", age_days=40)
        real_lstat = os.lstat

        def guarded_lstat(path):
            if pathlib.Path(path).name == "locked.bin":
                raise PermissionError(13, "denied")
            return real_lstat(path)

        with mock.patch.object(os, "lstat", guarded_lstat):
            report = self.plan()
            result = self.apply(dry_run=False)
        self.assertEqual(report["unreadable_count"], 1)
        self.assertEqual(report["unreadable"][0]["file"], "locked.bin")
        self.assertEqual(result["deleted"], 1)  # the readable orphan only
        self.assertTrue((self.root / "locked.bin").exists())
        self.assertFalse((self.root / "normal.bin").exists())

    def test_symlinks_are_reported_and_never_deleted(self):
        target = self.make_file("gfw/keep.png", age_days=400)
        self.db.asset("gfw/keep.png")
        link = self.root / "shortcut.png"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not permitted on this host")
        report = self.plan()
        entries = {entry["file"]: entry["reason"] for entry in report["protected"]}
        self.assertIn("symlink", entries["shortcut.png"])
        result = self.apply(dry_run=False)
        self.assertEqual(result["deleted"], 0)
        self.assertTrue(link.exists() or link.is_symlink())
        self.assertTrue(target.exists())

    def test_apply_report_carries_the_scan_summary(self):
        self.make_file("p/keep.png", age_days=90)
        self.db.asset("p/keep.png")
        self.make_file("p/old.bin", age_days=40)
        result = self.apply(dry_run=False)
        self.assertEqual(result["scanned"], 2)
        self.assertEqual(result["referenced"], 1)
        self.assertEqual(result["eligible"], 1)


# --------------------------------------------------------------------------------------------
# Root validation
# --------------------------------------------------------------------------------------------


class RootValidationTests(RetentionCase):
    def test_missing_root_is_rejected(self):
        missing = self.root / "nope"
        with self.assertRaises(ValueError) as raised:
            retention.plan(days=30, root=str(missing))
        self.assertIn("does not exist", str(raised.exception))

    def test_relative_root_is_rejected(self):
        with self.assertRaises(ValueError) as raised:
            retention.plan(days=30, root="media")
        self.assertIn("absolute", str(raised.exception))

    def test_file_root_is_rejected(self):
        path = self.make_file("not-a-dir.bin", age_days=1)
        with self.assertRaises(ValueError) as raised:
            retention.plan(days=30, root=str(path))
        self.assertIn("not a directory", str(raised.exception))

    def test_apply_raises_before_deleting_on_a_bad_root(self):
        path = self.make_file("not-a-dir.bin", age_days=400)
        with self.assertRaises(ValueError):
            retention.apply(days=30, dry_run=False, root=str(path))
        self.assertTrue(path.exists())

    def test_default_root_comes_from_media_env(self):
        media = self.root / "media-env"
        media.mkdir()
        with mock.patch.dict(os.environ, {retention.MEDIA_DIR_ENV: str(media)}, clear=False):
            info = retention.describe()
            self.assertEqual(info["root"], str(media))


# --------------------------------------------------------------------------------------------
# describe()
# --------------------------------------------------------------------------------------------


class DescribeTests(RetentionCase):
    def test_describe_defaults_are_fail_safe(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            info = retention.describe()
        self.assertEqual(info["days_default"], retention.DEFAULT_DAYS)
        self.assertEqual(info["limit_default"], retention.DEFAULT_LIMIT)
        self.assertTrue(info["dry_run_default"])
        self.assertEqual(info["root"], str(pathlib.Path(retention.DEFAULT_MEDIA_DIR)))
        self.assertIn(".env", info["protected_patterns"])
        self.assertIn("*.srt", info["companion_rule"])
        self.assertEqual(info["cleanup_job_kind"], "cleanup")
        self.assertEqual(info["cleanup_interval_days"], 7)
        self.assertIn("MEDIA_RETENTION_DRY_RUN", info["env"]["dry_run"])
        self.assertIn("dry-run", info["notes"].lower())

    def test_describe_reads_env_overrides(self):
        with mock.patch.dict(
            os.environ,
            {
                retention.MEDIA_DIR_ENV: str(self.root / "env-media"),
                retention.DRY_RUN_ENV: "0",
                retention.DAYS_ENV: "7",
                retention.LIMIT_ENV: "9",
            },
            clear=False,
        ):
            info = retention.describe()
        self.assertEqual(info["root"], str(self.root / "env-media"))
        self.assertFalse(info["dry_run_default"])
        self.assertEqual(info["days_default"], 7)
        self.assertEqual(info["limit_default"], 9)

    def test_describe_treats_an_unknown_dry_run_flag_as_dry_run(self):
        with mock.patch.dict(os.environ, {retention.DRY_RUN_ENV: "maybe"}, clear=False):
            self.assertTrue(retention.describe()["dry_run_default"])


# --------------------------------------------------------------------------------------------
# Import / registration discipline
# --------------------------------------------------------------------------------------------


class RegistrationTests(RetentionCase):
    def test_import_registers_nothing(self):
        self.assertIsNone(CLEANUP_HANDLER_AT_IMPORT)

    def test_register_is_explicit_and_idempotent(self):
        self.assertIsNone(jobs._handler(retention.CLEANUP_JOB_KIND))
        retention.register()
        self.assertIs(jobs._handler(retention.CLEANUP_JOB_KIND), retention.cleanup_job)
        retention.register()
        self.assertIs(jobs._handler(retention.CLEANUP_JOB_KIND), retention.cleanup_job)


# --------------------------------------------------------------------------------------------
# cleanup_job()
# --------------------------------------------------------------------------------------------


class CleanupJobTests(RetentionCase):
    def setUp(self):
        super().setUp()
        self._orig_apply = retention.apply
        self._orig_enqueue = retention.jobs.enqueue
        self._orig_utcnow = retention._utcnow
        self.apply_calls = []
        self.enqueues = []
        self.apply_result = {"deleted": 3, "freed_bytes": 30, "skipped": 1}
        self.apply_error = None
        retention._utcnow = lambda: FIXED_DATETIME

        def fake_apply(**kwargs):
            self.apply_calls.append(kwargs)
            if self.apply_error is not None:
                raise self.apply_error
            return dict(self.apply_result)

        def fake_enqueue(kind, payload, run_after=None):
            self.enqueues.append({"kind": kind, "payload": payload, "run_after": run_after})
            return "job-id"

        retention.apply = fake_apply
        retention.jobs.enqueue = fake_enqueue

    def tearDown(self):
        retention.apply = self._orig_apply
        retention.jobs.enqueue = self._orig_enqueue
        retention._utcnow = self._orig_utcnow
        super().tearDown()

    def test_env_defaults_and_weekly_rearm(self):
        env = {
            retention.DRY_RUN_ENV: "0",
            retention.DAYS_ENV: "10",
            retention.LIMIT_ENV: "5",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            summary = retention.cleanup_job({})
        self.assertEqual(self.apply_calls[0], {"days": 10, "dry_run": False, "limit": 5})
        self.assertEqual(summary["deleted"], 3)
        self.assertEqual(summary["freed_bytes"], 30)
        self.assertEqual(len(self.enqueues), 1)
        self.assertEqual(self.enqueues[0]["kind"], retention.CLEANUP_JOB_KIND)
        self.assertEqual(self.enqueues[0]["payload"], {})
        expected = (FIXED_DATETIME + dt.timedelta(days=7)).isoformat()
        self.assertEqual(self.enqueues[0]["run_after"], expected)
        self.assertEqual(summary["next_run"], expected)

    def test_payload_overrides_the_env_defaults(self):
        retention.cleanup_job({"days": 7, "dry_run": False, "limit": 3})
        self.assertEqual(self.apply_calls[0], {"days": 7, "dry_run": False, "limit": 3})

    def test_bad_payload_falls_back_to_env_defaults(self):
        env = {retention.DRY_RUN_ENV: "1", retention.DAYS_ENV: "", retention.LIMIT_ENV: ""}
        with mock.patch.dict(os.environ, env, clear=False):
            retention.cleanup_job({"days": "not-a-number"})
        self.assertEqual(self.apply_calls[0], {"days": retention.DEFAULT_DAYS, "dry_run": True,
                                               "limit": retention.DEFAULT_LIMIT})

    def test_never_raises_and_still_rearms_after_a_failed_pass(self):
        self.apply_error = RuntimeError("media root vanished")
        summary = retention.cleanup_job({})
        self.assertEqual(summary["deleted"], 0)
        self.assertEqual(summary["freed_bytes"], 0)
        self.assertEqual(len(self.enqueues), 1)

    def test_rearm_failure_does_not_raise(self):
        def broken_enqueue(kind, payload, run_after=None):
            raise RuntimeError("queue unavailable")

        retention.jobs.enqueue = broken_enqueue
        summary = retention.cleanup_job({})
        self.assertIn("next_run", summary)


if __name__ == "__main__":  # pragma: no cover - convenience
    unittest.main(verbosity=2)
