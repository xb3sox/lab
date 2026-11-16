"""Unit tests for lipsync.py -- stdlib ``unittest`` only, fully hermetic.

Run from the app directory with::

    python -m unittest test_lipsync -v

What is faked
-------------
* **psycopg** -- a stub module is registered before ``db`` is imported when the real driver is
  not installed (the host Python has none). ``lipsync.query`` / ``lipsync.tx`` are monkeypatched
  to an in-memory ``FakeDB``; no connection is opened. The real ``provenance.record_asset`` runs
  against the fake cursor, so the provenance columns are exercised for real.
* **HTTP** -- ``urllib.request.urlopen`` is replaced by ``FakeUrlopen``: every request's URL,
  method, headers, body and timeout are inspected; responses are in-memory JSON, raw video bytes,
  programmed HTTP errors, foreign redirects or unreadable bodies. No network, no Hedra account,
  no key.
* **MEDIA** -- every test gets a fresh temporary directory through ``MEDIA_DIR``; the fixtures are
  a real PNG (``zlib`` + ``struct``), a real PCM WAV (``wave``) and a synthetic FLAC with a valid
  ``STREAMINFO`` block, so magic-byte sniffing and duration reads are exercised for real.
* **clock/sleep** -- ``lipsync._sleep`` records instead of sleeping; the deadline test injects a
  fake ``_clock``.

Covers: fail-closed ``HEDRA_API_KEY`` handling before any DB/network work, env/URL validation,
``describe()`` shape and secret hygiene (host-only endpoint, provisional marker), source-asset
resolution (missing row/file, traversal, image-vs-audio magic bytes, caps, empty files), WAV/FLAC
duration parsing plus the honest MP3 ``None``, the two multipart uploads, the documented
generation body, the poll loop (processing -> complete, error mapping, unknown status, 900 s
deadline), download URL extraction/extension choice/bounded read, same-host redirect refusal on
API and download requests, the API key never reaching the download host, the asset + provenance +
``usage_entry`` transaction, idempotent reuse and ``force``, cleanup on DB failure, parameterized
workspace-scoped SQL, no DDL, and URL/key-scrubbed error text.
"""

from __future__ import annotations

import ast
import contextlib
import json
import os
import pathlib
import shutil
import struct
import sys
import tempfile
import types
import unittest
import urllib.error
import wave
import zlib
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
            RuntimeError("test_lipsync: a real connection must never be opened")
        )
        sys.modules.setdefault("psycopg", psycopg_stub)
        sys.modules.setdefault("psycopg.rows", rows_stub)


_stub_psycopg_if_missing()

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import lipsync  # noqa: E402  (after the psycopg stub)
import provenance  # noqa: E402
from db import WS as WORKSPACE  # noqa: E402

API_BASE = "https://api.hedra.com/web-app/public"
API_KEY = "HEDRA-SENTINEL-KEY-42a7-must-never-appear"
IMAGE_ID = 6
AUDIO_ID = 11
IMAGE_NAME = "cf_1_18322820.png"
AUDIO_NAME = "voice.wav"
PROMPT = f"lipsync of asset {IMAGE_ID} with audio {AUDIO_ID}"
MODEL = "character-3"
OUTPUT_NAME = f"lipsync_{IMAGE_ID}_{AUDIO_ID}.mp4"
IMAGE_UPLOAD_ID = "img_7f3a"
AUDIO_UPLOAD_ID = "aud_9c21"
GENERATION_ID = "gen_5b8d"
VIDEO_URL = "https://cdn.hedra.com/videos/5b8d.mp4"
VIDEO = b"\x00\x00\x00\x18ftypmp42" + b"video-payload" * 64
WAV_SECONDS = 3.0
RETURN_KEYS = {
    "asset_id",
    "file",
    "seconds",
    "model",
    "reused",
    "url",
    "licence",
    "source_asset_id",
    "audio_asset_id",
    "elapsed_seconds",
    "provisional",
}


