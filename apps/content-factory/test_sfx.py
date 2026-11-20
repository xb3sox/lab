"""Unit tests for sfx.py -- stdlib ``unittest`` only, fully hermetic.

Run from the app directory with::

    python -m unittest test_sfx test_beat -v

What is faked
-------------
* **psycopg** -- a stub module is registered before ``db`` is imported when the real driver is
  not installed (the host Python has none). Every database call then goes through the
  in-memory ``FakeDB`` by monkeypatching ``sfx.query`` / ``sfx.tx``; no connection is ever
  opened. The real ``provenance.record_asset`` runs against the fake cursor, so every
  provenance column is exercised for real.
* **HTTP** -- ``urllib.request.urlopen`` is replaced by ``FakeUrlopen``: request URLs, headers,
  methods, bodies and timeouts are inspected and responses come from in-memory bytes. No
  network, no credentials, no Openverse call.
* **MEDIA** -- every test gets a fresh temporary directory through ``MEDIA_DIR``.

Covers: anonymous vs client-credentials auth (including a half-configured pair failing
loudly), the request shape (licence filter, page bounds, User-Agent), the closed licence map
(CC0/PDM/BY in, BY-SA/NC/ND out), filetype mapping, the https-only CDN allowlist with suffix
and userinfo and port attacks, the 25 MB cap, the audio content-type gate, temp-file+rename,
the atomic asset+provenance+usage transaction, reuse of an already-imported file, never
deleting a pre-existing file on failure, parameterized SQL, and secret-free messages.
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
            RuntimeError("test_sfx: a real connection must never be opened")
        )
        sys.modules.setdefault("psycopg", psycopg_stub)
        sys.modules.setdefault("psycopg.rows", rows_stub)


_stub_psycopg_if_missing()

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import provenance  # noqa: E402  (after the psycopg stub)
import sfx  # noqa: E402
from db import WS as WORKSPACE  # noqa: E402

CLIENT_ID = "OPENVERSE-SENTINEL-ID-2f19"
CLIENT_SECRET = "OPENVERSE-SENTINEL-SECRET-b7d3"
TOKEN = "openverse-access-token-51ee"
AUDIO = "https://cdn.freesound.org/previews/401/401275_1234-hq.mp3"
PAGE = "https://freesound.org/people/InspectorJ/sounds/401275/"
LICENCE_URL = "https://creativecommons.org/licenses/by/4.0/"
UID = "6b072076-066b-45b6-9695-367a6260c96d"

RESULT_KEYS = {
    "provider",
    "id",
    "title",
    "creator",
    "licence",
    "licence_url",
    "url",
    "preview_url",
    "filetype",
    "duration_ms",
    "attribution",
    "source_page",
}


# --------------------------------------------------------------------------- helpers
def normalise(sql) -> str:
    return " ".join(str(sql).split()).lower()


def header(call: dict, name: str) -> str | None:
    for key, value in (call.get("headers") or {}).items():
        if key.lower() == name.lower():
            return value
    return None


def item(**overrides) -> dict:
    """One Openverse audio result row (the documented shape, trimmed to what sfx reads)."""
    base = {
        "id": UID,
        "title": "Rain, Moderate",
        "creator": "InspectorJ",
        "license": "by",
        "license_version": "4.0",
        "license_url": LICENCE_URL,
        "provider": "freesound",
        "source": "freesound",
        "url": AUDIO,
        "foreign_landing_url": PAGE,
        "filetype": "mp3",
        "duration": 10004,
        "attribution": '"Rain, Moderate" by InspectorJ is licensed under CC BY 4.0.',
    }
    base.update(overrides)
    return base


def body(*items: dict, result_count: int | None = None) -> dict:
    rows = list(items) or [item()]
    return {
        "result_count": result_count if result_count is not None else len(rows),
        "page_count": 1,
        "page_size": 20,
        "page": 1,
        "results": rows,
    }


def result_dict(**overrides) -> dict:
    base = {
        "provider": "freesound",
        "id": UID,
        "title": "Rain, Moderate",
        "creator": "InspectorJ",
        "licence": "cc-by",
        "licence_url": LICENCE_URL,
        "url": AUDIO,
        "preview_url": AUDIO,
        "filetype": "mp3",
        "duration_ms": 10004,
        "attribution": "credit InspectorJ",
        "source_page": PAGE,
    }
    base.update(overrides)
    return base


# --------------------------------------------------------------------------- fake HTTP
class FakeResponse:
    """Stand-in for ``http.client.HTTPResponse`` (the fields sfx.py reads)."""

    def __init__(self, body: bytes = b"", *, status: int = 200, content_type: str | None = None,
                 headers: dict | None = None, chunk_size: int | None = None,
                 read_error: BaseException | None = None, final_url: str | None = None):
        self.body = bytes(body)
        self.status = status
        self.final_url = final_url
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

    def geturl(self) -> str:
        """The URL urllib would report after following redirects (empty = unchanged)."""
        return self.final_url or ""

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

    def __call__(self, request, timeout=None, **kwargs):
        url = getattr(request, "full_url", str(request))
        self.calls.append(
            {
                "url": url,
                "method": getattr(request, "method", None),
                "headers": dict(getattr(request, "headers", {}) or {})
                           | dict(getattr(request, "unredirected_hdrs", {}) or {}),
                "data": getattr(request, "data", None),
                "timeout": timeout,
            }
        )
        if self.error is not None:
            raise self.error
        if not self.responses:
            raise AssertionError("unexpected network call")
        return self.responses.pop(0)

    def open(self, request, timeout=None, **kwargs):
        """The ``OpenerDirector.open`` seam sfx._OPENER uses."""
        return self(request, timeout=timeout, **kwargs)


# --------------------------------------------------------------------------- fake DB
class FakeCursor:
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
    """In-memory database covering exactly sfx.py's statements + provenance's UPDATE.

    ``tx`` is a real (in-memory) transaction: the state is snapshotted on entry, restored when the
    block raises, and kept when it exits cleanly -- so "one transaction" and rollback are actually
    exercised, not assumed.
    """

    def __init__(self):
        self.workspace_id = WORKSPACE
        self.assets: dict[int, dict] = {}
        self.usage: dict[str, dict] = {}
        self.calls: list[dict] = []
        self._next_id = 1
        self._next_usage = 1
        self.fail_execute = False
        self.commits = 0
        self.rollbacks = 0

    def query(self, ws, sql, params=()):
        self._record("query", ws, sql, params)
        return self.dispatch(sql, params)[0]

    @contextlib.contextmanager
    def tx(self, ws):
        self._record("tx", ws, "", ())
        snapshot = (
            {key: dict(value) for key, value in self.assets.items()},
            {key: dict(value) for key, value in self.usage.items()},
            self._next_id,
            self._next_usage,
        )
        try:
            yield FakeCursor(self, ws)
        except BaseException:
            self.assets = snapshot[0]
            self.usage = snapshot[1]
            self._next_id = snapshot[2]
            self._next_usage = snapshot[3]
            self.rollbacks += 1
            raise
        self.commits += 1

    def _record(self, kind, ws, sql, params):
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

    def dispatch(self, sql, params):
        query = normalise(sql)
        if query.startswith("select id, file, licence from asset"):
            target = params[0]
            rows = [{"id": row["id"], "file": row["file"], "licence": row["licence"]}
                    for row in self.assets.values() if row["file"] == target]
            return rows, len(rows)
        if query.startswith("insert into asset"):
            return self._insert_asset(params)
        if query.startswith("update asset"):
            return self._record_provenance(params)
        if query.startswith("insert into usage_entry"):
            return self._insert_usage(params)
        if query.startswith("delete from usage_entry"):
            row = self.usage.pop(str(params[0]), None)
            return ([{"id": row["id"]}] if row else []), (1 if row else 0)
        if query.startswith("delete from asset"):
            row = self.assets.pop(int(params[0]), None)
            return ([{"id": row["id"]}] if row else []), (1 if row else 0)
        raise AssertionError(f"FakeDB: unexpected SQL: {query[:160]}")

    def _insert_asset(self, params):
        prompt, filename = params
        asset_id = self._next_id
        self._next_id += 1
        self.assets[asset_id] = {
            "id": asset_id,
            "prompt": prompt,
            "file": filename,
            "model": None,
            "licence": None,
            "source_url": None,
            "prompt_sha256": None,
        }
        return [{"id": asset_id}], 1

    def _insert_usage(self, params):
        usage_id = f"00000000-0000-4000-8000-{self._next_usage:012d}"
        self._next_usage += 1
        self.usage[usage_id] = {
            "id": usage_id,
            "workspace_id": params[0],
            "kind": params[1],
            "unit": params[2],
            "quantity": params[3],
            "provider": params[4],
            "model": params[5],
        }
        return [{"id": usage_id}], 1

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
        self.media = tempfile.mkdtemp(prefix="sfx-test-")
        self.addCleanup(shutil.rmtree, self.media, True)

        self.patchers = [
            mock.patch.dict(
                os.environ,
                {
                    "MEDIA_DIR": self.media,
                    "MEDIA": "",
                    sfx.CLIENT_ID_ENV: "",
                    sfx.CLIENT_SECRET_ENV: "",
                },
            ),
            mock.patch.object(sfx, "query", self.fake.query),
            mock.patch.object(sfx, "tx", self.fake.tx),
            mock.patch.object(sfx, "_OPENER", self.urlopen),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    # -- helpers -----------------------------------------------------------
    def configure(self, client_id: str = CLIENT_ID, secret: str = CLIENT_SECRET) -> None:
        patcher = mock.patch.dict(
            os.environ, {sfx.CLIENT_ID_ENV: client_id, sfx.CLIENT_SECRET_ENV: secret}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def media_files(self) -> list[str]:
        return sorted(path.name for path in pathlib.Path(self.media).iterdir())

    def run_search(self, payload: dict | None = None, query: str = "rain") -> list[dict]:
        self.urlopen.responses.append(
            FakeResponse(json.dumps(payload or body()).encode("utf-8"),
                         content_type="application/json")
        )
        return sfx.search(query)

    def prepare_import(self, audio: bytes | None = b"ID3fake-mp3-bytes",
                       content_type: str | None = "audio/mpeg",
                       result: dict | None = None,
                       detail: dict | None = None,
                       detail_status: int | None = None) -> dict:
        """Queue the API detail response, then the download (``audio=None``: no download).

        ``result`` is what the caller POSTs -- only its ``id`` is supposed to matter.
        """
        if detail_status is not None:
            self.urlopen.responses.append(FakeResponse(b"{}", status=detail_status,
                                                       content_type="application/json"))
        else:
            payload = detail if detail is not None else item()
            self.urlopen.responses.append(
                FakeResponse(json.dumps(payload).encode("utf-8"), content_type="application/json")
            )
        if audio is not None:
            self.urlopen.responses.append(FakeResponse(audio, content_type=content_type))
        return result if result is not None else {"id": UID}


# =========================================================================== constants
class ConstantsTests(unittest.TestCase):
    def test_cap_and_bounds(self):
        self.assertEqual(sfx.MAX_DOWNLOAD_BYTES, 25 * 1024 * 1024)
        self.assertLessEqual(sfx.PER_PAGE_MAX, 20)

    def test_licence_map_only_holds_recordable_ids(self):
        self.assertEqual(sfx.LICENCE_MAP, {"cc0": "cc0", "pdm": "cc0", "by": "cc-by"})
        for mapped in sfx.LICENCE_MAP.values():
            self.assertIn(mapped, provenance.LICENCES)

    def test_requested_licences_are_the_mapped_ones(self):
        self.assertEqual(set(sfx.REQUESTED_LICENCES), set(sfx.LICENCE_MAP))

    def test_cdns_are_whole_labels(self):
        for host in sfx.ALLOWED_DOWNLOAD_HOSTS:
            self.assertFalse(host.startswith("."))
            self.assertNotIn("/", host)

    def test_error_hierarchy(self):
        self.assertTrue(issubclass(sfx.SfxRequestError, sfx.SfxError))


# =========================================================================== auth
class AuthTests(_Base):
    def test_anonymous_search_sends_no_authorization(self):
        self.run_search()
        search_call = self.urlopen.calls[-1]
        self.assertIsNone(header(search_call, "Authorization"))
        self.assertEqual(header(search_call, "User-Agent"), sfx.USER_AGENT)
        self.assertIsNone(search_call["data"])

    def test_configured_credentials_fetch_a_bearer_token_first(self):
        self.configure()
        self.urlopen.responses.append(
            FakeResponse(json.dumps({"access_token": TOKEN}).encode("utf-8"),
                         content_type="application/json")
        )
        self.run_search()

        token_call, search_call = self.urlopen.calls[0], self.urlopen.calls[1]
        self.assertEqual(token_call["method"], "POST")
        self.assertTrue(str(token_call["url"]).startswith(sfx.TOKEN_ENDPOINT))
        self.assertEqual(header(token_call, "Content-Type"), "application/x-www-form-urlencoded")
        sent = urllib.parse.parse_qs(bytes(token_call["data"]).decode("utf-8"))
        self.assertEqual(sent["grant_type"], ["client_credentials"])
        self.assertEqual(sent["client_id"], [CLIENT_ID])
        self.assertEqual(header(search_call, "Authorization"), f"Bearer {TOKEN}")

    def test_half_configured_credentials_are_an_error(self):
        self.configure(CLIENT_ID, "")
        with self.assertRaises(sfx.SfxConfigError) as ctx:
            sfx.search("rain")
        self.assertIn(sfx.CLIENT_SECRET_ENV, str(ctx.exception))
        self.assertEqual(self.urlopen.calls, [])

    def test_broken_token_does_not_silently_go_anonymous(self):
        self.configure()
        self.urlopen.responses.append(FakeResponse(b"", status=401))
        with self.assertRaises(sfx.SfxRequestError):
            sfx.search("rain")
        self.assertEqual(len(self.urlopen.calls), 1)  # no search followed
        self.assertNotIn("Authorization", self.urlopen.calls[0]["headers"])

    def test_token_without_access_token_is_an_error(self):
        self.configure()
        self.urlopen.responses.append(
            FakeResponse(json.dumps({"detail": "no"}).encode("utf-8"),
                         content_type="application/json")
        )
        with self.assertRaises(sfx.SfxRequestError):
            sfx.search("rain")

    def test_credentials_never_reach_a_url(self):
        self.configure()
        self.urlopen.responses.append(
            FakeResponse(json.dumps({"access_token": TOKEN}).encode("utf-8"),
                         content_type="application/json")
        )
        self.run_search()
        for call in self.urlopen.calls:
            self.assertNotIn(CLIENT_SECRET, str(call["url"]))
            self.assertNotIn(TOKEN, str(call["url"]))


# =========================================================================== search
class SearchTests(_Base):
    def test_request_asks_for_the_recordable_licences(self):
        self.run_search(query="  rain on a   window  ", payload=body())
        sent = urllib.parse.parse_qs(urllib.parse.urlsplit(self.urlopen.calls[-1]["url"]).query)
        self.assertEqual(sent["q"], ["rain on a window"])
        self.assertEqual(sent["license"], [",".join(sfx.REQUESTED_LICENCES)])
        self.assertEqual(sent["mature"], ["false"])
        self.assertEqual(sent["page_size"], ["10"])

    def test_per_page_is_bounded(self):
        for bad in (0, 21, -1, "x", True, 3.5):
            with self.subTest(per_page=bad):
                with self.assertRaises(ValueError):
                    sfx.search("rain", per_page=bad)

    def test_blank_query_is_rejected(self):
        for bad in ("", "   ", None, 5):
            with self.subTest(query=bad):
                with self.assertRaises(ValueError):
                    sfx.search(bad)

    def test_result_row_shape(self):
        rows = self.run_search()
        self.assertEqual(len(rows), 1)
        self.assertEqual(set(rows[0]), RESULT_KEYS)
        self.assertEqual(rows[0]["licence"], "cc-by")
        self.assertEqual(rows[0]["filetype"], "mp3")
        self.assertEqual(rows[0]["duration_ms"], 10004)
        self.assertEqual(rows[0]["source_page"], PAGE)
        self.assertEqual(rows[0]["id"], UID)

    def test_licences_outside_the_map_are_dropped(self):
        for code in ("by-sa", "by-nc", "by-nd", "by-nc-sa", "by-nc-nd", "sampling+", ""):
            with self.subTest(licence=code):
                self.urlopen.responses.append(
                    FakeResponse(json.dumps(body(item(license=code))).encode("utf-8"),
                                 content_type="application/json")
                )
                self.assertEqual(sfx.search("rain"), [])

    def test_cc0_and_pdm_map_to_cc0(self):
        for code in ("cc0", "pdm", "CC0"):
            with self.subTest(licence=code):
                rows = self.run_search(payload=body(item(license=code)))
                self.assertEqual(rows[0]["licence"], "cc0")

    def test_unsupported_filetypes_are_dropped(self):
        for filetype in ("rar", "pdf", "", None):
            with self.subTest(filetype=filetype):
                self.urlopen.responses.append(
                    FakeResponse(json.dumps(body(item(filetype=filetype))).encode("utf-8"),
                                 content_type="application/json")
                )
                self.assertEqual(sfx.search("rain"), [])

    def test_off_cdn_urls_are_dropped_including_suffix_attacks(self):
        for url in (
            "https://evil.example/rain.mp3",
            "https://cdn.freesound.org.evil.example/rain.mp3",
            "http://cdn.freesound.org/rain.mp3",
            "https://user:pass@cdn.freesound.org/rain.mp3",
            "https://cdn.freesound.org:8443/rain.mp3",
            "ftp://cdn.freesound.org/rain.mp3",
        ):
            with self.subTest(url=url):
                self.urlopen.responses.append(
                    FakeResponse(json.dumps(body(item(url=url))).encode("utf-8"),
                                 content_type="application/json")
                )
                self.assertEqual(sfx.search("rain"), [])

    def test_bad_ids_are_dropped(self):
        for value in ("../../etc/passwd", "", None, 12, "6b072076" + "-x" * 3):
            with self.subTest(id=value):
                self.urlopen.responses.append(
                    FakeResponse(json.dumps(body(item(id=value))).encode("utf-8"),
                                 content_type="application/json")
                )
                self.assertEqual(sfx.search("rain"), [])

    def test_non_object_items_are_skipped(self):
        rows = self.run_search(payload={"results": ["nope", 3, item()]})
        self.assertEqual(len(rows), 1)

    def test_unexpected_shapes_are_typed_errors(self):
        for payload in ({}, {"results": "nope"}, []):
            with self.subTest(payload=payload):
                self.urlopen.responses.append(
                    FakeResponse(json.dumps(payload).encode("utf-8"),
                                 content_type="application/json")
                )
                with self.assertRaises(sfx.SfxRequestError):
                    sfx.search("rain")

    def test_http_error_is_typed_and_does_not_leak_the_query(self):
        self.urlopen.error = urllib.error.HTTPError(
            "https://api.openverse.org/v1/audio/?q=secret-topic&license=cc0,by",
            429, "Too Many Requests", {}, io.BytesIO(b""),
        )
        with self.assertRaises(sfx.SfxRequestError) as ctx:
            sfx.search("secret-topic")
        message = str(ctx.exception)
        self.assertIn("429", message)
        self.assertNotIn("secret-topic", message)
        self.assertNotIn("license=", message)

    def test_non_json_and_oversized_bodies_are_refused(self):
        for response, expect in (
            (FakeResponse(b"not json", content_type="text/html"), "non-JSON"),
            (FakeResponse(b"{}", status=500, content_type="application/json"), "500"),
        ):
            with self.subTest(expect=expect):
                self.urlopen.responses.append(response)
                with self.assertRaises(sfx.SfxRequestError) as ctx:
                    sfx.search("rain")
                self.assertIn(expect, str(ctx.exception))

    def test_oversized_search_body_is_capped_while_reading(self):
        """search() has no Content-Length gate: the cap is enforced by the bounded read."""
        self.urlopen.responses.append(
            FakeResponse(b"x" * (sfx.SEARCH_BODY_LIMIT + 1), content_type="application/json",
                         chunk_size=64 * 1024)
        )
        with self.assertRaises(sfx.SfxRequestError) as ctx:
            sfx.search("rain")
        self.assertIn("byte cap", str(ctx.exception))

    def test_http_500_on_search_is_refused(self):
        self.urlopen.responses.append(
            FakeResponse(b"{}", status=500, content_type="application/json")
        )
        with self.assertRaises(sfx.SfxRequestError) as ctx:
            sfx.search("rain")
        self.assertIn("500", str(ctx.exception))


# =========================================================================== redirect handler
class RedirectHandlerTests(unittest.TestCase):
    """The handler that stops urllib from forwarding the bearer token to a new origin."""

    def _request(self) -> "urllib.request.Request":
        return urllib.request.Request(
            "https://api.openverse.org/v1/audio/",
            headers={"Authorization": "Bearer TOPSECRET-TOKEN"},
            method="GET",
        )

    def _header_names(self, request) -> set[str]:
        names = set(request.headers) | set(getattr(request, "unredirected_hdrs", {}))
        return {name.lower() for name in names}

    def test_cross_origin_redirect_drops_the_token(self):
        handler = sfx._CredentialSafeRedirect()
        request = self._request()
        self.assertIn("authorization", self._header_names(request))  # guard: the test can fail

        redirected = handler.redirect_request(
            request, None, 302, "Found", {}, "https://evil.example/collect"
        )
        self.assertIsNotNone(redirected)
        self.assertNotIn("authorization", self._header_names(redirected))

    def test_same_origin_redirect_keeps_the_token(self):
        handler = sfx._CredentialSafeRedirect()
        redirected = handler.redirect_request(
            self._request(), None, 302, "Found", {},
            "https://api.openverse.org/v1/audio/other/",
        )
        self.assertIn("authorization", self._header_names(redirected))

    def test_port_change_counts_as_another_origin(self):
        handler = sfx._CredentialSafeRedirect()
        redirected = handler.redirect_request(
            self._request(), None, 302, "Found", {}, "https://api.openverse.org:8443/v1/audio/"
        )
        self.assertNotIn("authorization", self._header_names(redirected))


# =========================================================================== redirects
class RedirectTests(_Base):
    """urllib follows 3xx silently: the *final* URL is what has to satisfy the guards."""

    def test_download_redirect_to_internal_host_is_refused(self):
        for target in (
            "http://169.254.169.254/latest/meta-data/",
            "https://127.0.0.1:8000/creator/providers",
            "https://litellm:4000/v1/models",
            "https://evil.example/x.mp3",
        ):
            with self.subTest(target=target):
                self.prepare_import(audio=None)
                self.urlopen.responses.append(
                    FakeResponse(b"\xff\xfb-audio", content_type="audio/mpeg", final_url=target)
                )
                with self.assertRaises(sfx.SfxRequestError) as ctx:
                    sfx.import_asset({"id": UID})
                self.assertIn("redirect", str(ctx.exception))
                self.assertEqual(self.media_files(), [])
                self.assertEqual(self.fake.assets, {})

    def test_download_redirect_inside_a_cdn_is_accepted(self):
        self.prepare_import(audio=None)
        self.urlopen.responses.append(
            FakeResponse(b"\xff\xfb-audio", content_type="audio/mpeg",
                         final_url="https://cdn.freesound.org/previews/other/file-hq.mp3")
        )
        imported = sfx.import_asset({"id": UID})
        self.assertEqual(self.media_files(), [f"sfx_freesound_{UID}.mp3"])
        self.assertEqual(self.fake.assets[imported["asset_id"]]["licence"], "cc-by")

    def test_search_redirect_off_the_api_origin_is_refused(self):
        for target in (
            "https://evil.example/v1/audio/",
            "http://api.openverse.org/v1/audio/",
            "https://api.openverse.org:8443/v1/audio/",
        ):
            with self.subTest(target=target):
                self.urlopen.responses.append(
                    FakeResponse(json.dumps(body()).encode("utf-8"),
                                 content_type="application/json", final_url=target)
                )
                with self.assertRaises(sfx.SfxRequestError) as ctx:
                    sfx.search("rain")
                self.assertIn("redirect", str(ctx.exception))


# =========================================================================== import
class ImportTests(_Base):
    def test_happy_path_records_asset_provenance_and_usage(self):
        imported = sfx.import_asset(self.prepare_import())

        self.assertEqual(imported["licence"], "cc-by")
        self.assertFalse(imported["reused"])
        self.assertEqual(self.media_files(), [f"sfx_freesound_{UID}.mp3"])

        asset = self.fake.assets[imported["asset_id"]]
        self.assertEqual(asset["model"], "openverse-freesound")
        self.assertEqual(asset["licence"], "cc-by")
        self.assertEqual(asset["source_url"], PAGE)
        self.assertEqual(len(asset["prompt_sha256"]), 64)
        self.assertEqual(asset["prompt"], "Rain, Moderate")

        self.assertEqual(len(self.fake.usage), 1)
        usage = next(iter(self.fake.usage.values()))
        self.assertEqual(usage["quantity"], 10)  # 10004 ms -> 10 s
        self.assertEqual(usage["provider"], "openverse")
        self.assertEqual(usage["model"], "openverse-freesound")
        self.assertEqual(self.fake.commits, 1)
        self.assertEqual(self.fake.rollbacks, 0)

    def test_rights_metadata_comes_from_the_api_not_the_body(self):
        """A hand-built POST cannot claim a licence, provider or URL the item does not have."""
        spoofed = {
            "id": UID,
            "licence": "cc0",
            "provider": "x/../../owned",
            "url": "https://cdn.freesound.org/previews/other/nope.mp3",
            "filetype": "rar",
            "title": "Totally CC0",
        }
        imported = sfx.import_asset(self.prepare_import(result=spoofed))

        self.assertEqual(imported["licence"], "cc-by")  # the API says by
        self.assertEqual(self.media_files(), [f"sfx_freesound_{UID}.mp3"])  # inside MEDIA
        asset = self.fake.assets[imported["asset_id"]]
        self.assertEqual(asset["model"], "openverse-freesound")
        self.assertEqual(asset["licence"], "cc-by")
        self.assertEqual(asset["prompt"], "Rain, Moderate")
        download = self.urlopen.calls[-1]["url"]
        self.assertEqual(download, AUDIO)  # the API's URL, not the body's

    def test_unrecordable_api_licence_is_refused(self):
        with self.assertRaises(sfx.SfxRequestError) as ctx:
            sfx.import_asset(self.prepare_import(audio=None, detail=item(license="by-nc")))
        self.assertIn("cannot be recorded", str(ctx.exception))
        self.assertEqual(self.fake.assets, {})
        self.assertEqual(self.media_files(), [])

    def test_unknown_duration_records_zero_not_null(self):
        # usage_entry.quantity is NOT NULL DEFAULT 0; an unknown duration must not break the insert.
        imported = sfx.import_asset(self.prepare_import(detail=item(duration=None)))
        self.assertEqual(next(iter(self.fake.usage.values()))["quantity"], 0)
        self.assertEqual(self.fake.assets[imported["asset_id"]]["licence"], "cc-by")

    def test_no_part_file_survives_a_successful_import(self):
        sfx.import_asset(self.prepare_import())
        self.assertFalse([name for name in self.media_files() if name.endswith(".part")])

    def test_existing_file_and_row_are_reused_without_a_download(self):
        first = sfx.import_asset(self.prepare_import())
        calls_after_first = len(self.urlopen.calls)

        second = sfx.import_asset(self.prepare_import(audio=None))
        self.assertTrue(second["reused"])
        self.assertEqual(second["asset_id"], first["asset_id"])
        self.assertEqual(second["licence"], "cc-by")  # the stored row's licence
        self.assertEqual(len(self.urlopen.calls), calls_after_first + 1)  # detail only, no download
        self.assertNotIn("cdn.", str(self.urlopen.calls[-1]["url"]))
        self.assertEqual(len(self.fake.assets), 1)

    def test_reuse_reports_the_stored_licence_even_if_the_api_moved_on(self):
        first = sfx.import_asset(self.prepare_import())
        second = sfx.import_asset(self.prepare_import(audio=None, detail=item(license="cc0")))
        self.assertEqual(second["asset_id"], first["asset_id"])
        self.assertEqual(second["licence"], "cc-by")  # what the ledger/disk actually holds

    def test_off_cdn_download_url_in_the_detail_is_refused(self):
        with self.assertRaises(sfx.SfxRequestError) as ctx:
            sfx.import_asset(
                self.prepare_import(audio=None, detail=item(url="https://evil.example/x.mp3"))
            )
        self.assertIn("cannot be recorded", str(ctx.exception))
        self.assertEqual(len(self.urlopen.calls), 1)  # only the detail fetch
        self.assertEqual(self.media_files(), [])

    def test_non_audio_content_type_is_refused_and_leaves_nothing(self):
        with self.assertRaises(sfx.SfxRequestError) as ctx:
            sfx.import_asset(self.prepare_import(content_type="text/html"))
        self.assertIn("content-type", str(ctx.exception))
        self.assertEqual(self.media_files(), [])
        self.assertEqual(self.fake.assets, {})
        self.assertEqual(self.fake.commits, 0)  # refused before the transaction opened

    def test_octet_stream_is_accepted(self):
        sfx.import_asset(self.prepare_import(content_type="application/octet-stream"))
        self.assertEqual(self.media_files(), [f"sfx_freesound_{UID}.mp3"])

    def test_declared_oversize_is_refused_before_reading(self):
        self.prepare_import(audio=None)
        self.urlopen.responses.append(
            FakeResponse(b"x", content_type="audio/mpeg",
                         headers={"Content-Length": str(sfx.MAX_DOWNLOAD_BYTES + 1)})
        )
        with self.assertRaises(sfx.SfxRequestError):
            sfx.import_asset({"id": UID})
        self.assertEqual(self.media_files(), [])

    def test_streamed_oversize_is_refused_and_cleaned_up(self):
        oversized = b"x" * (sfx.MAX_DOWNLOAD_BYTES + 1)
        with self.assertRaises(sfx.SfxRequestError):
            sfx.import_asset(self.prepare_import(audio=oversized))
        self.assertEqual(self.media_files(), [])

    def test_empty_body_is_refused(self):
        with self.assertRaises(sfx.SfxRequestError):
            sfx.import_asset(self.prepare_import(audio=b""))
        self.assertEqual(self.media_files(), [])

    def test_failed_download_does_not_delete_a_preexisting_file(self):
        name = f"sfx_freesound_{UID}.mp3"
        original = pathlib.Path(self.media) / name
        original.write_bytes(b"operator-owned")
        self.prepare_import(audio=None)
        self.urlopen.responses.append(FakeResponse(b"", status=503, content_type="audio/mpeg"))
        with self.assertRaises(sfx.SfxRequestError):
            sfx.import_asset({"id": UID})
        self.assertEqual(original.read_bytes(), b"operator-owned")

    def test_failed_transaction_does_not_clobber_a_preexisting_file(self):
        """The download must not land on the final name before the transaction commits."""
        name = f"sfx_freesound_{UID}.mp3"
        original = pathlib.Path(self.media) / name
        original.write_bytes(b"operator-owned")
        self.fake.fail_execute = True
        with self.assertRaises(RuntimeError):
            sfx.import_asset(self.prepare_import(audio=b"zzzz-new-download"))
        self.assertEqual(original.read_bytes(), b"operator-owned")
        self.assertEqual(self.media_files(), [name])  # no .part left behind

    def test_failed_publish_undoes_the_committed_rows(self):
        """If the rename fails, the asset/usage rows must not survive pointing at no file."""
        patcher = mock.patch.object(sfx.os, "replace", side_effect=OSError("disk full"))
        patcher.start()
        self.addCleanup(patcher.stop)

        with self.assertRaises(sfx.SfxRequestError) as ctx:
            sfx.import_asset(self.prepare_import())
        self.assertIn("could not publish", str(ctx.exception))
        self.assertEqual(self.fake.assets, {})
        self.assertEqual(self.fake.usage, {})
        self.assertEqual(self.media_files(), [])
        self.assertEqual(self.fake.commits, 2)  # the insert, then the compensating delete
        # the compensation ran in its own transaction
        self.assertTrue(any(call["sql"].startswith("delete from asset")
                            for call in self.fake.statements()))

    def test_invalid_results_are_rejected_before_network(self):
        for bad in ({"id": "not-a-uuid"}, {"id": ""}, {}, "not-an-object", None):
            with self.subTest(result=bad):
                with self.assertRaises(ValueError):
                    sfx.import_asset(bad)
        self.assertEqual(self.urlopen.calls, [])

    def test_detail_failures_are_typed(self):
        for kwargs, expected in (
            ({"detail_status": 404}, "HTTP 404"),
            ({"detail_status": 500}, "HTTP 500"),
            ({"detail": item(filetype="rar")}, "cannot be recorded"),
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(sfx.SfxRequestError) as ctx:
                    sfx.import_asset(self.prepare_import(audio=None, **kwargs))
                self.assertIn(expected, str(ctx.exception))
        self.assertEqual(self.media_files(), [])

    def test_sql_is_parameterized(self):
        sfx.import_asset(self.prepare_import())
        for call in self.fake.statements():
            self.assertNotIn("Rain", call["raw_sql"])
            self.assertNotIn(UID, call["raw_sql"])
            self.assertEqual(call["sql"].count("%s"), len(call["params"]))

    def test_messages_and_log_records_carry_no_credentials(self):
        self.configure()
        # configured credentials mean the detail fetch asks for a token first
        self.urlopen.responses.append(
            FakeResponse(json.dumps({"access_token": TOKEN}).encode("utf-8"),
                         content_type="application/json")
        )
        stream = io.StringIO()
        handler = __import__("logging").StreamHandler(stream)
        sfx.log.addHandler(handler)
        self.addCleanup(sfx.log.removeHandler, handler)

        imported = sfx.import_asset(self.prepare_import())
        logs = stream.getvalue() + json.dumps(imported)
        for secret in (CLIENT_SECRET, TOKEN):
            self.assertNotIn(secret, logs)
        self.assertIn(imported["file"], logs)

    def test_control_characters_are_stripped_before_log_and_db(self):
        noisy = item(title="rain\x1b[31mEVIL\x00", provider="free\x1bsound")
        imported = sfx.import_asset(self.prepare_import(detail=noisy))
        asset = self.fake.assets[imported["asset_id"]]
        for value in (asset["prompt"], asset["model"]):
            self.assertNotIn("\x1b", value)
            self.assertNotIn("\x00", value)
        self.assertNotIn("\x1b", imported["file"])


class StatusTests(_Base):
    def test_describe_reports_anonymous_and_no_secrets(self):
        snapshot = sfx.describe()
        self.assertTrue(snapshot["configured"])
        self.assertEqual(snapshot["auth"], "anonymous")
        self.assertEqual(snapshot["endpoint"], sfx.SEARCH_ENDPOINT)
        text = json.dumps(snapshot)
        self.assertNotIn(CLIENT_SECRET, text)
        self.assertNotIn(TOKEN, text)

    def test_describe_reports_client_credentials_when_configured(self):
        self.configure()
        self.assertEqual(sfx.describe()["auth"], "client_credentials")

    def test_describe_never_contains_the_secret_value(self):
        self.configure()
        text = json.dumps(sfx.describe())
        self.assertNotIn(CLIENT_SECRET, text)
        self.assertNotIn(CLIENT_ID, text)  # env NAMES only


if __name__ == "__main__":
    unittest.main()
