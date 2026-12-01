"""New web app back end: webapi (/api/home, /api/review), spa (/app/*) and the JSON form of the
approve/reject routes. Hermetic: ``query`` is replaced by an in-memory fake that dispatches on SQL
shape, so no connection is ever opened; the SPA is served from a temporary dist directory.

test_creator_ui / test_creator_api replace fastapi with a recording stub for the whole run, so the
HTTP-level tests here re-import the real fastapi/starlette (plus spa and creator_ui) inside
``real_web()`` and put the suite's modules back afterwards.
"""
from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest import mock

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

_WEB = ("fastapi", "starlette", "creator_ui", "spa")


def _web_modules():
    return [k for k in sys.modules if k.split(".")[0] in _WEB]


# Import webapi without leaving real fastapi/creator_ui behind for modules collected after this one
# (test_creator_ui installs its stubs only when it finds no creator_ui already imported).
_before = set(_web_modules())
import webapi  # noqa: E402
for _k in set(_web_modules()) - _before:
    del sys.modules[_k]


@contextmanager
def real_web():
    """Fresh real fastapi + spa + creator_ui, whatever stubs other test modules installed."""
    saved = {k: sys.modules.pop(k) for k in _web_modules()}
    try:
        import fastapi  # noqa: PLC0415
        import fastapi.testclient  # noqa: PLC0415
        import creator_ui  # noqa: PLC0415
        import spa  # noqa: PLC0415
        yield fastapi.FastAPI, fastapi.testclient.TestClient, spa, creator_ui
    finally:
        for k in _web_modules():
            del sys.modules[k]
        sys.modules.update(saved)

WS = webapi.WS
CV = "6b072076-066b-45b6-9695-367a6260c96d"
T1 = datetime(2026, 11, 22, 9, 0, tzinfo=timezone.utc)
T2 = datetime(2026, 11, 22, 10, 0, tzinfo=timezone.utc)
T3 = datetime(2026, 11, 22, 11, 0, tzinfo=timezone.utc)


def norm(sql: str) -> str:
    return " ".join(str(sql).split()).lower()


class FakeDB:
    def __init__(self, **tables):
        self.t = tables
        self.fail = set(tables.pop("fail", ()))
        self.calls: list[tuple[str, tuple]] = []

    def query(self, ws, sql, params=()):
        text = norm(sql)
        self.calls.append((text, tuple(params)))
        assert ws == WS
        for marker in self.fail:
            if marker in text:
                raise RuntimeError("boom")
        if text.startswith("select count(*)::int as n from content_version cv where"):
            return [{"n": self.t.get("n_content", self.t.get("count", len(self.t.get("content", []))))}]
        if text.startswith("select count(*)::int as n from asset a"):
            return [{"n": self.t.get("n_assets", len(self.t.get("assets", [])))}]
        if text.startswith("select count(*)::int as n from draft"):
            return [{"n": self.t.get("n_drafts", len(self.t.get("drafts", [])))}]
        if "from content_version cv left join brand" in text and "cv.status = 'review'" in text:
            return self.t.get("content", [])
        if text.startswith("select id, file, width, height from asset"):
            wanted = set(params[0])
            return [r for r in self.t.get("files", []) if r["id"] in wanted]
        if "from asset a join brand" in text:
            return self.t.get("assets", [])
        if "from draft d join brand" in text:
            return self.t.get("drafts", [])
        if "from brand b order by" in text:
            return self.t.get("brands", [])
        if "from autopilot_run where brand_id = any" in text:
            return self.t.get("last_runs", [])
        if "from autopilot_run r join brand" in text:
            return self.t.get("runs", [])
        if "from approval a join content_version" in text:
            return self.t.get("approvals", [])
        if " as can_retry " in text:
            return self.t.get("publication_issues", [])
        if "from publication p join content_version" in text:
            return self.t.get("publications", [])
        if "from workspace" in text:
            return [{"name": "Lab"}]
        if "settled_minor" in text:
            return self.t.get("spend", [])
        if "count(*)" in text:
            return [{"n": self.t.get("count", 3)}]
        raise AssertionError(f"unexpected SQL: {text}")