# --------------------------------------------------------------------------- fixtures
def make_png(width: int = 64, height: int = 48,
             rgb: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    """A genuinely valid RGB PNG (correct CRCs), so the sniffer/IHDR read are real."""
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def make_wav(seconds: float = WAV_SECONDS, rate: int = 8000) -> bytes:
    """A real mono/16-bit PCM WAV, so RIFF/WAVE detection and duration reads are real."""
    import io

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x01\x00" * int(rate * seconds))
    return buffer.getvalue()


def make_flac(seconds: float = 3.0, rate: int = 44100) -> bytes:
    """A FLAC header with one last STREAMINFO block: sample rate + total samples only."""
    packed = (rate << 44) | (15 << 36) | int(rate * seconds)
    body = b"\x00" * 10 + packed.to_bytes(8, "big") + b"\x00" * 16
    return b"fLaC" + bytes([0x80, 0x00, 0x00, 34]) + body


SOURCE_PNG = make_png()
SOURCE_WAV = make_wav()
SOURCE_FLAC = make_flac()
MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 32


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


# --------------------------------------------------------------------------- fake HTTP
class FakeResponse:
    """Stand-in for ``http.client.HTTPResponse`` (the fields lipsync.py reads)."""

    def __init__(self, body: bytes = b"", *, status: int = 200,
                 content_type: str | None = "application/json",
                 url: str | None = None, final_url: str | None = None,
                 chunk_size: int | None = None,
                 read_error: BaseException | None = None):
        self.body = bytes(body)
        self.status = status
        self.headers: dict[str, str] = {}
        if content_type is not None:
            self.headers["Content-Type"] = content_type
        self._url = url
        self._final_url = final_url
        self._offset = 0
        self._chunk_size = chunk_size
        self._read_error = read_error
        self.reads = 0

    def read(self, size: int = -1) -> bytes:
        self.reads += 1
        if self._read_error is not None:
            raise self._read_error
        limit = len(self.body) if size is None or size < 0 else size
        if self._chunk_size is not None:
            limit = min(limit, self._chunk_size)
        chunk = self.body[self._offset:self._offset + limit]
        self._offset += len(chunk)
        return chunk

    def geturl(self) -> str | None:
        return self._final_url or self._url

    def getcode(self) -> int:
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class FakeUrlopen:
    """Records every request and replays the queued responses (or one programmed error)."""

    def __init__(self):
        self.calls: list[dict] = []
        self.responses: list[FakeResponse] = []
        self.error: BaseException | None = None
        #: Raise ``error`` only at this zero-based call index (None = every call).
        self.error_call: int | None = None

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
        index = len(self.calls) - 1
        if self.error is not None and (self.error_call is None or index == self.error_call):
            raise self.error
        if not self.responses:
            raise AssertionError("unexpected network call")
        return self.responses.pop(0)

    def paths(self) -> list[str]:
        return [call["url"] for call in self.calls]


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
        if self._fake.pre_execute is not None:
            self._fake.pre_execute(sql, params)
        if self._fake.fail_execute:
            raise RuntimeError("fake database unavailable")
        self._rows, self.rowcount = self._fake.dispatch(sql, params)
        return self

    def fetchone(self):
        return dict(self._rows[0]) if self._rows else None

    def fetchall(self):
        return [dict(row) for row in self._rows]


class FakeDB:
    """In-memory database covering exactly lipsync.py's statements + provenance's UPDATE."""

    def __init__(self):
        self.workspace_id = WORKSPACE
        self.assets: dict[int, dict] = {}
        self.inserted: list[dict] = []
        self.usage: list[dict] = []
        self.calls: list[dict] = []
        self._next_id = 100
        self.fail_query = False
        self.fail_execute = False
        self.pre_execute = None

    # -- fixtures ----------------------------------------------------------
    def add_asset(self, *, asset_id: int, filename: str, kind: str = "image",
                  brand_id: int | None = 1, prompt: str = "a scandinavian living room",
                  width: int | None = None, height: int | None = None) -> dict:
        row = {
            "id": asset_id,
            "file": filename,
            "brand_id": brand_id,
            "prompt": prompt,
            "width": width,
            "height": height,
            "model": None,
            "licence": None,
            "status": "approved",
            "kind": kind,
        }
        self.assets[asset_id] = row
        self._next_id = max(self._next_id, asset_id + 100)
        return row

    def add_lipsync_row(self, *, asset_id: int = 200, filename: str = OUTPUT_NAME,
                        prompt: str = PROMPT, model: str = MODEL) -> dict:
        row = {
            "id": asset_id,
            "file": filename,
            "brand_id": 1,
            "prompt": prompt,
            "width": None,
            "height": None,
            "model": model,
            "licence": "lab-owned",
            "source_url": None,
            "prompt_sha256": provenance.prompt_sha256(prompt),
        }
        self.assets[asset_id] = row
        self._next_id = max(self._next_id, asset_id + 100)
        return row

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

    def sql_for(self, fragment: str) -> str:
        for call in self.statements():
            if fragment in call["sql"]:
                return call["sql"]
        raise AssertionError(f"no statement containing {fragment!r}")

    def params_for(self, fragment: str) -> tuple:
        for call in self.statements():
            if fragment in call["sql"]:
                return call["params"]
        raise AssertionError(f"no statement containing {fragment!r}")

    # -- SQL dispatch ------------------------------------------------------
    def dispatch(self, sql, params):
        query = normalise(sql)
        if query.startswith("select id, file, brand_id, prompt, width, height from asset"):
            asset_id = int(params[0])
            row = self.assets.get(asset_id)
            return ([dict(row)] if row else []), (1 if row else 0)
        if query.startswith("select id, file from asset"):
            prompt, model = params
            rows = [
                dict(row)
                for row in sorted(self.assets.values(), key=lambda item: item["id"], reverse=True)
                if row.get("prompt") == prompt and row.get("model") == model
            ]
            return rows, len(rows)
        if query.startswith("insert into asset("):
            return self._insert_asset(params)
        if query.startswith("update asset") and "returning" in query:
            return self._record_provenance(params)
        if query.startswith("insert into usage_entry"):
            return self._insert_usage(params)
        raise AssertionError(f"FakeDB: unexpected SQL: {query[:160]}")

    def _insert_asset(self, params):
        brand_id, prompt, filename = params
        asset_id = self._next_id
        self._next_id += 1
        row = {
            "id": asset_id,
            "brand_id": brand_id,
            "prompt": prompt,
            "file": filename,
            "width": None,
            "height": None,
            "steps": None,
            "model": None,
            "licence": None,
            "source_url": None,
            "prompt_sha256": None,
        }
        self.assets[asset_id] = row
        self.inserted.append(dict(row))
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

    def _insert_usage(self, params):
        workspace_id, kind, unit, quantity, provider, model = params
        entry = {
            "workspace_id": workspace_id,
            "kind": kind,
            "unit": unit,
            "quantity": quantity,
            "provider": provider,
            "model": model,
        }
        self.usage.append(entry)
        return [], 1


# --------------------------------------------------------------------------- base case
class _Base(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDB()
        self.fake.add_asset(asset_id=IMAGE_ID, filename=IMAGE_NAME, kind="image")
        self.fake.add_asset(asset_id=AUDIO_ID, filename=AUDIO_NAME, kind="audio")
        self.urlopen = FakeUrlopen()
        self.sleeps: list[float] = []
        self.media = tempfile.mkdtemp(prefix="lipsync-test-")
        self.addCleanup(shutil.rmtree, self.media, True)
        (pathlib.Path(self.media) / IMAGE_NAME).write_bytes(SOURCE_PNG)
        (pathlib.Path(self.media) / AUDIO_NAME).write_bytes(SOURCE_WAV)

        self.patchers = [
            mock.patch.dict(
                os.environ,
                {
                    "MEDIA_DIR": self.media,
                    "MEDIA": "",
                    "HEDRA_API_KEY": API_KEY,
                    "HEDRA_API_URL": API_BASE,
                    "WORKSPACE_ID": WORKSPACE,
                },
                clear=True,
            ),
            mock.patch.object(lipsync, "query", self.fake.query),
            mock.patch.object(lipsync, "tx", self.fake.tx),
            mock.patch.object(lipsync.urllib.request, "urlopen", self.urlopen),
            mock.patch.object(lipsync, "_sleep", self.sleeps.append),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    # -- helpers -----------------------------------------------------------
    def media_files(self) -> list[str]:
        return sorted(path.name for path in pathlib.Path(self.media).iterdir())

    def media_path(self, name: str = IMAGE_NAME) -> pathlib.Path:
        return pathlib.Path(self.media) / name

    def json_body(self, call: dict) -> dict:
        return json.loads((call["data"] or b"{}").decode("utf-8"))

    def call_for(self, fragment: str) -> dict:
        for call in self.urlopen.calls:
            if fragment in call["url"]:
                return call
        raise AssertionError(f"no request to {fragment}; calls: {self.urlopen.paths()}")

    def calls_for(self, fragment: str) -> list[dict]:
        return [call for call in self.urlopen.calls if fragment in call["url"]]

    # -- queued responses --------------------------------------------------
    def queue_json(self, payload, *, status: int = 200,
                   content_type: str | None = "application/json") -> FakeResponse:
        response = FakeResponse(
            json.dumps(payload).encode("utf-8"), status=status, content_type=content_type
        )
        self.urlopen.responses.append(response)
        return response

    def queue_upload(self, payload) -> FakeResponse:
        return self.queue_json(payload)

    def queue_upload_image(self, asset_id: str = IMAGE_UPLOAD_ID) -> FakeResponse:
        return self.queue_upload({"id": asset_id})

    def queue_upload_audio(self, asset_id: str = AUDIO_UPLOAD_ID) -> FakeResponse:
        return self.queue_upload({"id": asset_id})

    def queue_generation_create(self, generation_id: str = GENERATION_ID) -> FakeResponse:
        return self.queue_json({"id": generation_id, "status": "queued"})

    def queue_poll(self, status: str, *, url: str | None = None,
                   extra: dict | None = None) -> FakeResponse:
        payload = {"id": GENERATION_ID, "status": status}
        if url is not None:
            payload["url"] = url
        if extra:
            payload.update(extra)
        return self.queue_json(payload)

    def queue_download(self, data: bytes = VIDEO, *, content_type: str | None = "video/mp4",
                       url: str = VIDEO_URL) -> FakeResponse:
        response = FakeResponse(
            data, status=200, content_type=content_type, url=url
        )
        self.urlopen.responses.append(response)
        return response

    def arrange_uploads_and_generation(self) -> None:
        self.queue_upload_image()
        self.queue_upload_audio()
        self.queue_generation_create()

    def arrange_success(self, *, video: bytes = VIDEO, content_type: str | None = "video/mp4",
                        url: str = VIDEO_URL) -> None:
        """Queue the six responses of one full run (2 uploads, create, 2 polls, download)."""
        self.arrange_uploads_and_generation()
        self.queue_poll("processing")
        self.queue_poll("complete", url=url)
        self.queue_download(video, content_type=content_type, url=url)


# =========================================================================== availability
class AvailabilityTests(unittest.TestCase):
    def test_available_requires_a_non_blank_key(self):
        for value in ("", "   "):
            with mock.patch.dict(os.environ, {"HEDRA_API_KEY": value}, clear=True):
                self.assertFalse(lipsync.available(), msg=repr(value))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(lipsync.available())
        with mock.patch.dict(os.environ, {"HEDRA_API_KEY": API_KEY}, clear=True):
            self.assertTrue(lipsync.available())

    def test_api_key_strips_and_fails_closed_naming_the_env_var(self):
        with mock.patch.dict(os.environ, {"HEDRA_API_KEY": "  "}, clear=True):
            with self.assertRaises(lipsync.LipsyncUnavailable) as ctx:
                lipsync.api_key()
        self.assertEqual(ctx.exception.env_names, ("HEDRA_API_KEY",))
        self.assertIn("HEDRA_API_KEY", str(ctx.exception))
        with mock.patch.dict(os.environ, {"HEDRA_API_KEY": f"  {API_KEY}  "}, clear=True):
            self.assertEqual(lipsync.api_key(), API_KEY)

    def test_api_url_defaults_and_strips_trailing_slashes(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(lipsync.api_url(), lipsync.DEFAULT_API_URL)
        with mock.patch.dict(os.environ, {"HEDRA_API_URL": "   "}, clear=True):
            self.assertEqual(lipsync.api_url(), lipsync.DEFAULT_API_URL)
        with mock.patch.dict(
            os.environ, {"HEDRA_API_URL": "  https://proxy.local/hedra//  "}, clear=True
        ):
            self.assertEqual(lipsync.api_url(), "https://proxy.local/hedra")

    def test_malformed_api_url_is_a_request_error_naming_the_env_var(self):
        for bad in ("hedra.local", "http://", "ftp://api.hedra.com",
                    "https://user:pass@api.hedra.com"):
            with mock.patch.dict(os.environ, {"HEDRA_API_URL": bad}, clear=True):
                with self.assertRaises(lipsync.LipsyncRequestError, msg=bad) as ctx:
                    lipsync.api_url()
            self.assertIn("HEDRA_API_URL", str(ctx.exception))
            self.assertNotIn("pass", str(ctx.exception))

    def test_generate_fails_closed_before_any_db_or_network_call(self):
        with mock.patch.dict(os.environ, {"HEDRA_API_KEY": ""}, clear=True):
            with mock.patch.object(lipsync, "query",
                                   side_effect=AssertionError("db must not be touched")):
                with mock.patch.object(
                    lipsync.urllib.request, "urlopen",
                    side_effect=AssertionError("network must not be touched"),
                ):
                    with self.assertRaises(lipsync.LipsyncUnavailable):
                        lipsync.generate(IMAGE_ID, AUDIO_ID)

    def test_invalid_model_is_rejected_before_network(self):
        with mock.patch.dict(os.environ, {"HEDRA_API_KEY": API_KEY}, clear=True):
            with mock.patch.object(
                lipsync.urllib.request, "urlopen",
                side_effect=AssertionError("network must not be touched"),
            ):
                for bad in ("", "   ", None, 7, "a b", "sub/model", "..", "x" * 200):
                    with self.subTest(model=bad):
                        with self.assertRaises(ValueError):
                            lipsync.generate(IMAGE_ID, AUDIO_ID, model=bad)


# =========================================================================== describe
class DescribeTests(unittest.TestCase):
    def test_describe_reports_the_lane_without_values(self):
        with mock.patch.dict(
            os.environ,
            {"HEDRA_API_KEY": API_KEY, "HEDRA_API_URL": API_BASE},
            clear=True,
        ):
            info = lipsync.describe()
        self.assertTrue(info["configured"])
        self.assertEqual(info["provider"], "hedra")
        self.assertEqual(info["job"], "lipsync")
        self.assertEqual(info["env_required"], ["HEDRA_API_KEY"])
        self.assertEqual(info["api_url_env"], "HEDRA_API_URL")
        self.assertEqual(info["endpoint"], "https://api.hedra.com")
        self.assertEqual(info["default_api_url"], lipsync.DEFAULT_API_URL)
        self.assertEqual(info["default_model"], "character-3")
        self.assertEqual(info["licence"], "lab-owned")
        self.assertIs(info["provisional"], True)
        self.assertEqual(info["poll_deadline"], 900.0)
        self.assertEqual(info["poll_interval"], 5.0)
        self.assertNotIn(API_KEY, json.dumps(info))

    def test_describe_endpoint_is_host_only(self):
        with mock.patch.dict(
            os.environ,
            {"HEDRA_API_KEY": API_KEY,
             "HEDRA_API_URL": "https://api.hedra.com/web-app/public?token=sekrit"},
            clear=True,
        ):
            info = lipsync.describe()
        self.assertEqual(info["endpoint"], "https://api.hedra.com")
        blob = json.dumps(info)
        self.assertNotIn("web-app", info["endpoint"])
        self.assertNotIn("sekrit", blob)
        self.assertNotIn(API_KEY, blob)

    def test_describe_is_unconfigured_without_a_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            info = lipsync.describe()
        self.assertFalse(info["configured"])
        self.assertIsNone(info["endpoint"])
        self.assertIs(info["provisional"], True)
        self.assertEqual(
            info["notes"],
            "Hedra API shape documented from public docs; first live call must be "
            "verified before trusting",
        )


# =========================================================================== validation
class ValidationTests(unittest.TestCase):
    def test_asset_id_accepts_positive_ints_and_digits_only(self):
        self.assertEqual(lipsync._asset_id_value(6), 6)
        self.assertEqual(lipsync._asset_id_value(" 42 "), 42)

    def test_asset_id_rejects_everything_else(self):
        for bad in (0, -1, True, False, 1.5, None, "abc", "", "0", "-3"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                lipsync._asset_id_value(bad)

    def test_model_accepts_documented_slugs(self):
        for name in (MODEL, "omnia-1", "character-3.hd", "v2_test"):
            self.assertEqual(lipsync._model_value(name), name)
        self.assertEqual(lipsync._model_value(f"  {MODEL}  "), MODEL)

    def test_model_rejects_separators_and_junk(self):
        for bad in ("", "   ", None, 7, "sub/model", "..\\escape", "a b", "x" * 200):
            with self.assertRaises(ValueError, msg=repr(bad)):
                lipsync._model_value(bad)

    def test_asset_error_is_a_value_error_for_route_mapping(self):
        self.assertTrue(issubclass(lipsync.LipsyncAssetError, ValueError))
        self.assertTrue(issubclass(lipsync.LipsyncAssetError, lipsync.LipsyncError))
        self.assertFalse(issubclass(lipsync.LipsyncRequestError, ValueError))
        self.assertTrue(issubclass(lipsync.LipsyncUnavailable, lipsync.LipsyncError))

    def test_resolve_media_refuses_traversal_and_missing_files(self):
        with tempfile.TemporaryDirectory() as root:
            (pathlib.Path(root) / "ok.png").write_bytes(SOURCE_PNG)
            with mock.patch.dict(os.environ, {"MEDIA_DIR": root}, clear=True):
                self.assertEqual(lipsync._resolve_media("ok.png"),
                                 (pathlib.Path(root) / "ok.png").resolve())
                self.assertIsNone(lipsync._resolve_media("../ok.png"))
                self.assertIsNone(lipsync._resolve_media("/etc/passwd"))
                self.assertIsNone(lipsync._resolve_media("missing.png"))
                self.assertIsNone(lipsync._resolve_media(""))


# =========================================================================== sniffing
class SniffingTests(unittest.TestCase):
    def test_image_magic_bytes(self):
        self.assertEqual(lipsync._image_type(SOURCE_PNG), (".png", "image/png"))
        self.assertEqual(lipsync._image_type(b"\xff\xd8\xff\xe0" + b"\x00" * 12),
                         (".jpg", "image/jpeg"))
        self.assertEqual(
            lipsync._image_type(b"RIFF\x00\x00\x00\x00WEBPVP8X"), (".webp", "image/webp")
        )
        self.assertIsNone(lipsync._image_type(SOURCE_WAV))
        self.assertIsNone(lipsync._image_type(b""))

    def test_audio_magic_bytes(self):
        self.assertEqual(lipsync._audio_type(SOURCE_WAV), (".wav", "audio/wav"))
        self.assertEqual(lipsync._audio_type(SOURCE_FLAC), (".flac", "audio/flac"))
        self.assertEqual(lipsync._audio_type(MP3), (".mp3", "audio/mpeg"))
        self.assertIsNone(lipsync._audio_type(SOURCE_PNG))
        self.assertIsNone(lipsync._audio_type(b""))

    def test_mp3_frame_sync_rejects_reserved_version_and_layer(self):
        self.assertTrue(lipsync._looks_like_mp3(b"\xff\xfb\x90\x00"))  # MPEG1 layer III
        self.assertFalse(lipsync._looks_like_mp3(b"\xff\xea\x00\x00"))  # reserved version
        self.assertFalse(lipsync._looks_like_mp3(b"\xff\xe0\x00\x00"))  # reserved layer
        self.assertFalse(lipsync._looks_like_mp3(b"\x00\x00\x00\x00"))


# =========================================================================== audio seconds
class AudioSecondsTests(unittest.TestCase):
    def _written(self, name: str, data: bytes) -> pathlib.Path:
        directory = tempfile.mkdtemp(prefix="lipsync-audio-")
        self.addCleanup(shutil.rmtree, directory, True)
        path = pathlib.Path(directory, name)
        path.write_bytes(data)
        return path

    def test_wav_duration_is_exact(self):
        path = self._written("a.wav", make_wav(2.4, 8000))
        self.assertEqual(lipsync._audio_seconds(path), 2.4)

    def test_wav_with_odd_chunk_padding_is_parsed(self):
        raw = make_wav(1.0, 8000)
        # Insert an odd-sized LIST chunk before the data chunk; RIFF pads it to an even size.
        marker = raw.index(b"data")
        odd = b"LIST" + struct.pack("<I", 3) + b"abc" + b"\x00"
        padded = raw[:marker] + odd + raw[marker:]
        path = self._written("padded.wav", padded)
        self.assertEqual(lipsync._audio_seconds(path), 1.0)

    def test_flac_duration_from_streaminfo(self):
        path = self._written("a.flac", make_flac(4.0, 44100))
        self.assertEqual(lipsync._audio_seconds(path), 4.0)

    def test_mp3_duration_is_honestly_none(self):
        path = self._written("a.mp3", MP3)
        self.assertIsNone(lipsync._audio_seconds(path))

    def test_truncated_or_foreign_files_yield_none(self):
        self.assertIsNone(lipsync._audio_seconds(self._written("t.wav", SOURCE_WAV[:20])))
        self.assertIsNone(lipsync._audio_seconds(self._written("x.txt", b"not audio at all")))
        self.assertIsNone(lipsync._audio_seconds(pathlib.Path(tempfile.gettempdir(), "gone.wav")))


# =========================================================================== asset resolution
class AssetResolutionTests(_Base):
    def test_missing_image_row_is_an_asset_error(self):
        del self.fake.assets[IMAGE_ID]
        with self.assertRaises(lipsync.LipsyncAssetError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("not found", str(ctx.exception))
        self.assertEqual(self.urlopen.calls, [])

    def test_missing_audio_row_is_an_asset_error(self):
        del self.fake.assets[AUDIO_ID]
        with self.assertRaises(lipsync.LipsyncAssetError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("not found", str(ctx.exception))

    def test_row_without_a_file_is_an_asset_error(self):
        self.fake.assets[IMAGE_ID]["file"] = ""
        with self.assertRaises(lipsync.LipsyncAssetError):
            lipsync.generate(IMAGE_ID, AUDIO_ID)

    def test_file_missing_from_media_is_an_asset_error(self):
        self.media_path().unlink()
        with self.assertRaises(lipsync.LipsyncAssetError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("missing from the media directory", str(ctx.exception))

    def test_file_with_traversal_is_refused(self):
        self.fake.assets[IMAGE_ID]["file"] = "../escape.png"
        with self.assertRaises(lipsync.LipsyncAssetError):
            lipsync.generate(IMAGE_ID, AUDIO_ID)

    def test_image_that_is_really_audio_is_refused(self):
        self.media_path().write_bytes(SOURCE_WAV)
        with self.assertRaises(lipsync.LipsyncAssetError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("not a supported image (PNG/JPEG/WebP)", str(ctx.exception))
        self.assertEqual(self.urlopen.calls, [])

    def test_audio_that_is_really_an_image_is_refused(self):
        self.media_path(AUDIO_NAME).write_bytes(SOURCE_PNG)
        with self.assertRaises(lipsync.LipsyncAssetError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("not a supported audio (WAV/MP3/FLAC)", str(ctx.exception))
        self.assertEqual(self.urlopen.calls, [])

    def test_empty_source_file_is_refused(self):
        self.media_path().write_bytes(b"")
        with self.assertRaises(lipsync.LipsyncAssetError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("empty", str(ctx.exception))

    def test_oversized_image_is_refused(self):
        with mock.patch.object(lipsync, "MAX_IMAGE_BYTES", 16):
            with self.assertRaises(lipsync.LipsyncAssetError) as ctx:
                lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("cap is 16", str(ctx.exception))

    def test_oversized_audio_is_refused(self):
        with mock.patch.object(lipsync, "MAX_AUDIO_BYTES", 16):
            with self.assertRaises(lipsync.LipsyncAssetError) as ctx:
                lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("cap is 16", str(ctx.exception))

    def test_magic_bytes_decide_not_the_file_name(self):
        disguised = pathlib.Path(self.media, "disguised.dat")
        disguised.write_bytes(SOURCE_PNG)
        self.fake.assets[IMAGE_ID]["file"] = "disguised.dat"
        self.arrange_success()
        lipsync.generate(IMAGE_ID, AUDIO_ID)
        upload = self.calls_for("/assets")[0]
        self.assertIn(b'filename="cf_lipsync_image_6.png"', upload["data"])
        self.assertIn("Content-Type: image/png", upload["data"].decode("latin-1"))

    def test_nested_media_path_is_allowed_but_escape_is_not(self):
        nested = pathlib.Path(self.media, "renders")
        nested.mkdir()
        (nested / "frame.png").write_bytes(SOURCE_PNG)
        self.fake.assets[IMAGE_ID]["file"] = "renders/frame.png"
        self.arrange_success()
        self.assertEqual(lipsync.generate(IMAGE_ID, AUDIO_ID)["file"], OUTPUT_NAME)

    def test_all_sources_are_validated_before_any_upload(self):
        self.media_path(AUDIO_NAME).write_bytes(b"\x00" * 64)
        with self.assertRaises(lipsync.LipsyncAssetError):
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertEqual(self.urlopen.calls, [])


# =========================================================================== upload
class UploadTests(_Base):
    def test_two_uploads_post_one_multipart_file_each(self):
        self.arrange_success()
        lipsync.generate(IMAGE_ID, AUDIO_ID)
        uploads = self.calls_for("/assets")
        self.assertEqual(len(uploads), 2)
        image, audio = uploads
        for upload in uploads:
            self.assertEqual(upload["method"], "POST")
            self.assertEqual(upload["timeout"], lipsync.REQUEST_TIMEOUT)
            self.assertEqual(header(upload, "Accept"), "application/json")
            self.assertEqual(header(upload, "x-api-key"), API_KEY)
            content_type = header(upload, "Content-Type") or ""
            self.assertTrue(content_type.startswith("multipart/form-data; boundary="))
        self.assertIn(b'Content-Disposition: form-data; name="file"; '
                      b'filename="cf_lipsync_image_6.png"', image["data"])
        self.assertIn("Content-Type: image/png", image["data"].decode("latin-1"))
        self.assertIn(SOURCE_PNG, image["data"])
        self.assertIn(b'Content-Disposition: form-data; name="file"; '
                      b'filename="cf_lipsync_audio_11.wav"', audio["data"])
        self.assertIn("Content-Type: audio/wav", audio["data"].decode("latin-1"))
        self.assertIn(SOURCE_WAV, audio["data"])

    def test_upload_accepts_an_asset_id_key_too(self):
        self.queue_upload({"asset_id": "img_alt"})
        self.queue_upload({"asset_id": "aud_alt"})
        self.queue_generation_create()
        self.queue_poll("complete", url=VIDEO_URL)
        self.queue_download()
        lipsync.generate(IMAGE_ID, AUDIO_ID)
        body = self.json_body(self.call_for("/generations"))
        self.assertEqual(body["start_keyframe_id"], "img_alt")
        self.assertEqual(body["audio_id"], "aud_alt")

    def test_upload_without_an_id_is_a_request_error(self):
        self.queue_upload({"type": "image"})
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("no usable id", str(ctx.exception))

    def test_upload_http_error_is_a_typed_failure(self):
        self.urlopen.responses.append(FakeResponse(b"{}", status=500))
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("HTTP 500", str(ctx.exception))
        self.assertNotIn(API_KEY, str(ctx.exception))

    def test_upload_non_json_response_is_a_typed_failure(self):
        self.urlopen.responses.append(FakeResponse(b"<html>oops</html>"))
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("non-JSON", str(ctx.exception))

    def test_foreign_redirect_is_refused_before_the_body_is_read(self):
        redirect = FakeResponse(
            json.dumps({"id": "img_7f3a"}).encode(),
            final_url="https://evil.example/assets",
        )
        self.urlopen.responses.append(redirect)
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("redirected off the provider host", str(ctx.exception))
        self.assertEqual(redirect.reads, 0)

    def test_unreadable_body_is_a_typed_failure(self):
        self.urlopen.responses.append(
            FakeResponse(b"", read_error=OSError("connection reset"))
        )
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("connection reset", str(ctx.exception))


# =========================================================================== generation request
class GenerationRequestTests(_Base):
    def test_generation_body_matches_the_documented_shape(self):
        self.arrange_success()
        lipsync.generate(IMAGE_ID, AUDIO_ID)
        call = self.call_for("/generations")
        self.assertEqual(call["method"], "POST")
        self.assertEqual(self.json_body(call), {
            "type": "video",
            "ai_model": MODEL,
            "start_keyframe_id": IMAGE_UPLOAD_ID,
            "audio_id": AUDIO_UPLOAD_ID,
        })
        self.assertEqual(header(call, "Content-Type"), "application/json")
        self.assertEqual(header(call, "x-api-key"), API_KEY)

    def test_explicit_model_is_used_end_to_end(self):
        self.arrange_success()
        result = lipsync.generate(IMAGE_ID, AUDIO_ID, model="omnia-1")
        self.assertEqual(self.json_body(self.call_for("/generations"))["ai_model"], "omnia-1")
        self.assertEqual(result["model"], "omnia-1")
        self.assertEqual(self.fake.assets[result["asset_id"]]["model"], "omnia-1")

    def test_generation_accepts_a_generation_id_key_too(self):
        self.queue_upload_image()
        self.queue_upload_audio()
        self.queue_json({"generation_id": "gen_alt", "status": "queued"})
        self.queue_json({"generation_id": "gen_alt", "status": "complete", "url": VIDEO_URL})
        self.queue_download()
        lipsync.generate(IMAGE_ID, AUDIO_ID)
        polls = [call for call in self.urlopen.calls
                 if "/generations/gen_alt" in call["url"]]
        self.assertEqual(len(polls), 1)

    def test_generation_without_an_id_is_a_request_error(self):
        self.queue_upload_image()
        self.queue_upload_audio()
        self.queue_json({"status": "queued"})
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("generations", str(ctx.exception))
        self.assertIn("no usable id", str(ctx.exception))

    def test_generation_http_error_is_a_typed_failure(self):
        self.queue_upload_image()
        self.queue_upload_audio()
        self.urlopen.responses.append(FakeResponse(b"{}", status=422))
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("HTTP 422", str(ctx.exception))


# =========================================================================== polling
class PollTests(_Base):
    def test_polls_until_complete_and_sleeps_between_reads(self):
        self.arrange_uploads_and_generation()
        self.queue_poll("queued")
        self.queue_poll("processing")
        self.queue_poll("complete", url=VIDEO_URL)
        self.queue_download()
        result = lipsync.generate(IMAGE_ID, AUDIO_ID)
        polls = self.calls_for(f"/generations/{GENERATION_ID}")
        self.assertEqual(len(polls), 3)
        self.assertEqual(self.sleeps, [lipsync.POLL_INTERVAL, lipsync.POLL_INTERVAL])
        self.assertEqual(result["file"], OUTPUT_NAME)

    def test_completed_status_spellings_are_accepted(self):
        for status in ("completed", "success", "succeeded", "ready", "COMPLETE"):
            with self.subTest(status=status):
                self.setUp()
                self.arrange_uploads_and_generation()
                self.queue_poll(status, url=VIDEO_URL)
                self.queue_download()
                self.assertEqual(lipsync.generate(IMAGE_ID, AUDIO_ID)["file"], OUTPUT_NAME)

    def test_error_status_maps_to_a_typed_failure_with_the_reason(self):
        for status in ("error", "failed", "cancelled"):
            with self.subTest(status=status):
                self.setUp()
                self.arrange_uploads_and_generation()
                self.queue_poll(status, extra={
                    "error": {"message": "audio too short\nplease retry"}})
                with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
                    lipsync.generate(IMAGE_ID, AUDIO_ID)
                message = str(ctx.exception)
                self.assertIn("generation failed", message)
                self.assertIn("audio too short", message)
                self.assertNotIn("\n", message)

    def test_error_status_without_a_reason_still_fails_typed(self):
        self.arrange_uploads_and_generation()
        self.queue_poll("error")
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("Hedra dashboard", str(ctx.exception))

    def test_unknown_status_fails_fast_instead_of_polling_forever(self):
        self.arrange_uploads_and_generation()
        self.queue_poll("weird_state")
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("unexpected status", str(ctx.exception))
        self.assertEqual(self.sleeps, [])

    def test_missing_status_is_a_shape_error(self):
        for payload in ({"id": GENERATION_ID}, {"id": GENERATION_ID, "status": 200},
                        {"id": GENERATION_ID, "status": "  "}):
            with self.subTest(payload=payload):
                self.setUp()
                self.arrange_uploads_and_generation()
                self.queue_json(payload)
                with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
                    lipsync.generate(IMAGE_ID, AUDIO_ID)
                self.assertIn("no usable status", str(ctx.exception))

    def test_poll_deadline_is_900_seconds(self):
        self.assertEqual(lipsync.POLL_DEADLINE, 900.0)
        self.arrange_uploads_and_generation()
        self.queue_poll("queued")
        # generate() reads the clock once for elapsed time, _wait() once for its start, then
        # one check per loop; the fourth read jumps past the deadline.
        clock = iter([0.0, 0.0, 0.0, 901.0])
        with mock.patch.object(lipsync, "_clock", lambda: next(clock, 901.0)):
            with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
                lipsync.generate(IMAGE_ID, AUDIO_ID)
        message = str(ctx.exception)
        self.assertIn("900 s", message)
        self.assertIn("not resubmitted", message)

    def test_poll_http_error_is_a_typed_failure(self):
        self.arrange_uploads_and_generation()
        self.urlopen.responses.append(FakeResponse(b"{}", status=503))
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("HTTP 503", str(ctx.exception))
        self.assertIn("generation", str(ctx.exception))

    def test_generation_id_is_url_quoted(self):
        with mock.patch.object(
            lipsync, "_get_json", return_value={"status": "complete"}
        ) as get_json:
            lipsync._generation(API_BASE, "a b/c")
        self.assertEqual(get_json.call_args[0][0], API_BASE)
        self.assertEqual(get_json.call_args[0][1], "/generations/a%20b%2Fc")


# =========================================================================== download
class DownloadTests(_Base):
    def _run_to_complete(self, *, url: str = VIDEO_URL) -> None:
        self.arrange_uploads_and_generation()
        self.queue_poll("complete", url=url)

    def test_download_sends_no_api_key_and_writes_the_video(self):
        self._run_to_complete()
        self.queue_download()
        result = lipsync.generate(IMAGE_ID, AUDIO_ID)
        download = self.calls_for(VIDEO_URL)[0]
        self.assertEqual(download["method"], "GET")
        self.assertIsNone(header(download, "x-api-key"))
        self.assertIn("video/", header(download, "Accept") or "")
        self.assertEqual(download["timeout"], lipsync.DOWNLOAD_TIMEOUT)
        self.assertEqual(result["file"], OUTPUT_NAME)
        self.assertEqual(pathlib.Path(self.media, OUTPUT_NAME).read_bytes(), VIDEO)

    def test_content_type_selects_the_extension(self):
        for content_type, extension in (("video/webm", ".webm"), ("video/quicktime", ".mov"),
                                        ("video/mp4", ".mp4")):
            with self.subTest(content_type=content_type):
                self.setUp()
                self._run_to_complete()
                self.queue_download(content_type=content_type)
                result = lipsync.generate(IMAGE_ID, AUDIO_ID)
                self.assertTrue(result["file"].endswith(extension), result["file"])

    def test_unknown_content_type_falls_back_to_the_url_suffix(self):
        self._run_to_complete(url="https://cdn.hedra.com/v/abc.webm")
        self.queue_download(content_type="application/octet-stream",
                            url="https://cdn.hedra.com/v/abc.webm")
        self.assertTrue(lipsync.generate(IMAGE_ID, AUDIO_ID)["file"].endswith(".webm"))

    def test_unknown_type_and_suffix_default_to_mp4(self):
        self._run_to_complete(url="https://cdn.hedra.com/result")
        self.queue_download(content_type=None, url="https://cdn.hedra.com/result")
        self.assertTrue(lipsync.generate(IMAGE_ID, AUDIO_ID)["file"].endswith(".mp4"))

    def test_download_url_can_be_nested(self):
        for payload, expected in (
            ({"status": "complete", "video_url": VIDEO_URL}, VIDEO_URL),
            ({"status": "complete", "download_url": VIDEO_URL}, VIDEO_URL),
            ({"status": "complete", "output_url": VIDEO_URL}, VIDEO_URL),
            ({"status": "complete", "result": {"url": VIDEO_URL}}, VIDEO_URL),
            ({"status": "complete", "asset": {"download_url": VIDEO_URL}}, VIDEO_URL),
        ):
            with self.subTest(payload=payload):
                self.assertEqual(lipsync._download_url(payload), expected)

    def test_missing_download_url_is_a_request_error(self):
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync._download_url({"status": "complete"})
        self.assertIn("without a video URL", str(ctx.exception))

    def test_non_http_or_credentialed_download_urls_are_refused(self):
        for bad in ("ftp://cdn.hedra.com/x.mp4", "javascript:alert(1)",
                    "https://user:pass@cdn.hedra.com/x.mp4"):
            with self.subTest(url=bad):
                with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
                    lipsync._download_url({"status": "complete", "url": bad})
                self.assertIn("not http(s)", str(ctx.exception))
                self.assertNotIn("pass", str(ctx.exception))
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync._download_url({"status": "complete", "url": "   "})
        self.assertIn("without a video URL", str(ctx.exception))

    def test_download_redirect_off_the_host_is_refused_before_the_body(self):
        self._run_to_complete()
        redirect = FakeResponse(VIDEO, final_url="https://evil.example/video.mp4",
                                content_type="video/mp4", url=VIDEO_URL)
        self.urlopen.responses.append(redirect)
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("redirected off the provider host", str(ctx.exception))
        self.assertEqual(redirect.reads, 0)
        self.assertFalse(pathlib.Path(self.media, OUTPUT_NAME).exists())

    def test_oversized_download_is_refused(self):
        self._run_to_complete()
        self.queue_download()
        with mock.patch.object(lipsync, "MAX_OUTPUT_BYTES", 8):
            with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
                lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("byte cap", str(ctx.exception))
        self.assertFalse(pathlib.Path(self.media, OUTPUT_NAME).exists())

    def test_empty_download_is_a_request_error(self):
        self._run_to_complete()
        self.queue_download(b"")
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("empty body", str(ctx.exception))

    def test_download_http_error_is_a_typed_failure(self):
        self._run_to_complete()
        self.urlopen.responses.append(FakeResponse(b"", status=404))
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("HTTP 404", str(ctx.exception))


# =========================================================================== success path
class SuccessTests(_Base):
    def test_full_run_records_the_asset_file_provenance_and_usage(self):
        self.arrange_success()
        result = lipsync.generate(IMAGE_ID, AUDIO_ID)

        self.assertEqual(set(result), RETURN_KEYS)
        self.assertEqual(result["file"], OUTPUT_NAME)
        self.assertEqual(result["model"], MODEL)
        self.assertEqual(result["licence"], "lab-owned")
        self.assertEqual(result["seconds"], int(WAV_SECONDS))
        self.assertEqual(result["source_asset_id"], IMAGE_ID)
        self.assertEqual(result["audio_asset_id"], AUDIO_ID)
        self.assertEqual(result["url"], f"/media/{OUTPUT_NAME}")
        self.assertFalse(result["reused"])
        self.assertIs(result["provisional"], True)
        self.assertIsInstance(result["elapsed_seconds"], float)

        written = pathlib.Path(self.media, OUTPUT_NAME)
        self.assertTrue(written.is_file())
        self.assertEqual(written.read_bytes(), VIDEO)

        row = self.fake.inserted[-1]
        self.assertEqual(row["brand_id"], 1)
        self.assertEqual(row["prompt"], PROMPT)
        self.assertEqual(row["file"], OUTPUT_NAME)

        recorded = self.fake.assets[result["asset_id"]]
        self.assertEqual(recorded["model"], MODEL)
        self.assertEqual(recorded["licence"], "lab-owned")
        self.assertEqual(recorded["prompt_sha256"], provenance.prompt_sha256(PROMPT))
        self.assertIsNone(recorded["source_url"])

        self.assertEqual(len(self.fake.usage), 1)
        usage = self.fake.usage[0]
        self.assertEqual(usage["workspace_id"], WORKSPACE)
        self.assertEqual(usage["kind"], "other")
        self.assertEqual(usage["unit"], "second")
        self.assertEqual(usage["quantity"], int(WAV_SECONDS))
        self.assertEqual(usage["provider"], "hedra")
        self.assertEqual(usage["model"], MODEL)

    def test_no_temp_or_part_file_is_left_behind(self):
        self.arrange_success()
        lipsync.generate(IMAGE_ID, AUDIO_ID)
        leftovers = [name for name in self.media_files() if name.endswith(".part")]
        self.assertEqual(leftovers, [])

    def test_unknown_audio_duration_records_zero_quantity(self):
        self.media_path(AUDIO_NAME).write_bytes(MP3)
        self.arrange_success()
        result = lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertEqual(result["seconds"], 0)
        self.assertEqual(self.fake.usage[0]["quantity"], 0)

    def test_flac_audio_length_is_used_for_the_ledger(self):
        self.media_path(AUDIO_NAME).write_bytes(make_flac(4.0))
        self.arrange_success()
        lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertEqual(self.fake.usage[0]["quantity"], 4)

    def test_db_failure_removes_the_freshly_written_video(self):
        def explode(sql, params):
            if normalise(sql).startswith("insert into asset("):
                raise RuntimeError("insert failed")

        self.fake.pre_execute = explode
        self.arrange_success()
        with self.assertRaises(RuntimeError):
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertFalse(pathlib.Path(self.media, OUTPUT_NAME).exists())
        self.assertEqual(self.media_files(), sorted([AUDIO_NAME, IMAGE_NAME]))

    def test_failure_after_write_keeps_a_pre_existing_file(self):
        self.arrange_success()
        lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertTrue(pathlib.Path(self.media, OUTPUT_NAME).is_file())

        def explode(sql, params):
            if normalise(sql).startswith("insert into asset("):
                raise RuntimeError("insert failed")

        self.fake.pre_execute = explode
        self.arrange_success()
        with self.assertRaises(RuntimeError):
            lipsync.generate(IMAGE_ID, AUDIO_ID, force=True)
        self.assertTrue(pathlib.Path(self.media, OUTPUT_NAME).is_file())

    def test_no_usage_or_asset_row_is_written_before_the_download(self):
        self.arrange_uploads_and_generation()
        self.queue_poll("complete", url=VIDEO_URL)
        self.queue_download(b"")
        with self.assertRaises(lipsync.LipsyncRequestError):
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertEqual(self.fake.inserted, [])
        self.assertEqual(self.fake.usage, [])

    def test_success_is_logged_without_the_api_key(self):
        self.arrange_success()
        with self.assertLogs("lipsync", level="INFO") as captured:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        text = "\n".join(captured.output)
        self.assertIn(OUTPUT_NAME, text)
        self.assertNotIn(API_KEY, text)

    def test_string_asset_ids_are_accepted(self):
        self.arrange_success()
        result = lipsync.generate(str(IMAGE_ID), str(AUDIO_ID))
        self.assertEqual(result["source_asset_id"], IMAGE_ID)
        self.assertEqual(result["audio_asset_id"], AUDIO_ID)


# =========================================================================== idempotency
class IdempotencyTests(_Base):
    def test_existing_row_and_file_are_reused_without_network(self):
        self.fake.add_lipsync_row(asset_id=200)
        pathlib.Path(self.media, OUTPUT_NAME).write_bytes(VIDEO)
        result = lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertEqual(self.urlopen.calls, [])
        self.assertTrue(result["reused"])
        self.assertEqual(result["asset_id"], 200)
        self.assertEqual(result["seconds"], int(WAV_SECONDS))
        self.assertEqual(result["elapsed_seconds"], 0.0)
        self.assertEqual(result["url"], f"/media/{OUTPUT_NAME}")

    def test_reuse_is_per_model(self):
        self.fake.add_lipsync_row(asset_id=201, model="omnia-1")
        pathlib.Path(self.media, OUTPUT_NAME).write_bytes(VIDEO)
        self.arrange_success()
        result = lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertFalse(result["reused"])

    def test_reuse_requires_the_file_to_exist(self):
        self.fake.add_lipsync_row(asset_id=202)
        self.arrange_success()
        result = lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertFalse(result["reused"])

    def test_reuse_ignores_a_row_pointing_at_another_file(self):
        self.fake.add_lipsync_row(asset_id=203, filename="renders/other.mp4")
        pathlib.Path(self.media, "renders").mkdir()
        pathlib.Path(self.media, "renders", "other.mp4").write_bytes(VIDEO)
        self.arrange_success()
        result = lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertFalse(result["reused"])

    def test_force_runs_the_generation_again_and_adds_a_row(self):
        self.arrange_success()
        first = lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.arrange_success()
        second = lipsync.generate(IMAGE_ID, AUDIO_ID, force=True)
        self.assertFalse(second["reused"])
        self.assertNotEqual(first["asset_id"], second["asset_id"])
        self.assertEqual(len(self.fake.inserted), 2)
        self.assertEqual(second["file"], OUTPUT_NAME)


# =========================================================================== SQL / safety
class SqlSafetyTests(_Base):
    def test_every_statement_is_parameterized(self):
        self.arrange_success()
        lipsync.generate(IMAGE_ID, AUDIO_ID)
        statements = self.fake.statements()
        self.assertGreaterEqual(len(statements), 4)
        for call in statements:
            self.assertIn("%s", call["sql"], msg=call["sql"][:120])
            self.assertGreaterEqual(placeholders(call["raw_sql"]), len(call["params"]),
                                    msg=call["sql"][:120])

    def test_queries_pass_the_single_workspace_id(self):
        self.arrange_success()
        lipsync.generate(IMAGE_ID, AUDIO_ID)
        for call in self.fake.calls:
            self.assertEqual(call["ws"], WORKSPACE)

    def test_no_ddl_is_ever_executed(self):
        self.arrange_success()
        lipsync.generate(IMAGE_ID, AUDIO_ID)
        for call in self.fake.statements():
            for keyword in (" create ", " alter ", " drop ", "truncate"):
                self.assertNotIn(keyword, f" {call['sql']} ", msg=call["sql"][:120])

    def test_source_query_uses_a_bound_id(self):
        self.arrange_success()
        lipsync.generate(IMAGE_ID, AUDIO_ID)
        source_calls = [
            call for call in self.fake.calls
            if call["sql"].startswith("select id, file, brand_id")
        ]
        self.assertEqual(len(source_calls), 2)  # image + audio
        self.assertEqual(source_calls[0]["params"], (IMAGE_ID,))
        self.assertEqual(source_calls[1]["params"], (AUDIO_ID,))

    def test_usage_entry_uses_the_allowed_vocabulary(self):
        self.arrange_success()
        lipsync.generate(IMAGE_ID, AUDIO_ID)
        params = self.fake.params_for("insert into usage_entry")
        self.assertEqual(params[0], WORKSPACE)
        self.assertIn(params[1], ("llm", "image", "embedding", "render", "storage", "other"))
        self.assertIn(params[2], ("token", "image", "second", "request", "byte", "other"))
        self.assertEqual(params[4], "hedra")

    def test_no_tenant_or_publication_tables_are_written(self):
        self.arrange_success()
        lipsync.generate(IMAGE_ID, AUDIO_ID)
        blob = " ".join(call["sql"] for call in self.fake.statements())
        for table in ("content_version", "publication", "approval", "jobs"):
            self.assertNotIn(f" {table}", blob)


# =========================================================================== error hygiene
class SafetyTests(_Base):
    def test_error_text_scrubs_the_key_and_url_query_strings(self):
        self.urlopen.error = urllib.error.URLError(
            f"cannot reach {API_BASE}/assets?api_key={API_KEY}&sig=SUPER"
        )
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        message = str(ctx.exception)
        self.assertNotIn(API_KEY, message)
        self.assertNotIn("SUPER", message)
        self.assertNotIn("api_key=", message)
        self.assertIn(API_BASE, message)

    def test_timeout_is_reported_as_a_timeout(self):
        self.urlopen.error = TimeoutError("timed out")
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("timed out", str(ctx.exception))

    def test_http_error_carries_the_status(self):
        self.urlopen.error = urllib.error.HTTPError(
            f"{API_BASE}/assets", 429, "Too Many Requests", {}, None
        )
        with self.assertRaises(lipsync.LipsyncRequestError) as ctx:
            lipsync.generate(IMAGE_ID, AUDIO_ID)
        self.assertIn("HTTP 429", str(ctx.exception))
        self.assertNotIn(API_KEY, str(ctx.exception))

    def test_source_is_argfree_and_has_no_shell_or_extra_dependencies(self):
        source = pathlib.Path(lipsync.__file__).read_text(encoding="utf-8")
        for token in ("import requests", "import httpx", "import subprocess",
                      "os.system", "shell=True", "sys.argv", "create table",
                      "alter table", "drop table"):
            self.assertNotIn(token, source, f"lipsync.py must not contain {token!r}")

    def test_no_network_call_happens_at_import_time(self):
        source = pathlib.Path(lipsync.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue  # bodies are only reached when called
            segment = ast.get_source_segment(source, node) or ""
            for token in ("urlopen(", "socket.", "requests.", "connect("):
                self.assertNotIn(token, segment, f"import-time call: {token!r}")

    def test_public_surface_is_complete(self):
        for name in ("generate", "describe", "LipsyncUnavailable", "LipsyncRequestError",
                     "LipsyncAssetError", "API_KEY_ENV", "POLL_DEADLINE", "NOTE",
                     "PROVISIONAL"):
            self.assertIn(name, lipsync.__all__)
        self.assertIn("Hedra API shape documented from public docs", lipsync.NOTE)
        self.assertIs(lipsync.PROVISIONAL, True)


if __name__ == "__main__":
    unittest.main()
