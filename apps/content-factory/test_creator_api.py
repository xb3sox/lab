"""Unit tests for creator_api.py.

Stdlib ``unittest`` only -- no pytest, no network, no Postgres. Run from the app
directory with::

    python -m unittest test_creator_api -v

Hermetic by construction:

* when the real psycopg driver is not installed (e.g. the plain host Python), a
  stub is registered in ``sys.modules`` before ``db`` is imported, exactly like
  ``test_approval.py`` / ``test_publisher.py``;
* ``creator_api.query`` is monkeypatched with an in-memory fake database that
  dispatches on SQL shape and *asserts* every tenant statement carries the
  workspace predicate (the legacy ``brand`` table must not);
* ``approval`` / ``dispatch`` are replaced in ``sys.modules`` by tiny fakes, so
  the week-3 neighbour modules are never required, never imported for real and
  ``dispatch.py`` can still be in flight;
* when FastAPI + httpx are available (the container), a small mount test class
  also exercises the routes through a real ``TestClient``; on a host without
  them those tests are skipped and the handler-level tests still cover the
  behaviour.

Covers: create content (JSON/form/negotiation/validation/brand), list, detail
(approval + publications), schedule (approval gate, due_at rules, dispatcher
contract, error mapping), the lazy-import 503 path, workspace scoping, UUID
strictness, safe error messages, and "no HTML / no DDL / no script logging".
"""

from __future__ import annotations

import inspect
import json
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
            RuntimeError("test_creator_api: a real connection must never be opened")
        )
        sys.modules.setdefault("psycopg", psycopg_stub)
        sys.modules.setdefault("psycopg.rows", rows_stub)


def _real_fastapi_available() -> bool:
    """True only when FastAPI *and* httpx (TestClient's dependency) are installed."""
    try:
        from fastapi.testclient import TestClient  # noqa: F401
        return True
    except Exception:
        return False


_HAS_REAL_FASTAPI = _real_fastapi_available()


def _stub_fastapi_if_missing() -> None:
    """Minimal APIRouter/Request/response stand-ins for a host without FastAPI.

    The route functions stay callable directly, which is how the handler tests
    drive them; ``JSONResponse``/``RedirectResponse`` expose the same
    ``status_code``, ``body`` and ``headers`` attributes as the real ones so a
    single set of assertions works with either implementation.
    """
    try:
        import fastapi  # noqa: F401
        import fastapi.responses  # noqa: F401
        return
    except ModuleNotFoundError:
        pass

    class _StubRoute:
        def __init__(self, path: str, method: str, endpoint):
            self.path = path
            self.method = method.upper()
            self.methods = {self.method}
            self.endpoint = endpoint

    class _StubRouter:
        def __init__(self):
            self.routes: list[_StubRoute] = []

        def _add(self, path: str, method: str):
            def decorator(endpoint):
                self.routes.append(_StubRoute(path, method, endpoint))
                return endpoint

            return decorator

        def get(self, path: str, **kwargs):
            return self._add(path, "GET")

        def post(self, path: str, **kwargs):
            return self._add(path, "POST")

    class _StubRequest:  # annotation only; tests pass FakeRequest instances
        pass

    class _StubResponse:
        def __init__(self, status_code: int = 200, body: bytes = b"", headers=None):
            self.status_code = int(status_code)
            self.body = body
            self.headers = dict(headers or {})

    class _StubJSONResponse(_StubResponse):
        def __init__(self, content, status_code: int = 200, headers=None):
            body = json.dumps(content, separators=(",", ":")).encode("utf-8")
            merged = {"content-type": "application/json"}
            merged.update(headers or {})
            super().__init__(status_code, body, merged)

    class _StubRedirectResponse(_StubResponse):
        def __init__(self, url: str, status_code: int = 307, headers=None):
            merged = dict(headers or {})
            merged["location"] = str(url)
            super().__init__(status_code, b"", merged)
            self.url = str(url)

    fastapi_stub = types.ModuleType("fastapi")
    fastapi_stub.APIRouter = _StubRouter
    fastapi_stub.Request = _StubRequest
    responses_stub = types.ModuleType("fastapi.responses")
    responses_stub.JSONResponse = _StubJSONResponse
    responses_stub.RedirectResponse = _StubRedirectResponse
    fastapi_stub.responses = responses_stub
    sys.modules["fastapi"] = fastapi_stub
    sys.modules["fastapi.responses"] = responses_stub


_stub_psycopg_if_missing()
_stub_fastapi_if_missing()

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import creator_api  # noqa: E402  (after the psycopg/fastapi stubs)
import db  # noqa: E402

WS = db.WS
# Every test compares due_at against this fixed instant (creator_api._utcnow is patched).
BASE = datetime(2026, 11, 16, 12, 0, 0, tzinfo=timezone.utc)
SNAPSHOT = "0123456789abcdef" * 4  # 64 hex chars, like a real sha256