class ReviewQueue(unittest.TestCase):
    def run_queue(self, db):
        with mock.patch.object(webapi, "query", db.query):
            return webapi.review_queue()

    def test_merges_three_sources_newest_first(self):
        db = FakeDB(
            content=[{"id": CV, "title": "Launch", "script": "Body", "channel": "instagram",
                      "asset_ids": [7], "meta": {"autopilot": True}, "created_at": T3, "brand": "Acme"}],
            files=[{"id": 7, "file": "cf_1_ab.png", "width": 1080, "height": 1350}],
            assets=[{"id": 9, "brand": "Acme", "prompt": "[design:bold] Big *news* | small print",
                     "file": "cf_1_cd.png", "width": 1080, "height": 1920, "created_at": T2}],
            drafts=[{"id": 4, "brand": "Beta", "prompt": "Brief", "body": "Text body", "created_at": T1}],
        )
        out = self.run_queue(db)
        self.assertEqual(out["errors"], [])
        self.assertFalse(out["has_more"])
        self.assertEqual((out["total"], out["limit"]), (3, 200))
        self.assertEqual([i["key"] for i in out["items"]], [f"content:{CV}", "asset:9", "draft:4"])
        content, asset, draft = out["items"]
        self.assertEqual(content["media"], {"url": "/media/cf_1_ab.png", "kind": "image",
                                            "width": 1080, "height": 1350})
        self.assertEqual(content["network"], "instagram")
        self.assertTrue(content["autopilot"])
        self.assertEqual(content["format"], "design")
        self.assertEqual((asset["title"], asset["text"]), ("Big *news*", "small print"))
        self.assertEqual(draft["format"], "text")
        self.assertIsNone(draft["media"])

    def test_review_discloses_postiz_route_without_disclosing_account_id(self):
        db = FakeDB(content=[{"id": CV, "channel": "x", "asset_ids": [],
                              "postiz_channels": {"twitter": "private-account"}}])
        item = self.run_queue(db)["items"][0]
        self.assertEqual(item["publisher"], "postiz")
        self.assertNotIn("private-account", repr(item))

    def test_tenant_predicate_and_bound_params(self):
        db = FakeDB(content=[{"id": CV, "title": "", "script": "", "channel": "", "asset_ids": [3],
                              "meta": {}, "created_at": T1, "brand": None}])
        self.run_queue(db)
        cv_sql, cv_params = db.calls[0]
        self.assertIn("cv.workspace_id = %s::uuid", cv_sql)
        self.assertEqual(cv_params, (WS,))
        asset_sql = [c for c in db.calls if "from asset a join brand" in c[0]][0]
        self.assertIn("cv.workspace_id = %s::uuid", asset_sql[0])   # dedupe vs attached assets
        files = [c for c in db.calls if c[0].startswith("select id, file")][0]
        self.assertEqual(files[1], ([3],))

    def test_render_video_wins_and_unsafe_files_are_not_linked(self):
        db = FakeDB(
            content=[{"id": CV, "title": "Reel", "script": "", "channel": "tiktok", "asset_ids": [],
                      "meta": {"render": "renders/abc.mp4", "format": "reel"}, "created_at": T1,
                      "brand": "Acme"}],
            assets=[{"id": 2, "brand": "Acme", "prompt": "p", "file": "../etc/passwd",
                     "width": None, "height": None, "created_at": T1}],
        )
        out = self.run_queue(db)
        by = {i["kind"]: i for i in out["items"]}
        self.assertEqual(by["content"]["media"]["url"], "/media/renders/abc.mp4")
        self.assertEqual(by["content"]["media"]["kind"], "video")
        self.assertIsNone(by["asset"]["media"])

    def test_failed_source_is_reported_not_zeroed(self):
        out = self.run_queue(FakeDB(fail={"from draft d"}))
        self.assertEqual(out["errors"], ["texts"])
        self.assertEqual(out["items"], [])
        self.assertIsNone(out["sources"]["texts"]["total"])

    def test_more_waiting_than_shown_is_flagged(self):
        db = FakeDB(
            drafts=[{"id": i, "brand": "B", "prompt": "p", "body": "b", "created_at": T1}
                    for i in range(3)],
            n_drafts=450, n_content=2,
        )
        out = self.run_queue(db)
        self.assertTrue(out["has_more"])
        self.assertEqual(out["total"], 452)
        self.assertEqual(out["sources"]["texts"], {"total": 450, "shown": 3, "has_more": True})
        self.assertEqual(out["sources"]["posts"], {"total": 2, "shown": 0, "has_more": True})
        self.assertFalse(out["sources"]["images"]["has_more"])

    def test_full_page_without_count_still_says_more(self):
        rows = [{"id": i, "brand": "B", "prompt": "p", "body": "b", "created_at": T1}
                for i in range(webapi.LIST_LIMIT)]
        out = self.run_queue(FakeDB(drafts=rows, fail={"select count(*)::int as n from draft"}))
        self.assertIsNone(out["sources"]["texts"]["total"])
        self.assertTrue(out["sources"]["texts"]["has_more"])
        self.assertEqual(out["errors"], [])

    def test_one_busy_source_does_not_hide_the_others_count(self):
        rows = [{"id": i, "brand": "B", "prompt": "p", "body": "b", "created_at": T3}
                for i in range(webapi.LIST_LIMIT)]
        img = [{"id": 900, "brand": "A", "prompt": "x", "file": "a.png", "width": 1, "height": 1,
                "created_at": T1}]
        out = self.run_queue(FakeDB(drafts=rows, assets=img, n_drafts=500))
        self.assertEqual(len(out["items"]), webapi.LIST_LIMIT)
        self.assertEqual(out["sources"]["images"], {"total": 1, "shown": 0, "has_more": True})

    def test_media_lookup_failure_is_reported(self):
        db = FakeDB(content=[{"id": CV, "title": "t", "script": "", "channel": "", "asset_ids": [3],
                              "meta": {}, "created_at": T1, "brand": None}],
                    fail={"select id, file, width, height from asset"})
        self.assertEqual(self.run_queue(db)["errors"], ["media"])


