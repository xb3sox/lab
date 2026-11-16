"""Unit tests for stock.py -- stdlib ``unittest`` only, fully hermetic.

Run from the app directory with::

    python -m unittest test_stock test_music -v

What is faked
-------------
* **psycopg** -- a stub module is registered before ``db`` is imported when the real driver is
  not installed (the host Python has none). Every database call then goes through the
  in-memory ``FakeDB`` by monkeypatching ``stock.query`` / ``stock.tx``; no connection is
  ever opened. The real ``provenance.record_asset`` runs against the fake cursor, so the
  provenance columns are exercised for real.
* **HTTP** -- ``urllib.request.urlopen`` is replaced by ``FakeUrlopen``: request URLs, headers,
  methods, bodies and timeouts are inspected and responses come from in-memory bytes. No
  network, no keys, no provider API.
* **MEDIA** -- every test gets a fresh temporary directory through ``MEDIA_DIR``.

Covers: the env vocabulary and fail-closed behaviour (missing/blank keys name the env var),
argument validation, both providers' documented request/response shapes, the CDN host
allowlist (including suffix attacks), http(s)-only, the 25 MB cap (declared and streamed),
``image/*`` content types, temp-file+rename, the atomic asset+provenance transaction, brand
resolution, licence spoofing, cleaning up a failed import without deleting a pre-existing
file, parameterized SQL, secret-free messages/logs, and the ``describe()`` surface.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import pathlib
import shutil
import sys
import tempfile
import types
import unittest
import urllib.error
import urllib.parse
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
            RuntimeError("test_stock: a real connection must never be opened")
        )
        sys.modules.setdefault("psycopg", psycopg_stub)
        sys.modules.setdefault("psycopg.rows", rows_stub)


_stub_psycopg_if_missing()

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import provenance  # noqa: E402  (after the psycopg stub)
import stock  # noqa: E402
from db import WS as WORKSPACE  # noqa: E402

PEXELS_KEY = "PEXELS-SENTINEL-KEY-8f2a"
PIXABAY_KEY = "PIXABAY-SENTINEL-KEY-4c1d"
PEXELS_IMAGE = "https://images.pexels.com/photos/123/lighthouse.jpg"
PIXABAY_IMAGE = "https://cdn.pixabay.com/photo/2024/01/02/03/04/lighthouse-12345_1280.jpg"
PEXELS_PAGE = "https://www.pexels.com/photo/lighthouse-123/"
PIXABAY_PAGE = "https://pixabay.com/photos/lighthouse-sea-12345/"
RESULT_KEYS = {
    "provider",
    "id",
    "width",
    "height",
    "url",
    "preview_url",
    "photographer",
    "licence",
    "source_page",
}


# --------------------------------------------------------------------------- helpers
def normalise(sql) -> str:
    return " ".join(str(sql).split()).lower()


def placeholders(sql) -> int:
    return str(sql).count("%s")


def header(call: dict, name: str) -> str | None:
    """Case-insensitive header lookup on a recorded request (urllib normalises the casing)."""
    for key, value in (call.get("headers") or {}).items():
        if key.lower() == name.lower():
            return value
    return None


def pexels_body() -> dict:
    return {
        "page": 1,
        "per_page": 10,
        "photos": [
            {
                "id": 123,
                "width": 4000,
                "height": 3000,
                "url": PEXELS_PAGE,
                "photographer": "Ada Lovelace",
                "src": {
                    "original": PEXELS_IMAGE,
                    "large2x": "https://images.pexels.com/photos/123/large2x.jpg",
                    "medium": "https://images.pexels.com/photos/123/medium.jpg",
                    "small": "https://images.pexels.com/photos/123/small.jpg",
                },
            },
            {  # off-CDN download -> dropped
                "id": 124,
                "width": 10,
                "height": 10,
                "url": "https://www.pexels.com/photo/other-124/",
                "src": {"original": "https://evil.example/x.jpg"},
            },
            {  # non-http scheme -> dropped
                "id": 125,
                "width": 10,
                "height": 10,
                "src": {"original": "ftp://images.pexels.com/x.jpg"},
            },
            {  # bad id -> dropped
                "id": "not-a-number",
                "src": {"original": PEXELS_IMAGE},
            },
        ],
    }


def pixabay_body() -> dict:
    return {
        "total": 1,
        "hits": [
            {
                "id": 12345,
                "pageURL": PIXABAY_PAGE,
                "previewURL": "https://cdn.pixabay.com/photo/2024/01/02/03/04/lighthouse-12345_640.jpg",
                "webformatURL": "https://cdn.pixabay.com/photo/2024/01/02/03/04/lighthouse-12345_640.jpg",
                "largeImageURL": PIXABAY_IMAGE,
                "imageWidth": 1920,
                "imageHeight": 1280,
                "user": "Grace Hopper",
            }
        ],
    }


def result_dict(**overrides) -> dict:
    base = {
        "provider": "pexels",
        "id": 123,
        "width": 4000,
        "height": 3000,
        "url": PEXELS_IMAGE,
        "preview_url": "https://images.pexels.com/photos/123/medium.jpg",
        "photographer": "Ada Lovelace",
        "licence": "pexels",
        "source_page": PEXELS_PAGE,
    }
    base.update(overrides)
    return base


# --------------------------------------------------------------------------- fake HTTP
class FakeResponse:
    """Stand-in for ``http.client.HTTPResponse`` (the fields stock.py reads)."""

    def __init__(self, body: bytes = b"", *, status: int = 200, content_type: str | None = None,
                 headers: dict | None = None, chunk_size: int | None = None,
                 read_error: BaseException | None = None):
        self.body = bytes(body)
        self.status = status
        self.headers: dict[str, str] = {}
        if content_type is not None:
            self.headers["Content-Type"] = content_type
        if headers:
            self.headers.update(headers)
        self._offset = 0
        self._chunk_size = chunk_size
        self._read_error = read_error
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        if self._read_error is not None:
            raise self._read_error
        limit = len(self.body) if size is None or size < 0 else size
        if self._chunk_size is not None:
            limit = min(limit, self._chunk_size)
        chunk = self.body[self._offset:self._offset + limit]
        self._offset += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.closed = True
        return False


class FakeUrlopen:
    """Records every request and replays the queued responses (or one programmed error)."""

    def __init__(self):
        self.calls: list[dict] = []
        self.responses: list[FakeResponse] = []
        self.error: BaseException | None = None
        self.sequence: list[str] = []

    def __call__(self, request, timeout=None, **kwargs):
        url = getattr(request, "full_url", str(request))
        self.calls.append(
            {
                "url": url,
                "method": getattr(request, "method", None),
                "headers": dict(getattr(request, "headers", {}) or {}),
                "data": getattr(request, "data", None),
                "timeout": timeout,
            }
        )
        self.sequence.append("network")
        if self.error is not None:
            raise self.error
        if not self.responses:
            raise AssertionError("unexpected network call")
        return self.responses.pop(0)


# --------------------------------------------------------------------------- fake DB
class FakeCursor:
    """Minimal cursor: execute + fetchone/fetchall/rowcount over the FakeDB."""

    def __init__(self, fake: "FakeDB", ws: str):
        self._fake = fake
        self._ws = ws
        self._rows: list = []
        self.rowcount = -1

    def execute(self, sql, params=()):
        self._fake._record("cursor", self._ws, sql, params)
        if self._fake.fail_execute:
            raise RuntimeError("fake database unavailable")
        self._rows, self.rowcount = self._fake.dispatch(sql, params)
        return self

    def fetchone(self):
        return dict(self._rows[0]) if self._rows else None

    def fetchall(self):
        return [dict(row) for row in self._rows]


class FakeDB:
    """In-memory database covering exactly stock.py's statements + provenance's UPDATE."""

    def __init__(self):
        self.workspace_id = WORKSPACE
        self.assets: dict[int, dict] = {}
        self.brands: dict[str, int] = {}
        self.calls: list[dict] = []
        self.sequence: list[str] = []
        self._next_id = 1
        self.fail_query = False
        self.fail_execute = False

    # -- fixtures ----------------------------------------------------------
    def add_brand(self, name: str, brand_id: int = 1) -> int:
        self.brands[name] = brand_id
        return brand_id

    def _next_asset_id(self) -> int:
        asset_id = self._next_id
        self._next_id += 1
        return asset_id

    # -- patched db API ----------------------------------------------------
    def query(self, ws, sql, params=()):
        self._record("query", ws, sql, params)
        if self.fail_query:
            raise RuntimeError("fake database unavailable")
        return self.dispatch(sql, params)[0]

    @contextlib.contextmanager
    def tx(self, ws):
        self._record("tx", ws, "", ())
        yield FakeCursor(self, ws)

    # -- recording ---------------------------------------------------------
    def _record(self, kind, ws, sql, params):
        self.sequence.append(kind)
        self.calls.append(
            {
                "kind": kind,
                "ws": ws,
                "sql": normalise(sql),
                "raw_sql": str(sql),
                "params": tuple(params) if isinstance(params, (list, tuple)) else (params,),
            }
        )

    def statements(self) -> list[dict]:
        return [call for call in self.calls if call["kind"] != "tx"]

    def tx_calls(self) -> list[dict]:
        return [call for call in self.calls if call["kind"] == "tx"]

    # -- SQL dispatch ------------------------------------------------------
    def dispatch(self, sql, params):
        query = normalise(sql)
        if query.startswith("select id from brand"):
            name = params[0]
            brand_id = self.brands.get(name)
            return ([{"id": brand_id}] if brand_id is not None else []), (1 if brand_id else 0)
        if query.startswith("insert into asset"):
            return self._insert_asset(params)
        if query.startswith("update asset") and "returning" in query:
            return self._record_provenance(params)
        raise AssertionError(f"FakeDB: unexpected SQL: {query[:160]}")

    def _insert_asset(self, params):
        brand_id, prompt, filename, width, height = params
        asset_id = self._next_asset_id()
        self.assets[asset_id] = {
            "id": asset_id,
            "brand_id": brand_id,
            "prompt": prompt,
            "file": filename,
            "width": width,
            "height": height,
            "model": None,
            "licence": None,
            "source_url": None,
            "prompt_sha256": None,
        }
        return [{"id": asset_id}], 1

    def _record_provenance(self, params):
        model, licence, source_url, digest, asset_id = params
        row = self.assets.get(int(asset_id))
        if row is None:
            return [], 0
        row["model"] = model
        row["licence"] = licence
        row["source_url"] = source_url
        if digest is not None:
            row["prompt_sha256"] = digest
        return ([{
            "model": row["model"],
            "licence": row["licence"],
            "source_url": row["source_url"],
            "prompt_sha256": row["prompt_sha256"],
        }], 1)


# --------------------------------------------------------------------------- base case
class _Base(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDB()
        self.urlopen = FakeUrlopen()
        self.media = tempfile.mkdtemp(prefix="stock-test-")
        self.addCleanup(shutil.rmtree, self.media, True)
        self.sequence: list[str] = []
        self.fake.sequence = self.sequence
        self.urlopen.sequence = self.sequence

        self.patchers = [
            mock.patch.dict(
                os.environ,
                {
                    "MEDIA_DIR": self.media,
                    "MEDIA": "",
                    "PEXELS_API_KEY": "",
                    "PIXABAY_API_KEY": "",
                },
            ),
            mock.patch.object(stock, "query", self.fake.query),
            mock.patch.object(stock, "tx", self.fake.tx),
            mock.patch.object(stock.urllib.request, "urlopen", self.urlopen),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    # -- helpers -----------------------------------------------------------
    def configure(self, provider: str, key: str) -> None:
        patcher = mock.patch.dict(os.environ, {stock.KEY_ENV[provider]: key})
        patcher.start()
        self.addCleanup(patcher.stop)

    def media_files(self) -> list[str]:
        return sorted(path.name for path in pathlib.Path(self.media).iterdir())

    def run_search(self, provider: str = "pexels", body: dict | None = None,
                   query: str = "lighthouse") -> list[dict]:
        self.configure(provider, PEXELS_KEY if provider == "pexels" else PIXABAY_KEY)
        payload = body if body is not None else (pexels_body() if provider == "pexels" else pixabay_body())
        self.urlopen.responses.append(
            FakeResponse(json.dumps(payload).encode("utf-8"), content_type="application/json")
        )
        return stock.search(provider, query)

    def prepare_import(self, provider: str = "pexels", body: bytes = b"\xff\xd8\xffjpeg",
                       result: dict | None = None) -> dict:
        self.configure(provider, PEXELS_KEY if provider == "pexels" else PIXABAY_KEY)
        if body:
            self.urlopen.responses.append(FakeResponse(body, content_type="image/jpeg"))
        return result if result is not None else result_dict()


# =========================================================================== constants
class ConstantsTests(unittest.TestCase):
    def test_cap_is_25_mb(self):
        self.assertEqual(stock.MAX_DOWNLOAD_BYTES, 25 * 1024 * 1024)

    def test_only_documented_cdns_are_allowlisted(self):
        self.assertEqual(stock.ALLOWED_DOWNLOAD_HOSTS["pexels"], ("images.pexels.com",))
        self.assertEqual(stock.ALLOWED_DOWNLOAD_HOSTS["pixabay"], ("cdn.pixabay.com",))

    def test_providers_and_licences(self):
        self.assertEqual(stock.PROVIDERS, ("pexels", "pixabay"))
        self.assertEqual(stock.LICENCES, {"pexels": "pexels", "pixabay": "pixabay"})
        for licence in stock.LICENCES.values():
            self.assertIn(licence, provenance.LICENCES)

    def test_error_hierarchy(self):
        self.assertTrue(issubclass(stock.StockUnavailable, stock.StockError))
        self.assertTrue(issubclass(stock.StockRequestError, stock.StockError))
        self.assertTrue(issubclass(stock.StockError, Exception))


# =========================================================================== env gating
class FailClosedTests(_Base):
    def test_search_without_pexels_key_is_typed_and_names_the_env_var(self):
        with self.assertRaises(stock.StockUnavailable) as ctx:
            stock.search("pexels", "lighthouse")
        self.assertEqual(ctx.exception.provider, "pexels")
        self.assertEqual(ctx.exception.env_names, ("PEXELS_API_KEY",))
        self.assertIn("PEXELS_API_KEY", str(ctx.exception))
        self.assertEqual(self.urlopen.calls, [])

    def test_search_without_pixabay_key_is_typed_and_names_the_env_var(self):
        with self.assertRaises(stock.StockUnavailable) as ctx:
            stock.search("pixabay", "lighthouse")
        self.assertEqual(ctx.exception.provider, "pixabay")
        self.assertEqual(ctx.exception.env_names, ("PIXABAY_API_KEY",))
        self.assertIn("PIXABAY_API_KEY", str(ctx.exception))
        self.assertEqual(self.urlopen.calls, [])

    def test_blank_key_counts_as_absent(self):
        with mock.patch.dict(os.environ, {"PEXELS_API_KEY": "   "}):
            with self.assertRaises(stock.StockUnavailable):
                stock.search("pexels", "lighthouse")
        self.assertEqual(self.urlopen.calls, [])

    def test_import_without_key_fails_closed_before_network_and_db(self):
        with self.assertRaises(stock.StockUnavailable) as ctx:
            stock.import_asset("pexels", result_dict())
        self.assertIn("PEXELS_API_KEY", str(ctx.exception))
        self.assertEqual(self.urlopen.calls, [])
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.media_files(), [])

    def test_unknown_provider_is_a_value_error(self):
        for bad in ("unsplash", "", None, 42):
            with self.assertRaises(ValueError, msg=repr(bad)):
                stock.search(bad, "lighthouse")
        self.assertEqual(self.urlopen.calls, [])

    def test_provider_is_case_and_space_insensitive(self):
        self.configure("pexels", PEXELS_KEY)
        self.urlopen.responses.append(
            FakeResponse(json.dumps(pexels_body()).encode(), content_type="application/json")
        )
        self.assertEqual(stock.search("  PEXELS ", "lighthouse")[0]["provider"], "pexels")


# =========================================================================== validation
class ArgumentValidationTests(_Base):
    def setUp(self):
        super().setUp()
        self.configure("pexels", PEXELS_KEY)

    def test_per_page_rejects_out_of_range_and_non_integers(self):
        for bad in (0, 51, -1, True, False, 10.5, "abc", "", None, [10]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                stock.search("pexels", "x", per_page=bad)
        self.assertEqual(self.urlopen.calls, [])

    def test_per_page_boundaries_and_digit_strings_accepted(self):
        for value in (1, 50, "7"):
            self.urlopen.responses.append(
                FakeResponse(json.dumps(pexels_body()).encode(), content_type="application/json")
            )
            self.assertEqual(len(stock.search("pexels", "x", per_page=value)), 1)
        self.assertEqual(len(self.urlopen.calls), 3)

    def test_query_validation(self):
        for bad in ("", "   ", None, 42, ["x"], "x" * 201):
            with self.assertRaises(ValueError, msg=repr(bad)):
                stock.search("pexels", bad)
        self.assertEqual(self.urlopen.calls, [])

    def test_kind_accepts_stills_and_rejects_video(self):
        for kind in ("photo", "image", " PHOTO "):
            self.urlopen.responses.append(
                FakeResponse(json.dumps(pexels_body()).encode(), content_type="application/json")
            )
            stock.search("pexels", "x", kind=kind)
        for bad in ("video", "gif", "", None, 1):
            with self.assertRaises(ValueError, msg=repr(bad)):
                stock.search("pexels", "x", kind=bad)
        self.assertEqual(len(self.urlopen.calls), 3)


# =========================================================================== search
class PexelsSearchTests(_Base):
    def test_request_uses_header_auth_and_documented_endpoint(self):
        self.run_search("pexels")
        call = self.urlopen.calls[0]
        parts = urllib.parse.urlsplit(call["url"])
        self.assertEqual(parts.scheme, "https")
        self.assertEqual(parts.netloc, "api.pexels.com")
        self.assertEqual(parts.path, "/v1/search")
        params = urllib.parse.parse_qs(parts.query)
        self.assertEqual(params["query"], ["lighthouse"])
        self.assertEqual(params["per_page"], ["10"])
        self.assertEqual(call["method"], "GET")
        self.assertEqual(header(call, "Authorization"), PEXELS_KEY)
        self.assertEqual(header(call, "Accept"), "application/json")
        self.assertNotIn(PEXELS_KEY, call["url"])
        self.assertEqual(call["timeout"], stock.SEARCH_TIMEOUT)
        self.assertIsNone(call["data"])

    def test_results_have_the_documented_shape(self):
        results = self.run_search("pexels")
        self.assertEqual(len(results), 1)  # three malformed/off-CDN hits were dropped
        row = results[0]
        self.assertEqual(set(row), RESULT_KEYS)
        self.assertEqual(row["provider"], "pexels")
        self.assertEqual(row["id"], 123)
        self.assertEqual(row["width"], 4000)
        self.assertEqual(row["height"], 3000)
        self.assertEqual(row["url"], PEXELS_IMAGE)
        self.assertEqual(row["preview_url"], "https://images.pexels.com/photos/123/medium.jpg")
        self.assertEqual(row["photographer"], "Ada Lovelace")
        self.assertEqual(row["licence"], "pexels")
        self.assertEqual(row["source_page"], PEXELS_PAGE)

    def test_search_downloads_nothing(self):
        self.run_search("pexels")
        self.assertEqual(len(self.urlopen.calls), 1)  # just the metadata call
        self.assertEqual(self.media_files(), [])
        self.assertEqual(self.fake.calls, [])

    def test_offdomain_and_bad_scheme_hits_are_dropped(self):
        body = {"photos": [
            {"id": 1, "src": {"original": "https://images.pexels.com.evil.example/x.jpg"}},
            {"id": 2, "src": {"original": "https://evil.example/x.jpg"}},
            {"id": 3, "src": {"original": "file:///etc/passwd"}},
            {"id": 4, "src": {"original": "javascript:alert(1)"}},
        ]}
        self.assertEqual(self.run_search("pexels", body), [])

    def test_preview_falls_back_to_full_image(self):
        body = {"photos": [{"id": 9, "src": {"original": PEXELS_IMAGE, "medium": "https://evil.example/m.jpg"}}]}
        row = self.run_search("pexels", body)[0]
        self.assertEqual(row["preview_url"], PEXELS_IMAGE)

    def test_source_page_falls_back_to_the_validated_image_url(self):
        body = {"photos": [{"id": 9, "url": "https://evil.example/page", "src": {"original": PEXELS_IMAGE}}]}
        row = self.run_search("pexels", body)[0]
        self.assertEqual(row["source_page"], PEXELS_IMAGE)

    def test_http_error_is_a_typed_request_error(self):
        self.configure("pexels", PEXELS_KEY)
        self.urlopen.error = urllib.error.HTTPError(
            "https://api.pexels.com/v1/search", 429, "Too Many Requests", {}, io.BytesIO(b"")
        )
        with self.assertRaises(stock.StockRequestError) as ctx:
            stock.search("pexels", "x")
        self.assertIn("429", str(ctx.exception))
        self.assertNotIn(PEXELS_KEY, str(ctx.exception))

    def test_network_error_is_a_typed_request_error(self):
        self.configure("pexels", PEXELS_KEY)
        self.urlopen.error = urllib.error.URLError("connection refused")
        with self.assertRaises(stock.StockRequestError):
            stock.search("pexels", "x")

    def test_timeout_is_a_typed_request_error(self):
        self.configure("pexels", PEXELS_KEY)
        self.urlopen.error = TimeoutError()
        with self.assertRaises(stock.StockRequestError):
            stock.search("pexels", "x")

    def test_invalid_json_is_rejected(self):
        self.configure("pexels", PEXELS_KEY)
        self.urlopen.responses.append(FakeResponse(b"<html>oops</html>", content_type="text/html"))
        with self.assertRaises(stock.StockRequestError):
            stock.search("pexels", "x")

    def test_unexpected_shapes_are_rejected(self):
        self.configure("pexels", PEXELS_KEY)
        for payload in (b"[]", b'{"photos": "nope"}', b'{"nope": 1}'):
            self.urlopen.responses.append(FakeResponse(payload, content_type="application/json"))
            with self.assertRaises(stock.StockRequestError, msg=payload):
                stock.search("pexels", "x")

    def test_non_2xx_status_without_exception_is_rejected(self):
        self.configure("pexels", PEXELS_KEY)
        self.urlopen.responses.append(
            FakeResponse(b"{}", status=503, content_type="application/json")
        )
        with self.assertRaises(stock.StockRequestError) as ctx:
            stock.search("pexels", "x")
        self.assertIn("503", str(ctx.exception))

    def test_body_read_failure_is_a_typed_request_error(self):
        self.configure("pexels", PEXELS_KEY)
        self.urlopen.responses.append(
            FakeResponse(
                b"", content_type="application/json",
                read_error=http.client.IncompleteRead(b"partial"),
            )
        )
        with self.assertRaises(stock.StockRequestError):
            stock.search("pexels", "x")


class PixabaySearchTests(_Base):
    def test_documented_query_auth_and_response_mapping(self):
        results = self.run_search("pixabay")
        call = self.urlopen.calls[0]
        parts = urllib.parse.urlsplit(call["url"])
        self.assertEqual(parts.netloc, "pixabay.com")
        self.assertEqual(parts.path, "/api/")
        params = urllib.parse.parse_qs(parts.query)
        self.assertEqual(params["key"], [PIXABAY_KEY])
        self.assertEqual(params["q"], ["lighthouse"])
        self.assertEqual(params["per_page"], ["10"])
        self.assertEqual(params["image_type"], ["photo"])
        self.assertEqual(params["safesearch"], ["true"])
        self.assertIsNone(header(call, "Authorization"))
        self.assertEqual(call["method"], "GET")

        row = results[0]
        self.assertEqual(set(row), RESULT_KEYS)
        self.assertEqual(row["provider"], "pixabay")
        self.assertEqual(row["id"], 12345)
        self.assertEqual(row["width"], 1920)
        self.assertEqual(row["height"], 1280)
        self.assertEqual(row["url"], PIXABAY_IMAGE)
        self.assertTrue(row["preview_url"].startswith("https://cdn.pixabay.com/"))
        self.assertEqual(row["photographer"], "Grace Hopper")
        self.assertEqual(row["licence"], "pixabay")
        self.assertEqual(row["source_page"], PIXABAY_PAGE)

    def test_error_messages_never_echo_the_key(self):
        self.configure("pixabay", PIXABAY_KEY)
        self.urlopen.error = urllib.error.URLError(
            f"gateway rejected http://pixabay.com/api/?key={PIXABAY_KEY}&q=x"
        )
        with self.assertRaises(stock.StockRequestError) as ctx:
            stock.search("pixabay", "x")
        message = str(ctx.exception)
        self.assertNotIn(PIXABAY_KEY, message)
        self.assertNotIn("?key=", message)

    def test_scrub_redacts_urls_and_both_keys(self):
        self.configure("pexels", PEXELS_KEY)
        self.configure("pixabay", PIXABAY_KEY)
        text = f"see https://pixabay.com/x?key={PIXABAY_KEY} and {PEXELS_KEY}\nmore"
        scrubbed = stock._scrub(text)
        self.assertNotIn(PIXABAY_KEY, scrubbed)
        self.assertNotIn(PEXELS_KEY, scrubbed)
        self.assertNotIn("?key=", scrubbed)
        self.assertNotIn("\n", scrubbed)

    def test_pixabay_hit_withoffdomain_image_is_dropped(self):
        body = {"hits": [{"id": 1, "largeImageURL": "https://evil.example/a.jpg"}]}
        self.assertEqual(self.run_search("pixabay", body), [])


# =========================================================================== import
class ImportAssetTests(_Base):
    def test_happy_path_writes_file_row_and_provenance(self):
        self.fake.add_brand("creatoros", 7)
        body = b"\xff\xd8\xffreal-jpeg-bytes"
        result = self.prepare_import("pexels", body)

        imported = stock.import_asset("pexels", result, brand="creatoros")

        self.assertEqual(
            imported,
            {"asset_id": 1, "file": "stock_pexels_123.jpg", "licence": "pexels"},
        )
        path = pathlib.Path(self.media) / "stock_pexels_123.jpg"
        self.assertTrue(path.is_file())
        self.assertEqual(path.read_bytes(), body)
        self.assertEqual(self.media_files(), ["stock_pexels_123.jpg"])  # no .part left

        row = self.fake.assets[1]
        self.assertEqual(row["brand_id"], 7)
        self.assertEqual(row["prompt"], "pexels stock 123")
        self.assertEqual(row["file"], "stock_pexels_123.jpg")
        self.assertEqual(row["width"], 4000)
        self.assertEqual(row["height"], 3000)
        self.assertEqual(row["model"], "pexels")
        self.assertEqual(row["licence"], "pexels")
        self.assertEqual(row["source_url"], PEXELS_PAGE)
        self.assertEqual(row["prompt_sha256"], provenance.prompt_sha256("pexels stock 123"))
        self.assertEqual(len(self.fake.tx_calls()), 1)

    def test_download_request_shape(self):
        self.prepare_import()
        stock.import_asset("pexels", result_dict())
        call = self.urlopen.calls[0]
        self.assertEqual(call["url"], PEXELS_IMAGE)
        self.assertEqual(call["method"], "GET")
        self.assertEqual(header(call, "Accept"), "image/*")
        self.assertEqual(header(call, "User-Agent"), stock.USER_AGENT)
        self.assertEqual(call["timeout"], stock.DOWNLOAD_TIMEOUT)
        self.assertIsNone(call["data"])

    def test_network_happens_after_brand_lookup_and_before_the_transaction(self):
        self.fake.add_brand("creatoros", 7)
        self.prepare_import()
        stock.import_asset("pexels", result_dict(), brand="creatoros")
        self.assertEqual(self.sequence, ["query", "network", "tx", "cursor", "cursor"])

    def test_rejected_result_urls(self):
        cases = (
            "https://evil.example/x.jpg",
            "https://images.pexels.com.evil.example/x.jpg",
            "https://images.pexels.com@evil.example/x.jpg",
            "ftp://images.pexels.com/x.jpg",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "/relative/x.jpg",
            "",
            None,
        )
        self.configure("pexels", PEXELS_KEY)
        for url in cases:
            with self.assertRaises(ValueError, msg=repr(url)):
                stock.import_asset("pexels", result_dict(url=url))
        self.assertEqual(self.urlopen.calls, [])
        self.assertEqual(self.fake.calls, [])

    def test_userinfo_url_is_rejected(self):
        self.configure("pexels", PEXELS_KEY)
        with self.assertRaises(ValueError):
            stock.import_asset(
                "pexels", result_dict(url="https://user:pass@images.pexels.com/x.jpg")
            )
        self.assertEqual(self.urlopen.calls, [])

    def test_http_scheme_is_allowed_for_the_cdn(self):
        self.prepare_import(result=result_dict(url="http://images.pexels.com/photos/123/a.jpg"))
        stock.import_asset("pexels", result_dict(url="http://images.pexels.com/photos/123/a.jpg"))
        self.assertEqual(self.urlopen.calls[0]["url"], "http://images.pexels.com/photos/123/a.jpg")

    def test_result_must_be_an_object_with_matching_provider(self):
        self.configure("pexels", PEXELS_KEY)
        for bad in (None, [], "x", 42):
            with self.assertRaises(ValueError):
                stock.import_asset("pexels", bad)
        with self.assertRaises(ValueError):
            stock.import_asset("pexels", result_dict(provider="pixabay"))
        self.assertEqual(self.urlopen.calls, [])

    def test_result_id_must_be_a_positive_integer(self):
        self.configure("pexels", PEXELS_KEY)
        for bad in (0, -2, "abc", "../../etc/passwd", True, 1.5, None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                stock.import_asset("pexels", result_dict(id=bad))
        self.assertEqual(self.urlopen.calls, [])
        self.assertEqual(self.media_files(), [])

    def test_licence_comes_from_the_provider_not_from_the_result(self):
        self.prepare_import(result=result_dict(licence="cc0"))
        imported = stock.import_asset("pexels", result_dict(licence="cc0"))
        self.assertEqual(imported["licence"], "pexels")
        self.assertEqual(self.fake.assets[1]["licence"], "pexels")

    def test_prompt_uses_query_then_title_then_fallback(self):
        cases = (
            ({"query": "  a  lighthouse  at dusk "}, "a lighthouse at dusk"),
            ({"title": "Harbour lights"}, "Harbour lights"),
            ({}, "pexels stock 7"),
        )
        for index, (extra, expected) in enumerate(cases):
            body = b"img"
            self.prepare_import(result=result_dict(id=5 + index, **extra))
            stock.import_asset("pexels", result_dict(id=5 + index, **extra))
            self.assertEqual(self.fake.assets[index + 1]["prompt"], expected)

    def test_brand_resolution_uses_the_name_and_workspace(self):
        self.fake.add_brand("creatoros", 7)
        self.prepare_import()
        stock.import_asset("pexels", result_dict(), brand="creatoros")
        brand_calls = [c for c in self.fake.calls if "from brand" in c["sql"]]
        self.assertEqual(len(brand_calls), 1)
        self.assertEqual(brand_calls[0]["params"], ("creatoros",))
        self.assertEqual(brand_calls[0]["ws"], WORKSPACE)

    def test_unknown_brand_fails_before_download(self):
        self.configure("pexels", PEXELS_KEY)
        with self.assertRaises(ValueError):
            stock.import_asset("pexels", result_dict(), brand="ghost")
        self.assertEqual(self.urlopen.calls, [])
        self.assertEqual(self.media_files(), [])

    def test_no_brand_means_null_brand_id_and_no_lookup(self):
        self.prepare_import()
        stock.import_asset("pexels", result_dict())
        self.assertIsNone(self.fake.assets[1]["brand_id"])
        self.assertEqual([c for c in self.fake.calls if "from brand" in c["sql"]], [])

    def test_declared_content_length_over_cap_is_refused_before_reading(self):
        self.configure("pexels", PEXELS_KEY)
        self.urlopen.responses.append(
            FakeResponse(
                b"x", content_type="image/jpeg",
                headers={"Content-Length": str(stock.MAX_DOWNLOAD_BYTES + 1)},
            )
        )
        with self.assertRaises(stock.StockRequestError) as ctx:
            stock.import_asset("pexels", result_dict())
        self.assertIn("cap", str(ctx.exception))
        self.assertEqual(self.media_files(), [])
        self.assertEqual(self.fake.calls, [])

    def test_streamed_body_over_cap_leaves_no_file(self):
        self.configure("pexels", PEXELS_KEY)
        with mock.patch.object(stock, "MAX_DOWNLOAD_BYTES", 1024):
            self.urlopen.responses.append(
                FakeResponse(b"x" * 4096, content_type="image/jpeg", chunk_size=512)
            )
            with self.assertRaises(stock.StockRequestError):
                stock.import_asset("pexels", result_dict())
        self.assertEqual(self.media_files(), [])
        self.assertEqual(self.fake.calls, [])

    def test_content_type_must_be_image_star(self):
        self.configure("pexels", PEXELS_KEY)
        for content_type in ("text/html", "application/json", "image", "", None):
            self.urlopen.responses.append(FakeResponse(b"data", content_type=content_type))
            with self.assertRaises(stock.StockRequestError, msg=repr(content_type)):
                stock.import_asset("pexels", result_dict())
        self.assertEqual(self.media_files(), [])

    def test_content_type_parameters_are_tolerated(self):
        self.configure("pexels", PEXELS_KEY)
        self.urlopen.responses.append(
            FakeResponse(b"image", content_type="image/jpeg; charset=binary")
        )
        self.assertEqual(stock.import_asset("pexels", result_dict())["asset_id"], 1)

    def test_empty_body_is_refused(self):
        self.configure("pexels", PEXELS_KEY)
        self.urlopen.responses.append(FakeResponse(b"", content_type="image/jpeg"))
        with self.assertRaises(stock.StockRequestError):
            stock.import_asset("pexels", result_dict())
        self.assertEqual(self.media_files(), [])

    def test_download_read_failure_is_a_typed_error_and_leaves_no_file(self):
        self.configure("pexels", PEXELS_KEY)
        self.urlopen.responses.append(
            FakeResponse(
                b"img", content_type="image/jpeg",
                read_error=OSError("connection reset by peer"),
            )
        )
        with self.assertRaises(stock.StockRequestError):
            stock.import_asset("pexels", result_dict())
        self.assertEqual(self.media_files(), [])
        self.assertEqual(self.fake.calls, [])

    def test_pixabay_cdn_is_allowed_and_licence_is_pixabay(self):
        self.configure("pixabay", PIXABAY_KEY)
        self.urlopen.responses.append(FakeResponse(b"pixabay-bytes", content_type="image/png"))
        imported = stock.import_asset(
            "pixabay",
            {
                "provider": "pixabay",
                "id": 12345,
                "width": 1920,
                "height": 1280,
                "url": PIXABAY_IMAGE,
                "source_page": PIXABAY_PAGE,
            },
        )
        self.assertEqual(imported["file"], "stock_pixabay_12345.jpg")
        self.assertEqual(imported["licence"], "pixabay")
        self.assertEqual(self.fake.assets[1]["model"], "pixabay")

    def test_sql_is_parameterized_and_binds_every_placeholder(self):
        self.fake.add_brand("creatoros", 7)
        self.prepare_import(result=result_dict(query="a secret-ish query"))
        stock.import_asset("pexels", result_dict(query="a secret-ish query"), brand="creatoros")
        for call in self.fake.statements():
            self.assertEqual(placeholders(call["raw_sql"]), len(call["params"]), call["sql"][:100])
            self.assertNotIn("secret-ish", call["sql"])
            self.assertNotIn("creatoros", call["sql"])

    def test_sql_is_ddl_free(self):
        self.prepare_import()
        stock.import_asset("pexels", result_dict())
        banned = ("create ", "alter ", "drop ", "truncate", "delete ", "grant ")
        for call in self.fake.statements():
            for word in banned:
                self.assertNotIn(word, call["sql"], call["sql"][:100])

    def test_db_failure_removes_the_newly_downloaded_file(self):
        self.configure("pexels", PEXELS_KEY)
        self.urlopen.responses.append(FakeResponse(b"img", content_type="image/jpeg"))
        self.fake.fail_execute = True
        with self.assertRaises(RuntimeError):
            stock.import_asset("pexels", result_dict())
        self.assertEqual(self.media_files(), [])

    def test_db_failure_keeps_a_preexisting_file(self):
        self.configure("pexels", PEXELS_KEY)
        existing = pathlib.Path(self.media) / "stock_pexels_123.jpg"
        existing.write_bytes(b"older import")
        self.urlopen.responses.append(FakeResponse(b"new img", content_type="image/jpeg"))
        self.fake.fail_execute = True
        with self.assertRaises(RuntimeError):
            stock.import_asset("pexels", result_dict())
        self.assertTrue(existing.is_file())

    def test_same_result_imported_twice_creates_two_rows_same_file(self):
        self.prepare_import()
        self.prepare_import()
        first = stock.import_asset("pexels", result_dict())
        second = stock.import_asset("pexels", result_dict())
        self.assertEqual(first["file"], second["file"])
        self.assertNotEqual(first["asset_id"], second["asset_id"])
        self.assertEqual(len(self.fake.assets), 2)
        self.assertEqual(self.media_files(), ["stock_pexels_123.jpg"])

    def test_asset_statements_are_not_tenant_filtered_but_tx_is_pinned(self):
        self.prepare_import()
        stock.import_asset("pexels", result_dict())
        self.assertEqual(self.fake.tx_calls()[0]["ws"], WORKSPACE)
        for call in self.fake.statements():
            self.assertNotIn("workspace_id", call["sql"])

    def test_logs_never_contain_the_query_or_the_cdn_url(self):
        self.prepare_import(result=result_dict(query="SECRET-BRIEF-MARKER"))
        with self.assertLogs("stock", level="INFO") as captured:
            stock.import_asset("pexels", result_dict(query="SECRET-BRIEF-MARKER"))
        output = "\n".join(captured.output)
        self.assertIn("stock_pexels_123.jpg", output)
        self.assertNotIn("SECRET-BRIEF-MARKER", output)
        self.assertNotIn("images.pexels.com", output)
        self.assertNotIn(PEXELS_KEY, output)

    def test_provenance_prompt_hash_is_over_the_prompt_text(self):
        self.prepare_import(result=result_dict(query="lighthouse at dusk"))
        stock.import_asset("pexels", result_dict(query="lighthouse at dusk"))
        self.assertEqual(
            self.fake.assets[1]["prompt_sha256"],
            provenance.prompt_sha256("lighthouse at dusk"),
        )


# =========================================================================== media dir
class MediaDirTests(unittest.TestCase):
    def test_media_dir_wins_over_media(self):
        with mock.patch.dict(os.environ, {"MEDIA_DIR": "/srv/media-a", "MEDIA": "/srv/media-b"}):
            self.assertEqual(stock.media_dir(), pathlib.Path("/srv/media-a"))

    def test_media_used_when_media_dir_absent(self):
        with mock.patch.dict(os.environ, {"MEDIA": "/srv/media-b"}):
            os.environ.pop("MEDIA_DIR", None)
            self.assertEqual(stock.media_dir(), pathlib.Path("/srv/media-b"))

    def test_default_is_media(self):
        with mock.patch.dict(os.environ, {"MEDIA_DIR": "", "MEDIA": ""}):
            self.assertEqual(stock.media_dir(), pathlib.Path("/media"))


# =========================================================================== describe
class DescribeTests(_Base):
    def test_not_configured_is_honest(self):
        table = stock.describe()
        self.assertEqual(set(table), {"pexels", "pixabay"})
        for value in table.values():
            self.assertFalse(value["configured"])
            self.assertEqual(len(value["env_required"]), 1)
            self.assertTrue(value["env_required"][0].endswith("_API_KEY"))
        self.assertEqual(table["pexels"]["env_required"], ["PEXELS_API_KEY"])
        self.assertEqual(table["pixabay"]["env_required"], ["PIXABAY_API_KEY"])
        self.assertEqual(table["pexels"]["licence"], "pexels")
        self.assertEqual(table["pexels"]["max_download_bytes"], stock.MAX_DOWNLOAD_BYTES)

    def test_configured_turns_true_per_provider(self):
        self.configure("pexels", PEXELS_KEY)
        table = stock.describe()
        self.assertTrue(table["pexels"]["configured"])
        self.assertFalse(table["pixabay"]["configured"])

    def test_describe_exposes_no_secret_values(self):
        self.configure("pexels", PEXELS_KEY)
        self.configure("pixabay", PIXABAY_KEY)
        rendered = repr(stock.describe())
        self.assertNotIn(PEXELS_KEY, rendered)
        self.assertNotIn(PIXABAY_KEY, rendered)


# =========================================================================== safety
class SafetyTests(_Base):
    def test_placeholders_never_leak_the_key_into_sql(self):
        self.run_search("pixabay")
        for call in self.fake.statements():
            self.assertNotIn(PIXABAY_KEY, call["sql"])

    def test_no_ddl_in_search_or_describe(self):
        self.run_search("pexels")
        stock.describe()
        for call in self.fake.statements():
            self.assertTrue(call["sql"].startswith(("select", "update")), call["sql"][:80])

    def test_import_does_not_write_usage_or_content_version(self):
        self.prepare_import()
        stock.import_asset("pexels", result_dict())
        for call in self.fake.statements():
            self.assertNotIn("usage_entry", call["sql"])
            self.assertNotIn("content_version", call["sql"])


if __name__ == "__main__":
    unittest.main()