# --------------------------------------------------------------------------- #
# Test doubles
# --------------------------------------------------------------------------- #
class FakeRequest:
    """Minimal Request stand-in with case-tolerant headers and async body readers."""

    def __init__(
        self,
        payload=None,
        *,
        content_type: str | None = "application/json",
        accept: str | None = "application/json",
        malformed: bool = False,
        extra_headers=None,
    ):
        self.method = "POST"
        self.headers: dict[str, str] = {}
        if content_type is not None:
            self.headers["content-type"] = content_type
        if accept is not None:
            self.headers["accept"] = accept
        for key, value in (extra_headers or {}).items():
            self.headers[str(key).lower()] = str(value)
        self.cookies: dict[str, str] = {}
        self._payload = payload
        self._malformed = malformed

    async def json(self):
        if self._malformed:
            raise ValueError("malformed body")
        return self._payload

    async def form(self):
        if self._malformed:
            raise ValueError("malformed body")
        return dict(self._payload or {})


def _fake_module(name: str, **attributes):
    module = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


class FakeDB:
    """In-memory stand-in for the ``db.query`` seam, dispatched on SQL shape.

    Every tenant SQL statement must carry ``workspace_id = %s`` and the pinned
    workspace must be ``db.WS``; the legacy ``brand`` table must not be filtered
    by workspace (db.py's explicit rule). A mismatch fails the test, not just
    this helper.
    """

    def __init__(self):
        self.content: dict[str, dict] = {}
        self.order: list[str] = []
        self.approvals: dict[str, list[dict]] = {}
        self.publications: dict[str, list[dict]] = {}
        self.brands: dict[str, int] = {}
        self.calls: list[dict] = []
        self.failure: BaseException | None = None

    # -- fixture builders ---------------------------------------------------
    def add_content(
        self,
        *,
        status: str = "review",
        title: str = "A title",
        script: str = "A script",
        channel: str = "youtube",
        brand_id=None,
        content_id=None,
    ) -> str:
        cid = str(content_id or uuid.uuid4())
        self.content[cid] = {
            "id": cid,
            "brand_id": brand_id,
            "title": title,
            "script": script,
            "channel": channel,
            "status": status,
            "version": 1,
            "asset_ids": [3, 1],
            "created_at": BASE,
            "updated_at": BASE,
        }
        self.order.append(cid)
        return cid

    def add_approval(
        self,
        content_id: str,
        *,
        status: str = "approved",
        snapshot_sha256: str = SNAPSHOT,
        expires_at=None,
        approved_at=None,
        decided_by="owner",
        note="",
        approval_id=None,
    ) -> str:
        row = {
            "id": str(approval_id or uuid.uuid4()),
            "workspace_id": WS,
            "content_version_id": content_id,
            "status": status,
            "snapshot_sha256": snapshot_sha256,
            "expires_at": expires_at,
            "approved_at": approved_at,
            "decided_by": decided_by,
            "note": note,
            "created_at": BASE,
        }
        self.approvals.setdefault(content_id, []).append(row)
        return row["id"]

    def add_publication(
        self,
        content_id: str,
        *,
        state: str = "scheduled",
        due_at=None,
        provider_id=None,
        external_url=None,
        confirmed_at=None,
        publication_id=None,
    ) -> str:
        row = {
            "id": str(publication_id or uuid.uuid4()),
            "workspace_id": WS,
            "content_version_id": content_id,
            "state": state,
            "due_at": due_at,
            "provider_id": provider_id,
            "external_url": external_url,
            "confirmed_at": confirmed_at,
            "created_at": BASE,
        }
        self.publications.setdefault(content_id, []).append(row)
        return row["id"]

    def add_brand(self, brand_id: int, name: str) -> None:
        self.brands[name] = int(brand_id)

    # -- patched db.query ---------------------------------------------------
    def query(self, ws, sql, params=()):
        statement = " ".join(str(sql).split())
        self.calls.append({"ws": ws, "sql": statement, "params": tuple(params)})
        if self.failure is not None:
            raise self.failure
        if ws != WS:
            raise AssertionError(f"query pinned workspace {ws!r}, expected {WS!r}")
        low = statement.lower()

        if "from brand" in low:
            if "workspace_id" in low:
                raise AssertionError("legacy brand table must not be filtered by workspace")
            if "where id = %s" in low:
                brand_id = int(params[0])
                if brand_id in set(self.brands.values()):
                    return [{"id": brand_id}]
                return []
            if "where name = %s" in low:
                brand_id = self.brands.get(str(params[0]))
                return [{"id": brand_id}] if brand_id is not None else []
            raise AssertionError("unexpected brand SQL: " + statement)

        if "insert into content_version" in low:
            # An INSERT binds the tenant in its VALUES list rather than in a
            # WHERE predicate; the first parameter is still the pinned workspace.
            if params[0] != WS or "workspace_id" not in low:
                raise AssertionError("tenant insert is not workspace-scoped: " + statement)
            _, brand_id, title, script, channel = params
            cid = self.add_content(
                status="review",
                title=title,
                script=script,
                channel=channel,
                brand_id=brand_id,
            )
            return [{"id": cid}]

        if "workspace_id = %s" not in low:
            raise AssertionError("tenant statement is not workspace-scoped: " + statement)

        if "from content_version" in low:
            if "and id = %s::uuid" in low:
                cid = str(params[1])
                row = self.content.get(cid)
                return [dict(row)] if row else []
            return [dict(self.content[cid]) for cid in reversed(self.order)][:50]

        if "from approval" in low:
            rows = self.approvals.get(str(params[1]), [])
            return [dict(rows[-1])] if rows else []

        if "from publication" in low:
            rows = self.publications.get(str(params[1]), [])
            return [dict(row) for row in reversed(rows)]

        raise AssertionError("unexpected SQL: " + statement)