class Home(unittest.TestCase):
    def run_home(self, db):
        with mock.patch.object(webapi, "query", db.query):
            return webapi.home()

    def test_kpis_brands_and_activity(self):
        db = FakeDB(
            count=2,
            spend=[{"currency": "USD", "minor": 125}],
            brands=[{"id": 1, "name": "Acme", "plan": {"autopilot": True, "dry_run": False, "per_day": 2,
                                                       "networks": ["instagram"],
                                                       "buffer_channels": {"instagram": "chan_secret"}},
                     "kit": {"accent": "#d9ff3f"}, "waiting": 3},
                    {"id": 2, "name": "Beta", "plan": {}, "kit": {}, "waiting": 0}],
            last_runs=[{"brand_id": 1, "at": T2, "outcome": "made", "detail": "design for instagram"}],
            runs=[{"at": T1, "brand": "Acme", "outcome": "skipped", "detail": "queue full"}],
            approvals=[{"at": T3, "outcome": "approved", "title": "Launch", "brand": "Acme"}],
            publications=[{"at": T2, "outcome": "confirmed", "channel": "instagram", "title": "Old",
                           "brand": "Acme", "handed_off": True}],
        )
        out = self.run_home(db)
        self.assertEqual(out["workspace"], "Lab")
        k = out["kpis"]
        self.assertEqual((k["pipeline"], k["waiting"], k["scheduled"], k["published"]), (2, 4, 2, 2))
        self.assertEqual(k["spend"], {"minor": 125, "currency": "USD", "multi": False})
        acme, beta = out["brands"]
        self.assertEqual((acme["state"], acme["per_day"], acme["waiting"]), ("on", 2, 3))
        self.assertEqual(acme["last_run"]["outcome"], "made")
        self.assertEqual(beta["state"], "off")
        self.assertIsNone(beta["last_run"])
        self.assertNotIn("chan_secret", repr(out))             # channel ids never leave the server
        self.assertEqual([e["type"] for e in out["activity"]], ["approval", "publication", "autopilot"])
        self.assertTrue(out["activity"][1]["handed_off"])

    def test_dry_run_state(self):
        db = FakeDB(brands=[{"id": 1, "name": "A", "plan": {"autopilot": True}, "kit": {}, "waiting": 0}])
        self.assertEqual(self.run_home(db)["brands"][0]["state"], "dry_run")

    def test_failed_reads_are_null(self):
        out = self.run_home(FakeDB(fail={"count(*)", "from brand b", "settled_minor"}))
        self.assertIsNone(out["kpis"]["pipeline"])
        self.assertIsNone(out["kpis"]["waiting"])
        self.assertIsNone(out["kpis"]["spend"])
        self.assertIsNone(out["brands"])

    def test_failed_activity_and_last_run_reads_are_named(self):
        db = FakeDB(brands=[{"id": 1, "name": "A", "plan": {}, "kit": {}, "waiting": 0}],
                    fail={"from autopilot_run r join brand", "from autopilot_run where brand_id"})
        out = self.run_home(db)
        self.assertEqual(sorted(out["errors"]), ["activity", "last_run"])
        self.assertEqual(out["activity"], [])
        self.assertIsNone(out["brands"][0]["last_run"])

    def test_partial_activity_failure_keeps_other_events(self):
        db = FakeDB(approvals=[{"at": T1, "outcome": "approved", "title": "x", "brand": "A"}],
                    fail={"from publication p"})
        out = self.run_home(db)
        self.assertEqual(out["errors"], ["activity", "publication issues"])
        self.assertEqual([e["type"] for e in out["activity"]], ["approval"])

    def test_clean_home_has_no_errors(self):
        self.assertEqual(self.run_home(FakeDB())["errors"], [])

    def test_every_tenant_read_has_the_workspace_predicate(self):
        db = FakeDB()
        self.run_home(db)
        for text, params in db.calls:
            if any(t in text for t in ("content_version", "approval", "publication", "usage_entry")):
                self.assertIn("workspace_id = %s::uuid", text, text)
                self.assertIn(WS, params, text)