class FakeApproval:
    """Stand-in for the approval module: only ``is_valid`` is used by the API."""

    def __init__(self, valid: bool = True):
        self.valid = valid
        self.calls: list[str] = []

    def is_valid(self, approval_id) -> bool:
        self.calls.append(str(approval_id))
        return self.valid


class FakeDispatch:
    """Stand-in for the dispatch module and its publication contract."""

    def __init__(self, result=None, error: BaseException | None = None):
        self.result = result if result is not None else {
            "publication_id": str(uuid.uuid4()),
            "state": "scheduled",
        }
        self.error = error
        self.calls: list[dict] = []

    def create_publication(self, content_version_id, due_at=None):
        self.calls.append({"content_version_id": content_version_id, "due_at": due_at})
        if self.error is not None:
            raise self.error
        return dict(self.result)


# --------------------------------------------------------------------------- #
# Shared fixture
# --------------------------------------------------------------------------- #
class ApiFixture(unittest.TestCase):
    """Fake DB + fake approval/dispatch + patched clock, shared by all tests."""

    def setUp(self):
        self.db = FakeDB()
        self.approval = FakeApproval()
        self.dispatch = FakeDispatch()
        patches = [
            mock.patch.object(creator_api, "query", self.db.query),
            mock.patch.object(creator_api, "_utcnow", lambda: BASE),
            mock.patch.dict(
                sys.modules,
                {
                    "approval": _fake_module("approval", is_valid=self.approval.is_valid),
                    "dispatch": _fake_module(
                        "dispatch", create_publication=self.dispatch.create_publication
                    ),
                },
            ),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.content_id = self.db.add_content()

    # -- helpers ------------------------------------------------------------
    def _run(self, result):
        return asyncio_run(result) if inspect.isawaitable(result) else result

    def _json(self, response):
        return json.loads(response.body.decode("utf-8"))

    def _location(self, response) -> str:
        return str(response.headers.get("location") or "")

    def create(self, payload, **request_kwargs):
        return self._run(creator_api.create_content(FakeRequest(payload, **request_kwargs)))

    def schedule(self, payload, content_id=None, **request_kwargs):
        request = FakeRequest(payload, **request_kwargs)
        target = self.content_id if content_id is None else content_id
        return self._run(creator_api.schedule_content(target, request))

    def detail(self, content_id=None):
        target = self.content_id if content_id is None else content_id
        return creator_api.content_detail(target)

    def list_content(self):
        return creator_api.list_content()

    def approve_fixture(self, content_id=None, **overrides) -> str:
        overrides.setdefault("expires_at", BASE + timedelta(hours=2))
        overrides.setdefault("approved_at", BASE - timedelta(minutes=10))
        return self.db.add_approval(content_id or self.content_id, **overrides)

    def calls_with(self, needle: str) -> list[dict]:
        needle = needle.lower()
        return [call for call in self.db.calls if needle in call["sql"].lower()]

    def assert_tenant_scoped(self):
        for call in self.db.calls:
            sql = call["sql"].lower()
            if "from brand" in sql:
                self.assertNotIn("workspace_id", sql)
                continue
            self.assertEqual(call["ws"], WS)
            if "insert into content_version" in sql:
                self.assertIn("workspace_id", sql)
                self.assertEqual(call["params"][0], WS)
                continue
            self.assertIn("workspace_id = %s", sql)


def asyncio_run(awaitable):
    """Run one coroutine without importing asyncio at module import time."""
    import asyncio

    return asyncio.run(awaitable)


# --------------------------------------------------------------------------- #
# Module shape
# --------------------------------------------------------------------------- #
class ModuleShapeTest(ApiFixture):
    def test_router_exposes_the_four_documented_routes(self):
        routes: dict[str, set[str]] = {}
        for route in creator_api.router.routes:
            path = getattr(route, "path", "")
            methods = getattr(route, "methods", None) or {getattr(route, "method", "")}
            routes.setdefault(path, set()).update(str(m).upper() for m in methods)
        self.assertEqual(
            routes,
            {
                "/creator/content": {"GET", "POST"},
                "/creator/content/{content_version_id}": {"GET"},
                "/creator/schedule/{content_version_id}": {"POST"},
            },
        )
        self.assertEqual(len(creator_api.router.routes), 4)

    def test_module_contains_no_html_and_no_ddl(self):
        source = pathlib.Path(creator_api.__file__).read_text(encoding="utf-8").lower()
        self.assertNotIn("htmlresponse", source)
        self.assertNotIn("<html", source)
        self.assertNotIn("create table", source)
        self.assertNotIn("alter table", source)
        self.assertNotIn("drop table", source)

    def test_optional_modules_are_not_imported_at_module_load(self):
        self.assertNotIn("dispatch", creator_api.__dict__)
        self.assertNotIn("approval", creator_api.__dict__)

    def test_public_api_is_the_router(self):
        self.assertEqual(creator_api.__all__, ["router"])


# --------------------------------------------------------------------------- #
# POST /creator/content
# --------------------------------------------------------------------------- #
class CreateContentTest(ApiFixture):
    def test_json_create_returns_content_version_id(self):
        response = self.create(
            {"title": "  Launch day  ", "script": "Ship it", "channel": "YouTube"}
        )
        self.assertEqual(response.status_code, 200)
        body = self._json(response)
        self.assertEqual(set(body), {"content_version_id"})
        content_id = str(uuid.UUID(body["content_version_id"]))
        self.assertEqual(content_id, body["content_version_id"])  # canonical, lowercase
        stored = self.db.content[content_id]
        self.assertEqual(stored["title"], "Launch day")
        self.assertEqual(stored["channel"], "youtube")
        self.assertEqual(stored["status"], "review")
        insert = self.calls_with("insert into content_version")[0]
        self.assertEqual(insert["params"], (WS, None, "Launch day", "Ship it", "youtube"))

    def test_form_create_redirects_to_command_center(self):
        response = self.create(
            {"title": "Form post", "script": "body", "channel": "x"},
            content_type="application/x-www-form-urlencoded",
            accept="text/html,application/xhtml+xml",
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self._location(response), "/creator?msg=created")
        self.assertEqual(len(self.db.content), 2)

    def test_json_body_without_accept_header_still_returns_json(self):
        response = self.create(
            {"title": "API client", "script": "body", "channel": "youtube"},
            accept=None,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("content_version_id", self._json(response))

    def test_title_length_boundary_is_inclusive(self):
        response = self.create(
            {"title": "t" * creator_api.TITLE_MAX, "script": "s", "channel": "youtube"}
        )
        self.assertEqual(response.status_code, 200)

    def test_title_too_long_is_422_and_stores_nothing(self):
        response = self.create(
            {"title": "t" * (creator_api.TITLE_MAX + 1), "script": "s", "channel": "youtube"}
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn("title", self._json(response)["detail"])
        self.assertEqual(len(self.db.content), 1)
        self.assertEqual(self.calls_with("insert into content_version"), [])

    def test_script_length_boundary_is_inclusive(self):
        response = self.create(
            {"title": "t", "script": "s" * creator_api.SCRIPT_MAX, "channel": "youtube"}
        )
        self.assertEqual(response.status_code, 200)

    def test_script_too_long_is_422(self):
        response = self.create(
            {"title": "t", "script": "s" * (creator_api.SCRIPT_MAX + 1), "channel": "youtube"}
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn("script", self._json(response)["detail"])
        self.assertEqual(len(self.db.content), 1)

    def test_missing_or_blank_title_is_422(self):
        for payload in ({}, {"title": "   ", "script": "s", "channel": "youtube"}):
            response = self.create(payload)
            self.assertEqual(response.status_code, 422)
            self.assertIn("title", self._json(response)["detail"])
        self.assertEqual(len(self.db.content), 1)

    def test_missing_or_blank_script_is_422(self):
        for payload in (
            {"title": "t"},
            {"title": "t", "script": "   ", "channel": "youtube"},
        ):
            response = self.create(payload)
            self.assertEqual(response.status_code, 422)
        self.assertEqual(len(self.db.content), 1)

    def test_unknown_channel_is_422(self):
        response = self.create({"title": "t", "script": "s", "channel": "myspace"})
        self.assertEqual(response.status_code, 422)
        self.assertIn("channel", self._json(response)["detail"])
        self.assertEqual(len(self.db.content), 1)

    def test_every_documented_channel_is_accepted(self):
        for channel in creator_api.CHANNELS:
            response = self.create({"title": channel, "script": "s", "channel": channel})
            self.assertEqual(response.status_code, 200, channel)
        stored_channels = {row["channel"] for row in self.db.content.values()}
        self.assertEqual(stored_channels, set(creator_api.CHANNELS))

    def test_brand_name_resolves_to_legacy_brand_id(self):
        self.db.add_brand(7, "Acme")
        response = self.create(
            {"title": "t", "script": "s", "channel": "youtube", "brand": "Acme"}
        )
        self.assertEqual(response.status_code, 200)
        insert = self.calls_with("insert into content_version")[0]
        self.assertEqual(insert["params"][1], 7)
        brand_query = self.calls_with("from brand")
        self.assertEqual(brand_query[0]["params"], ("Acme",))
        self.assert_tenant_scoped()

    def test_brand_id_is_accepted(self):
        self.db.add_brand(9, "Nine")
        response = self.create(
            {"title": "t", "script": "s", "channel": "youtube", "brand": "9"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.calls_with("insert into content_version")[0]["params"][1], 9)

    def test_unknown_brand_is_422(self):
        response = self.create(
            {"title": "t", "script": "s", "channel": "youtube", "brand": "Ghost"}
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn("brand", self._json(response)["detail"])
        self.assertEqual(len(self.db.content), 1)

    def test_complex_brand_value_is_422(self):
        response = self.create(
            {"title": "t", "script": "s", "channel": "youtube", "brand": ["Acme"]}
        )
        self.assertEqual(response.status_code, 422)

    def test_form_validation_error_redirects_with_safe_flash(self):
        response = self.create(
            {"title": "t" * (creator_api.TITLE_MAX + 1), "script": "s", "channel": "youtube"},
            content_type="application/x-www-form-urlencoded",
            accept="text/html",
        )
        self.assertEqual(response.status_code, 303)
        location = self._location(response)
        self.assertTrue(location.startswith("/creator?msg=error"), location)
        self.assertIn("detail=", location)
        self.assertIn("title", location)
        self.assertEqual(len(self.db.content), 1)

    def test_malformed_json_is_400(self):
        response = self.create(
            {"title": "t", "script": "s", "channel": "youtube"}, malformed=True
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("body", self._json(response)["detail"])

    def test_json_body_must_be_an_object(self):
        response = self.create(["not", "an", "object"])
        self.assertEqual(response.status_code, 400)
        self.assertIn("JSON object", self._json(response)["detail"])

    def test_oversized_body_is_refused_before_parsing(self):
        response = self.create(
            {"title": "t", "script": "s", "channel": "youtube"},
            extra_headers={"content-length": "999999"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("too large", self._json(response)["detail"])

    def test_database_failure_is_503_with_a_safe_message(self):
        self.db.failure = RuntimeError("password=supersecret host=db")
        response = self.create(
            {"title": "t", "script": "s", "channel": "youtube"}
        )
        self.assertEqual(response.status_code, 503)
        body = self._json(response)
        self.assertEqual(body["detail"], "content storage is unavailable")
        serialised = json.dumps(body)
        self.assertNotIn("supersecret", serialised)
        self.assertNotIn("password", serialised)
        self.assertNotIn("RuntimeError", serialised)

    def test_script_is_never_logged_or_echoed(self):
        marker = "TOP-SECRET-SCRIPT-BODY"
        with mock.patch.object(creator_api.log, "info") as log_info:
            response = self.create(
                {"title": "t", "script": marker, "channel": "youtube"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(marker, response.body.decode("utf-8", "replace"))
        self.assertNotIn(marker, str(log_info.call_args_list))
        self.assertIn(marker, [row["script"] for row in self.db.content.values()])

    def test_create_sql_is_parameterised_and_workspace_scoped(self):
        self.create({"title": "t", "script": "s", "channel": "youtube"})
        self.assert_tenant_scoped()
        insert = self.calls_with("insert into content_version")[0]
        self.assertEqual(insert["params"][0], WS)


# --------------------------------------------------------------------------- #
# GET /creator/content
# --------------------------------------------------------------------------- #
class ListContentTest(ApiFixture):
    def test_list_returns_newest_50_as_json_array(self):
        self.db.add_content(title="Second")
        self.db.add_content(title="Third")
        response = self.list_content()
        self.assertEqual(response.status_code, 200)
        body = self._json(response)
        self.assertIsInstance(body, list)
        self.assertEqual(len(body), 3)
        self.assertEqual(body[0]["title"], "Third")
        first = body[0]
        self.assertEqual(set(first), {
            "content_version_id", "brand_id", "title", "script", "channel",
            "status", "version", "asset_ids", "created_at", "updated_at",
        })
        self.assertEqual(first["created_at"], BASE.isoformat())
        self.assertEqual(first["asset_ids"], [3, 1])

    def test_list_query_is_workspace_scoped_and_limited(self):
        self.list_content()
        query = self.calls_with("from content_version")[0]
        sql = query["sql"].lower()
        self.assertIn("workspace_id = %s", sql)
        self.assertIn("order by created_at desc", sql)
        self.assertIn("limit 50", sql)
        self.assertEqual(query["params"], (WS,))

    def test_list_database_failure_is_503(self):
        self.db.failure = RuntimeError("connection refused")
        response = self.list_content()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self._json(response)["detail"], "content storage is unavailable")


# --------------------------------------------------------------------------- #
# GET /creator/content/{id}
# --------------------------------------------------------------------------- #
class ContentDetailTest(ApiFixture):
    def test_invalid_uuid_is_400_before_any_query(self):
        for value in (
            "not-a-uuid",
            "12345678-1234-1234-1234-12345678901",
            "../../etc/passwd",
            "{12345678-1234-1234-1234-123456789012}",
            "",
        ):
            response = self.detail(value)
            self.assertEqual(response.status_code, 400, value)
            self.assertIn("UUID", self._json(response)["detail"])
        self.assertEqual(self.db.calls, [])

    def test_missing_content_is_404(self):
        response = self.detail(str(uuid.uuid4()))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self._json(response)["detail"], "content_version not found")

    def test_uppercase_uuid_is_canonicalised(self):
        response = self.detail(str(self.content_id).upper())
        self.assertEqual(response.status_code, 200)
        # PostgreSQL only had to compare against the canonical form.
        detail_query = self.calls_with("from content_version where")[0]
        self.assertEqual(detail_query["params"][1], self.content_id)

    def test_detail_returns_latest_approval_and_publications(self):
        approval_id = self.approve_fixture(
            snapshot_sha256=SNAPSHOT,
            expires_at=BASE + timedelta(hours=3),
            approved_at=BASE - timedelta(minutes=5),
            decided_by="owner",
            note="looks good",
        )
        publication_id = self.db.add_publication(
            self.content_id,
            state="scheduled",
            due_at=BASE + timedelta(hours=2),
            provider_id="dryrun:abc",
        )
        body = self._json(self.detail())
        self.assertEqual(body["content_version_id"], self.content_id)
        self.assertEqual(body["script"], "A script")
        self.assertEqual(
            body["approval"],
            {
                "approval_id": approval_id,
                "status": "approved",
                "snapshot_prefix": SNAPSHOT[:12],
                "expires_at": (BASE + timedelta(hours=3)).isoformat(),
                "approved_at": (BASE - timedelta(minutes=5)).isoformat(),
                "decided_by": "owner",
                "note": "looks good",
            },
        )
        self.assertEqual(len(body["publications"]), 1)
        publication = body["publications"][0]
        self.assertEqual(publication["publication_id"], publication_id)
        self.assertEqual(publication["state"], "scheduled")
        self.assertEqual(publication["due_at"], (BASE + timedelta(hours=2)).isoformat())
        self.assertEqual(publication["provider_id"], "dryrun:abc")
        self.assert_tenant_scoped()

    def test_detail_without_approval_or_publications(self):
        body = self._json(self.detail())
        self.assertIsNone(body["approval"])
        self.assertEqual(body["publications"], [])

    def test_detail_database_failure_is_503(self):
        self.db.failure = RuntimeError("password=secret")
        response = self.detail()
        self.assertEqual(response.status_code, 503)
        serialised = json.dumps(self._json(response))
        self.assertNotIn("secret", serialised)


# --------------------------------------------------------------------------- #
# POST /creator/schedule/{id}
# --------------------------------------------------------------------------- #
class ScheduleTest(ApiFixture):
    def _schedule_approved(self, payload=None, **kwargs):
        self.approve_fixture()
        return self.schedule(payload if payload is not None else {}, **kwargs)

    def test_invalid_uuid_is_400_before_any_query(self):
        response = self.schedule({}, content_id="not-a-uuid")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.db.calls, [])

    def test_missing_content_is_404(self):
        response = self.schedule({"due_at": (BASE + timedelta(hours=1)).isoformat()},
                                 content_id=str(uuid.uuid4()))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.dispatch.calls, [])

    def test_content_must_be_in_review(self):
        self.db.content[self.content_id]["status"] = "approved"
        response = self.schedule({"due_at": (BASE + timedelta(hours=1)).isoformat()})
        self.assertEqual(response.status_code, 422)
        self.assertIn("review", self._json(response)["detail"])
        self.assertEqual(self.dispatch.calls, [])
        self.assertEqual(self.approval.calls, [])

    def test_content_without_approval_is_422(self):
        response = self.schedule({"due_at": (BASE + timedelta(hours=1)).isoformat()})
        self.assertEqual(response.status_code, 422)
        self.assertIn("approval", self._json(response)["detail"])
        self.assertEqual(self.approval.calls, [])
        self.assertEqual(self.dispatch.calls, [])

    def test_invalid_approval_is_422_and_nothing_is_scheduled(self):
        approval_id = self.approve_fixture()
        self.approval.valid = False
        response = self.schedule({"due_at": (BASE + timedelta(hours=1)).isoformat()})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.approval.calls, [approval_id])
        self.assertEqual(self.dispatch.calls, [])
        self.assertEqual(self.calls_with("from publication"), [])

    def test_missing_approval_module_is_503(self):
        self.approve_fixture()
        with mock.patch.dict(sys.modules, {"approval": None}):
            response = self.schedule({"due_at": (BASE + timedelta(hours=1)).isoformat()})
        self.assertEqual(response.status_code, 503)
        self.assertIn("approval", self._json(response)["detail"])
        self.assertEqual(self.dispatch.calls, [])

    def test_missing_dispatch_module_is_503(self):
        self.approve_fixture()
        with mock.patch.dict(sys.modules, {"dispatch": None}):
            response = self.schedule({"due_at": (BASE + timedelta(hours=1)).isoformat()})
        self.assertEqual(response.status_code, 503)
        self.assertIn("scheduling", self._json(response)["detail"])
        self.assertEqual(self.dispatch.calls, [])

    def test_due_at_too_far_in_the_past_is_422(self):
        self.approve_fixture()
        response = self.schedule({"due_at": (BASE - timedelta(seconds=120)).isoformat()})
        self.assertEqual(response.status_code, 422)
        self.assertIn("past", self._json(response)["detail"])
        self.assertEqual(self.dispatch.calls, [])

    def test_due_at_within_60s_tolerance_is_accepted(self):
        due_at = BASE - timedelta(seconds=30)
        response = self._schedule_approved({"due_at": due_at.isoformat()})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.dispatch.calls[0]["due_at"], due_at)

    def test_future_due_at_is_accepted(self):
        due_at = BASE + timedelta(hours=1)
        response = self._schedule_approved({"due_at": due_at.isoformat()})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.dispatch.calls[0]["due_at"], due_at)

    def test_missing_due_at_is_handed_to_the_dispatcher_as_none(self):
        response = self._schedule_approved({})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(self.dispatch.calls[0]["due_at"])

    def test_blank_due_at_is_handed_to_the_dispatcher_as_none(self):
        response = self._schedule_approved({"due_at": "   "})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(self.dispatch.calls[0]["due_at"])

    def test_z_suffix_is_parsed_as_utc(self):
        response = self._schedule_approved({"due_at": "2026-11-16T15:30:00Z"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.dispatch.calls[0]["due_at"],
            datetime(2026, 11, 16, 15, 30, tzinfo=timezone.utc),
        )

    def test_naive_timestamp_is_read_as_lab_local_time(self):
        # A browser datetime-local value means the operator's wall clock (Asia/Riyadh = UTC+3),
        # not UTC: 15:30 local is 12:30 UTC.
        response = self._schedule_approved({"due_at": "2026-11-16T15:30:00"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.dispatch.calls[0]["due_at"],
            datetime(2026, 11, 16, 12, 30, tzinfo=timezone.utc),
        )

    def test_naive_timestamp_honours_explicit_tz(self):
        response = self._schedule_approved({"due_at": "2026-11-16T15:30:00", "tz": "UTC"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.dispatch.calls[0]["due_at"],
            datetime(2026, 11, 16, 15, 30, tzinfo=timezone.utc),
        )

    def test_aware_timestamp_is_converted_not_shifted(self):
        response = self._schedule_approved({"due_at": "2026-11-17T00:00:00+03:00"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.dispatch.calls[0]["due_at"],
            datetime(2026, 11, 16, 21, 0, tzinfo=timezone.utc),
        )

    def test_date_only_due_at_is_local_midnight(self):
        response = self._schedule_approved({"due_at": "2026-11-17"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.dispatch.calls[0]["due_at"],
            datetime(2026, 11, 16, 21, 0, tzinfo=timezone.utc),
        )

    def test_unparseable_due_at_is_422(self):
        self.approve_fixture()
        response = self.schedule({"due_at": "tomorrow please"})
        self.assertEqual(response.status_code, 422)
        self.assertIn("ISO 8601", self._json(response)["detail"])
        self.assertEqual(self.dispatch.calls, [])

    def test_json_success_shape_and_dispatcher_arguments(self):
        response = self._schedule_approved()
        self.assertEqual(response.status_code, 200)
        body = self._json(response)
        self.assertEqual(set(body), {"publication_id", "state"})
        self.assertEqual(body["state"], "scheduled")
        self.assertEqual(body["publication_id"], self.dispatch.result["publication_id"])
        self.assertEqual(
            self.dispatch.calls[0]["content_version_id"], self.content_id
        )

    def test_form_post_redirects_on_success(self):
        response = self._schedule_approved(
            {"due_at": (BASE + timedelta(hours=1)).isoformat()},
            content_type="application/x-www-form-urlencoded",
            accept="text/html",
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self._location(response), "/creator?msg=scheduled")
        self.assertEqual(len(self.dispatch.calls), 1)

    def test_form_post_redirects_on_approval_error(self):
        response = self.schedule(
            {"due_at": (BASE + timedelta(hours=1)).isoformat()},
            content_type="application/x-www-form-urlencoded",
            accept="text/html",
        )
        self.assertEqual(response.status_code, 303)
        self.assertTrue(self._location(response).startswith("/creator?msg=error"))
        self.assertEqual(self.dispatch.calls, [])

    def test_dispatcher_refusal_is_422_with_a_safe_message(self):
        self.dispatch = FakeDispatch(error=ValueError("relation publication leaked"))
        # the fixture patched the fake module with the old callable; re-patch for this test
        with mock.patch.dict(
            sys.modules,
            {"dispatch": _fake_module("dispatch", create_publication=self.dispatch.create_publication)},
        ):
            response = self._schedule_approved({"due_at": (BASE + timedelta(hours=1)).isoformat()})
        self.assertEqual(response.status_code, 422)
        body = self._json(response)
        self.assertEqual(body["detail"], "content_version cannot be scheduled")
        self.assertNotIn("leaked", json.dumps(body))

    def test_dispatcher_failure_is_503_with_a_safe_message(self):
        self.dispatch = FakeDispatch(error=RuntimeError("password=supersecret"))
        with mock.patch.dict(
            sys.modules,
            {"dispatch": _fake_module("dispatch", create_publication=self.dispatch.create_publication)},
        ):
            response = self._schedule_approved({"due_at": (BASE + timedelta(hours=1)).isoformat()})
        self.assertEqual(response.status_code, 503)
        body = self._json(response)
        self.assertEqual(body["detail"], "scheduling is unavailable")
        serialised = json.dumps(body)
        self.assertNotIn("supersecret", serialised)
        self.assertNotIn("password", serialised)

    def test_invalid_dispatcher_response_is_503(self):
        self.dispatch = FakeDispatch(result={"state": "scheduled"})  # no publication_id
        self.approve_fixture()
        with mock.patch.dict(
            sys.modules,
            {"dispatch": _fake_module("dispatch", create_publication=self.dispatch.create_publication)},
        ):
            response = self.schedule({"due_at": (BASE + timedelta(hours=1)).isoformat()})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self._json(response)["detail"], "scheduling returned an invalid response")

    def test_database_failure_is_503(self):
        self.db.failure = RuntimeError("password=secret")
        response = self.schedule({"due_at": (BASE + timedelta(hours=1)).isoformat()})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("secret", json.dumps(self._json(response)))

    def test_schedule_queries_are_workspace_scoped(self):
        self._schedule_approved({"due_at": (BASE + timedelta(hours=1)).isoformat()})
        self.assert_tenant_scoped()
        content_query = self.calls_with("from content_version")[0]
        self.assertEqual(content_query["params"], (WS, self.content_id))
        approval_query = self.calls_with("from approval")[0]
        self.assertEqual(approval_query["params"], (WS, self.content_id))


# --------------------------------------------------------------------------- #
# Real FastAPI mount (container only; skipped on the bare host)
# --------------------------------------------------------------------------- #
@unittest.skipUnless(
    _HAS_REAL_FASTAPI, "real FastAPI + httpx not installed (handler tests still run)"
)
class FastApiMountTest(ApiFixture):
    """Drive the router through a real FastAPI app when the dependency is present."""

    def _client(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.include_router(creator_api.router)
        return TestClient(app, follow_redirects=False)

    def test_create_and_list_over_http(self):
        client = self._client()
        response = client.post(
            "/creator/content",
            json={"title": "HTTP", "script": "body", "channel": "x"},
            headers={"accept": "application/json"},
        )
        self.assertEqual(response.status_code, 200)
        content_id = response.json()["content_version_id"]
        uuid.UUID(content_id)
        listing = client.get("/creator/content", headers={"accept": "application/json"})
        self.assertEqual(listing.status_code, 200)
        self.assertIsInstance(listing.json(), list)

    def test_json_body_without_accept_header_still_returns_json_over_http(self):
        client = self._client()
        response = client.post(
            "/creator/content",
            json={"title": "HTTP", "script": "body", "channel": "x"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("content_version_id", response.json())

    def test_form_post_redirects_over_http(self):
        client = self._client()
        response = client.post(
            "/creator/content",
            data={"title": "Form", "script": "body", "channel": "x"},
            headers={"accept": "text/html"},
        )
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["location"].startswith("/creator?msg=created"))

    def test_detail_and_uuid_validation_over_http(self):
        client = self._client()
        detail = client.get(
            f"/creator/content/{self.content_id}", headers={"accept": "application/json"}
        )
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["content_version_id"], self.content_id)
        malformed = client.get(
            "/creator/content/not-a-uuid", headers={"accept": "application/json"}
        )
        self.assertEqual(malformed.status_code, 400)

    def test_unapproved_schedule_is_422_over_http(self):
        client = self._client()
        response = client.post(
            f"/creator/schedule/{self.content_id}",
            json={"due_at": (BASE + timedelta(hours=1)).isoformat()},
            headers={"accept": "application/json"},
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn("approval", response.json()["detail"])

    def test_approved_schedule_is_200_over_http(self):
        self.approve_fixture()
        client = self._client()
        response = client.post(
            f"/creator/schedule/{self.content_id}",
            json={"due_at": (BASE + timedelta(hours=1)).isoformat()},
            headers={"accept": "application/json"},
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), {"publication_id", "state"})
        self.assertEqual(body["state"], "scheduled")


class ContentFieldTextValidationTests(unittest.TestCase):
    """QA round-9 regressions: client mistakes must be 422, never a DataError/503."""

    def test_nul_byte_is_rejected_with_a_client_error(self):
        fields, why = creator_api._content_fields(
            {"title": "a\x00b", "script": "s", "channel": "youtube"}
        )
        self.assertIsNone(fields)
        self.assertIn("control characters", why)

    def test_non_string_script_is_rejected(self):
        fields, why = creator_api._content_fields(
            {"title": "t", "script": 5, "channel": "youtube"}
        )
        self.assertIsNone(fields)
        self.assertIn("script must be text", why)

    def test_plain_strings_still_validate(self):
        fields, why = creator_api._content_fields(
            {"title": "t", "script": "s", "channel": "youtube"}
        )
        self.assertEqual(why, "")
        self.assertEqual(fields["script"], "s")


if __name__ == "__main__":
    unittest.main()