class Spa(unittest.TestCase):
    def setUp(self):
        self.web = real_web()
        FastAPI, TestClient, spa, _ = self.web.__enter__()
        self.spa = spa
        self.tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(self.tmp.name)
        (root / "assets").mkdir()
        (root / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
        (root / "assets" / "index-abc.js").write_text("console.log(1)", encoding="utf-8")
        (root / "favicon.svg").write_text("<svg/>", encoding="utf-8")
        self.patch = mock.patch.object(spa, "DIST", root)
        self.patch.start()
        app = FastAPI()
        app.include_router(spa.router)
        self.client = TestClient(app)

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()
        self.web.__exit__(None, None, None)

    def test_root_redirects_and_index(self):
        r = self.client.get("/app", follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (307, "/app/"))
        r = self.client.get("/app/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("id=root", r.text)
        self.assertEqual(r.headers["cache-control"], "no-cache")

    def test_client_routes_fall_back_to_index(self):
        for path in ("/app/review", "/app/brands/3", "/app/design/"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertIn("id=root", r.text)

    def test_assets_are_immutable_and_missing_assets_404(self):
        r = self.client.get("/app/assets/index-abc.js")
        self.assertEqual(r.status_code, 200)
        self.assertIn("immutable", r.headers["cache-control"])
        self.assertEqual(self.client.get("/app/assets/gone-123.js").status_code, 404)
        self.assertEqual(self.client.get("/app/missing.png").status_code, 404)
        self.assertEqual(self.client.get("/app/favicon.svg").status_code, 200)

    def test_traversal_is_refused(self):
        for path in ("/app/../main.py", "/app/assets/../../spa.py", "/app/%2e%2e/spa.py",
                     "/app/..%2fspa.py"):
            r = self.client.get(path)
            self.assertNotIn("import", r.text, path)

    def test_not_built_is_503(self):
        with mock.patch.object(self.spa, "DIST", pathlib.Path(self.tmp.name) / "nope"):
            self.assertEqual(self.client.get("/app/").status_code, 503)


class FakeApproval:
    def __init__(self):
        self.decided = []

    def is_valid(self, _aid):
        return False

    def request_approval(self, _cid):
        return {"approval_id": "a1"}

    def decide(self, aid, approved, note=""):
        self.decided.append((aid, approved, note))


class DecideJson(unittest.TestCase):
    def setUp(self):
        self.web = real_web()
        FastAPI, TestClient, _, creator_ui = self.web.__enter__()
        self.ui = creator_ui
        app = FastAPI()
        app.include_router(creator_ui.router)
        self.client = TestClient(app)
        self.approval = FakeApproval()

    def tearDown(self):
        self.web.__exit__(None, None, None)

    def post(self, path, status="review", accept="application/json", data=None):
        def q(ws, sql, params=()):
            text = norm(sql)
            if text.startswith("select status from content_version"):
                return [{"status": status}] if status else []
            if "from approval" in text:
                return []
            raise AssertionError(text)
        headers = {"accept": accept} if accept else {}
        with mock.patch.object(self.ui, "query", q), \
                mock.patch.object(self.ui, "approval", self.approval):
            return self.client.post(path, data=data or {"note": ""}, headers=headers,
                                    follow_redirects=False)

    def test_approve_json(self):
        r = self.post(f"/creator/approve/{CV}", data={"note": "nice"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"content_version_id": CV, "status": "approved"})
        self.assertEqual(self.approval.decided, [("a1", True, "nice")])

    def test_reject_json(self):
        r = self.post(f"/creator/reject/{CV}")
        self.assertEqual(r.json()["status"], "rejected")
        self.assertEqual(self.approval.decided[0][1], False)

    def test_json_errors_are_4xx_with_detail(self):
        r = self.post("/creator/approve/not-a-uuid")
        self.assertEqual(r.status_code, 400)
        r = self.post(f"/creator/approve/{CV}", status="scheduled")
        self.assertEqual(r.status_code, 422)
        self.assertIn("not in review", r.json()["detail"])
        self.assertEqual(self.approval.decided, [])

    def test_form_post_keeps_redirect(self):
        r = self.post(f"/creator/approve/{CV}", accept="text/html")
        self.assertEqual(r.status_code, 303)
        self.assertIn("msg=approved", r.headers["location"])


if __name__ == "__main__":
    unittest.main()


class Quality(unittest.TestCase):
    def test_quality_is_clean_or_none(self):
        self.assertEqual(webapi._quality({"score": "6.54", "fix": "x" * 300}), {"score": 6.5, "fix": "x" * 200})
        self.assertEqual(webapi._quality({"score": 42}), {"score": 10.0, "fix": ""})
        for bad in (None, "8", {"fix": "y"}, {"score": "high"}):
            self.assertIsNone(webapi._quality(bad))
