"""Unit tests for motion.py -- stdlib ``unittest`` only, fully hermetic.

Run from the app directory with::

    python -m unittest test_motion -v

What is faked
-------------
* **psycopg** -- a stub module is registered before ``db`` is imported when the real driver is
  not installed (the host Python has none). ``motion.query`` / ``motion.tx`` are monkeypatched
  to an in-memory ``FakeDB``; no connection is opened. The real ``provenance.record_asset``
  runs against the fake cursor, so the provenance columns are exercised for real.
* **HTTP** -- ``urllib.request.urlopen`` is replaced by ``FakeUrlopen``: every request's URL,
  method, headers, body and timeout are inspected; responses are in-memory JSON, raw video
  bytes, programmed HTTP errors, foreign redirects or unreadable bodies. No network, no
  kie.ai/WaveSpeedAI account, no key.
* **MEDIA** -- every test gets a fresh temporary directory through ``MEDIA_DIR``; the fixture
  is a real PNG (``zlib`` + ``struct``) so magic-byte sniffing is exercised for real.
* **clock/sleep** -- ``motion._sleep`` records instead of sleeping; the deadline test injects
  a fake ``_clock``.

Covers: fail-closed key handling per provider before any DB/network work, env/URL validation,
``describe()`` shape and secret hygiene (host-only endpoint, provisional marker, both
providers), the "local still without a public image_url" refusal (the Tailscale-only
constraint), input validation (provider/seconds/resolution/prompt/image_url/asset id), the
documented kie Kling 3.0 and WaveSpeed Seedance 2.5 submit shapes (including the text-vs-image
endpoint split), task-id extraction, the poll loops (status mapping, unknown statuses, 900 s
deadline), result-URL extraction, download hygiene (no API key to the result host, bounded
body, foreign-redirect refusal), the asset + provenance + ``usage_entry`` transaction with an
integer estimate in ``reserved_minor`` and ``settled_minor = 0``, request-hash idempotency and
``force``, cleanup on DB failure, parameterized workspace-scoped SQL, and URL/key-scrubbed
error text. Also asserts ``providers.py`` is untouched by this module.
"""

from __future__ import annotations

import ast
import contextlib
import json
import os
import pathlib
import re
import shutil
import struct
import sys
import tempfile
import types
import unittest
import urllib.error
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
            RuntimeError("test_motion: a real connection must never be opened")
        )
        sys.modules.setdefault("psycopg", psycopg_stub)
        sys.modules.setdefault("psycopg.rows", rows_stub)


_stub_psycopg_if_missing()

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import motion  # noqa: E402  (after the psycopg stub)
import provenance  # noqa: E402
from db import WS as WORKSPACE  # noqa: E402

KIE_BASE = "https://api.kie.ai"
KIE_KEY = "KIE-SENTINEL-KEY-7c1a-must-never-appear"
KIE_TASK_ID = "task_kling-3.0_1765187774173"
KIE_VIDEO_URL = "https://tempfile.aiquickdraw.com/kie/motion/out.mp4"
WS_BASE = "https://api.wavespeed.ai/api/v3"
WS_KEY = "WAVESPEED-SENTINEL-KEY-42f9-must-never-appear"
WS_TASK_ID = "task-abc123"
WS_VIDEO_URL = "https://cdn.wavespeed.ai/outputs/task-abc123.mp4"

IMAGE_ID = 6
IMAGE_NAME = "cf_1_18322820.png"
IMAGE_URL = "https://cdn.example.com/stills/frame-6.png"
SECONDS = 5
RESOLUTION = "720p"
PROMPT = "a slow dolly shot across a sunlit workshop"
VIDEO = b"\x00\x00\x00\x18ftypmp42" + b"video-payload" * 64

KIE_RUN = "kling_kie"
WS_RUN = "seedance_wavespeed"
RETURN_KEYS = {
    "asset_id",
    "file",
    "provider",
    "model",
    "mode",
    "prompt",
    "image_asset_id",
    "image_url_host",
    "seconds",
    "resolution",
    "reused",
    "url",
    "licence",
    "cost_estimate_minor",
    "cost_estimate_note",
    "request_hash",
    "elapsed_seconds",
    "provisional",
}


# --------------------------------------------------------------------------- fixtures
def make_png(width: int = 64, height: int = 48,
             rgb: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    """A genuinely valid RGB PNG (correct CRCs), so the sniffer reads real bytes."""
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


SOURCE_PNG = make_png()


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
    """Stand-in for ``http.client.HTTPResponse`` (the fields motion.py reads)."""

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
    """In-memory database covering exactly motion.py's statements + provenance's UPDATE."""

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

    def add_motion_row(self, *, asset_id: int = 200, filename: str,
                       prompt: str = PROMPT, model: str = motion.KLING_MODEL) -> dict:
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
        workspace_id, kind, unit, quantity, reserved_minor, provider, model = params
        entry = {
            "workspace_id": workspace_id,
            "kind": kind,
            "unit": unit,
            "quantity": quantity,
            "reserved_minor": reserved_minor,
            "settled_minor": 0,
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
        self.urlopen = FakeUrlopen()
        self.sleeps: list[float] = []
        self.media = tempfile.mkdtemp(prefix="motion-test-")
        self.addCleanup(shutil.rmtree, self.media, True)
        (pathlib.Path(self.media) / IMAGE_NAME).write_bytes(SOURCE_PNG)

        self.patchers = [
            mock.patch.dict(
                os.environ,
                {
                    "MEDIA_DIR": self.media,
                    "MEDIA": "",
                    "KIE_API_KEY": KIE_KEY,
                    "KIE_API_URL": KIE_BASE,
                    "WAVESPEED_API_KEY": WS_KEY,
                    "WAVESPEED_API_URL": WS_BASE,
                    "WORKSPACE_ID": WORKSPACE,
                },
                clear=True,
            ),
            mock.patch.object(motion, "query", self.fake.query),
            mock.patch.object(motion, "tx", self.fake.tx),
            mock.patch.object(motion.urllib.request, "urlopen", self.urlopen),
            mock.patch.object(motion, "_sleep", self.sleeps.append),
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

    def hash_for(self, provider: str = KIE_RUN, prompt: str = PROMPT,
                 image_asset_id: int | None = None, image_url: str | None = None,
                 seconds: int = SECONDS, resolution: str = RESOLUTION) -> str:
        model = (motion.SEEDANCE_T2V_MODEL if provider == WS_RUN
                 else motion.KLING_MODEL)
        if provider == WS_RUN and (image_asset_id is not None or image_url):
            model = motion.SEEDANCE_I2V_MODEL
        return motion._request_hash(provider, model, prompt, image_asset_id, image_url,
                                    seconds, resolution)

    def output_name(self, provider: str = KIE_RUN, prompt: str = PROMPT,
                    image_asset_id: int | None = None, image_url: str | None = None,
                    seconds: int = SECONDS, resolution: str = RESOLUTION) -> str:
        digest = self.hash_for(provider, prompt, image_asset_id, image_url, seconds, resolution)
        return f"motion_{provider}_{digest[:16]}.mp4"

    # -- queued responses --------------------------------------------------
    def queue_json(self, payload, *, status: int = 200,
                   content_type: str | None = "application/json") -> FakeResponse:
        response = FakeResponse(
            json.dumps(payload).encode("utf-8"), status=status, content_type=content_type
        )
        self.urlopen.responses.append(response)
        return response

    def queue_kie_submit(self, task_id: str = KIE_TASK_ID) -> FakeResponse:
        return self.queue_json({"code": 200, "msg": "success",
                                "data": {"taskId": task_id}})

    def queue_kie_poll(self, state: str, *, result_url: str | None = None,
                       extra: dict | None = None) -> FakeResponse:
        data: dict = {"taskId": KIE_TASK_ID, "state": state,
                      "model": motion.KLING_MODEL}
        if state.lower() in ("success", "succeeded", "complete", "completed"):
            data["resultJson"] = json.dumps(
                {"resultUrls": [result_url or KIE_VIDEO_URL]}
            )
        if extra:
            data.update(extra)
        return self.queue_json({"code": 200, "msg": "success", "data": data})

    def queue_ws_submit(self, task_id: str = WS_TASK_ID) -> FakeResponse:
        return self.queue_json({
            "code": 200,
            "message": "success",
            "data": {"id": task_id, "status": "created",
                     "urls": {"get": f"{WS_BASE}/predictions/{task_id}/result"}},
        })

    def queue_ws_poll(self, status: str, *, result_url: str | None = None,
                      extra: dict | None = None) -> FakeResponse:
        data: dict = {"id": WS_TASK_ID, "status": status,
                      "model": motion.SEEDANCE_T2V_MODEL}
        if status.lower() in ("completed", "complete", "succeeded", "success"):
            data["outputs"] = [result_url or WS_VIDEO_URL]
        if extra:
            data.update(extra)
        return self.queue_json({"code": 200, "message": "success", "data": data})

    def queue_download(self, data: bytes = VIDEO, *, content_type: str | None = "video/mp4",
                       url: str = KIE_VIDEO_URL) -> FakeResponse:
        response = FakeResponse(data, status=200, content_type=content_type, url=url)
        self.urlopen.responses.append(response)
        return response

    def arrange_kie(self, *, states: tuple[str, ...] = ("success",),
                    video: bytes = VIDEO, content_type: str | None = "video/mp4",
                    video_url: str = KIE_VIDEO_URL) -> None:
        self.queue_kie_submit()
        for state in states:
            self.queue_kie_poll(state, result_url=video_url)
        self.queue_download(video, content_type=content_type, url=video_url)

    def arrange_ws(self, *, statuses: tuple[str, ...] = ("completed",),
                   video: bytes = VIDEO, content_type: str | None = "video/mp4",
                   video_url: str = WS_VIDEO_URL) -> None:
        self.queue_ws_submit()
        for status in statuses:
            self.queue_ws_poll(status, result_url=video_url)
        self.queue_download(video, content_type=content_type, url=video_url)


# =========================================================================== availability
class AvailabilityTests(unittest.TestCase):
    def test_available_requires_that_provider_key_only(self):
        with mock.patch.dict(os.environ, {"KIE_API_KEY": KIE_KEY}, clear=True):
            self.assertTrue(motion.available(KIE_RUN))
            self.assertFalse(motion.available(WS_RUN))
        with mock.patch.dict(os.environ, {"KIE_API_KEY": "  "}, clear=True):
            self.assertFalse(motion.available(KIE_RUN))
        with mock.patch.dict(os.environ, {"WAVESPEED_API_KEY": WS_KEY}, clear=True):
            self.assertTrue(motion.available(WS_RUN))
            self.assertFalse(motion.available(KIE_RUN))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(motion.available(KIE_RUN))
            self.assertFalse(motion.available(WS_RUN))

    def test_api_key_fails_closed_naming_the_env_var(self):
        for provider, env_name in ((KIE_RUN, "KIE_API_KEY"),
                                   (WS_RUN, "WAVESPEED_API_KEY")):
            with self.subTest(provider=provider):
                with mock.patch.dict(os.environ, {}, clear=True):
                    with self.assertRaises(motion.MotionUnavailable) as ctx:
                        motion.api_key(provider)
                self.assertEqual(ctx.exception.env_names, (env_name,))
                self.assertIn(env_name, str(ctx.exception))

    def test_api_key_strips_whitespace(self):
        with mock.patch.dict(os.environ, {"KIE_API_KEY": f"  {KIE_KEY}  "}, clear=True):
            self.assertEqual(motion.api_key(KIE_RUN), KIE_KEY)

    def test_unknown_provider_is_a_value_error_on_every_entry(self):
        for call in (
            lambda: motion.describe("nope"),
            lambda: motion.available("nope"),
            lambda: motion.api_key("nope"),
            lambda: motion.api_url("nope"),
            lambda: motion.generate("nope", prompt=PROMPT),
        ):
            with self.assertRaises(ValueError):
                call()

    def test_api_url_defaults_and_is_validated(self):
        with mock.patch.dict(os.environ, {"KIE_API_KEY": KIE_KEY}, clear=True):
            self.assertEqual(motion.api_url(KIE_RUN), "https://api.kie.ai")
        with mock.patch.dict(os.environ, {"WAVESPEED_API_KEY": WS_KEY}, clear=True):
            self.assertEqual(motion.api_url(WS_RUN), "https://api.wavespeed.ai/api/v3")
        with mock.patch.dict(
            os.environ,
            {"KIE_API_KEY": KIE_KEY, "KIE_API_URL": "https://api.kie.ai/"},
            clear=True,
        ):
            self.assertEqual(motion.api_url(KIE_RUN), "https://api.kie.ai")
        with mock.patch.dict(
            os.environ,
            {"KIE_API_KEY": KIE_KEY, "KIE_API_URL": "ftp://secret-host?token=sekrit"},
            clear=True,
        ):
            with self.assertRaises(motion.MotionRequestError) as ctx:
                motion.api_url(KIE_RUN)
        self.assertIn("KIE_API_URL", str(ctx.exception))
        self.assertNotIn("sekrit", str(ctx.exception))


# =========================================================================== describe
class DescribeTests(unittest.TestCase):
    def test_describe_kling_reports_the_lane_without_values(self):
        with mock.patch.dict(
            os.environ,
            {"KIE_API_KEY": KIE_KEY, "KIE_API_URL": KIE_BASE},
            clear=True,
        ):
            info = motion.describe(KIE_RUN)
        self.assertEqual(set(info), {
            "provider", "configured", "endpoint", "env_required", "model", "cost_hint",
            "provisional", "notes", "supports",
        })
        self.assertTrue(info["configured"])
        self.assertEqual(info["provider"], "kling_kie")
        self.assertEqual(info["env_required"], ["KIE_API_KEY"])
        self.assertEqual(info["endpoint"], "https://api.kie.ai")
        self.assertEqual(info["model"], "kling-3.0/video")
        self.assertIn("$0.0755/s", info["cost_hint"])
        self.assertIs(info["provisional"], True)
        self.assertEqual(info["supports"], {
            "text_to_video": True, "image_to_video": True, "image_base64": False,
        })
        self.assertIn("PROVISIONAL", info["notes"])
        self.assertNotIn(KIE_KEY, json.dumps(info))

    def test_describe_seedance_reports_the_lane_without_values(self):
        with mock.patch.dict(
            os.environ,
            {"WAVESPEED_API_KEY": WS_KEY, "WAVESPEED_API_URL": WS_BASE},
            clear=True,
        ):
            info = motion.describe(WS_RUN)
        self.assertTrue(info["configured"])
        self.assertEqual(info["provider"], "seedance_wavespeed")
        self.assertEqual(info["env_required"], ["WAVESPEED_API_KEY"])
        self.assertEqual(info["endpoint"], "https://api.wavespeed.ai")
        self.assertEqual(info["model"], "bytedance/seedance-2.5")
        self.assertIn("$0.36/s", info["cost_hint"])
        self.assertIs(info["provisional"], True)
        self.assertEqual(info["supports"]["image_base64"], False)
        self.assertNotIn(WS_KEY, json.dumps(info))

    def test_describe_defaults_to_kling(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(motion.describe()["provider"], "kling_kie")

    def test_describe_endpoint_is_host_only(self):
        with mock.patch.dict(
            os.environ,
            {"KIE_API_KEY": KIE_KEY,
             "KIE_API_URL": "https://api.kie.ai/api/v1?token=sekrit#frag"},
            clear=True,
        ):
            info = motion.describe(KIE_RUN)
        self.assertEqual(info["endpoint"], "https://api.kie.ai")
        blob = json.dumps(info)
        self.assertNotIn("sekrit", blob)
        self.assertNotIn("/api/v1", info["endpoint"])
        self.assertNotIn(KIE_KEY, blob)

    def test_describe_is_unconfigured_without_a_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            for provider in (KIE_RUN, WS_RUN):
                info = motion.describe(provider)
                self.assertFalse(info["configured"])
                self.assertIsNone(info["endpoint"])
                self.assertIs(info["provisional"], True)
                self.assertIn("PROVISIONAL", info["notes"])
        self.assertIn("first live call", motion.NOTE)
        self.assertIs(motion.PROVISIONAL, True)


# =========================================================================== validation
class ValidationTests(unittest.TestCase):
    def test_provider_accepts_known_ids_and_strips_whitespace(self):
        self.assertEqual(motion._provider_value("kling_kie"), "kling_kie")
        self.assertEqual(motion._provider_value(f"  {WS_RUN}  "), WS_RUN)

    def test_provider_rejects_everything_else(self):
        for bad in ("", "  ", None, 7, "kling", "kie", "seedance"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                motion._provider_value(bad)

    def test_asset_id_accepts_positive_ints_and_digits_only(self):
        self.assertEqual(motion._asset_id_value(6), 6)
        self.assertEqual(motion._asset_id_value(" 42 "), 42)
        for bad in (0, -1, True, False, 1.5, None, "abc", "", "0", "-3"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                motion._asset_id_value(bad)

    def test_seconds_are_bounded_per_provider(self):
        self.assertEqual(motion._seconds_value(KIE_RUN, 3), 3)
        self.assertEqual(motion._seconds_value(KIE_RUN, 15), 15)
        self.assertEqual(motion._seconds_value(WS_RUN, 4), 4)
        self.assertEqual(motion._seconds_value(WS_RUN, 30), 30)
        self.assertEqual(motion._seconds_value(KIE_RUN, " 5 "), 5)
        for provider, bad in (
            (KIE_RUN, 2), (KIE_RUN, 16), (WS_RUN, 3), (WS_RUN, 31),
            (KIE_RUN, True), (KIE_RUN, 5.0), (KIE_RUN, None), (KIE_RUN, ""),
            (KIE_RUN, "five"),
        ):
            with self.assertRaises(ValueError, msg=f"{provider} {bad!r}"):
                motion._seconds_value(provider, bad)
        with self.assertRaises(ValueError) as ctx:
            motion._seconds_value(KIE_RUN, 2)
        self.assertIn("between 3 and 15", str(ctx.exception))

    def test_resolution_is_normalised_and_bounded(self):
        self.assertEqual(motion._resolution_value(KIE_RUN, "720p"), "720p")
        self.assertEqual(motion._resolution_value(KIE_RUN, " 1080P "), "1080p")
        self.assertEqual(motion._resolution_value(KIE_RUN, "4k"), "4k")
        self.assertEqual(motion._resolution_value(KIE_RUN, "2160p"), "4k")
        self.assertEqual(motion._resolution_value(WS_RUN, "480p"), "480p")
        self.assertEqual(motion._resolution_value(WS_RUN, "HD"), "720p")
        for provider, bad in (
            (KIE_RUN, "480p"), (KIE_RUN, "8k"), (KIE_RUN, ""), (KIE_RUN, None),
            (WS_RUN, "240p"), (WS_RUN, 720),
        ):
            with self.assertRaises(ValueError, msg=f"{provider} {bad!r}"):
                motion._resolution_value(provider, bad)

    def test_prompt_is_stripped_and_capped(self):
        self.assertIsNone(motion._prompt_value(None))
        self.assertIsNone(motion._prompt_value("   "))
        self.assertEqual(motion._prompt_value("  a slow pan  "), "a slow pan")
        with self.assertRaises(ValueError):
            motion._prompt_value(7)
        with self.assertRaises(ValueError):
            motion._prompt_value("x" * 2501)

    def test_image_url_must_be_public_http_without_credentials(self):
        self.assertIsNone(motion._image_url_value(None))
        self.assertEqual(motion._image_url_value(f"  {IMAGE_URL}  "), IMAGE_URL)
        self.assertEqual(motion._image_url_value("http://example.com/a.png"),
                         "http://example.com/a.png")
        for bad in ("ftp://example.com/a.png", "javascript:alert(1)",
                    "https://user:pass@example.com/a.png", "", "   ",
                    7, "https://example.com/" + "a" * 3000):
            with self.assertRaises(ValueError, msg=repr(bad)):
                motion._image_url_value(bad)

    def test_error_types_are_routable(self):
        self.assertTrue(issubclass(motion.MotionAssetError, ValueError))
        self.assertTrue(issubclass(motion.MotionAssetError, motion.MotionError))
        self.assertFalse(issubclass(motion.MotionRequestError, ValueError))
        self.assertTrue(issubclass(motion.MotionUnavailable, motion.MotionError))


# =========================================================================== prompt + refusal
class PromptAndRefusalTests(unittest.TestCase):
    def test_prompt_used_verbatim_when_supplied(self):
        self.assertEqual(motion._request_prompt("  pan  ", 6, None), "pan")
        self.assertEqual(motion._request_prompt("pan", None, IMAGE_URL), "pan")

    def test_deterministic_prompt_for_an_image_without_text(self):
        self.assertEqual(motion._request_prompt(None, 6, None), "motion of asset 6")

    def test_image_url_without_prompt_or_asset_is_refused(self):
        with self.assertRaises(motion.MotionAssetError) as ctx:
            motion._request_prompt(None, None, IMAGE_URL)
        self.assertIn("prompt is required", str(ctx.exception))

    def test_no_input_at_all_is_refused(self):
        with self.assertRaises(motion.MotionAssetError) as ctx:
            motion._request_prompt(None, None, None)
        self.assertIn("prompt (text-to-video)", str(ctx.exception))

    def test_local_only_asset_is_refused_for_both_providers(self):
        for provider in (KIE_RUN, WS_RUN):
            with self.subTest(provider=provider):
                with self.assertRaises(motion.MotionAssetError) as ctx:
                    motion._require_public_image(motion.PROVIDERS[provider], 6, None)
                message = str(ctx.exception)
                self.assertIn("needs an explicit public image_url", message)
                self.assertIn("does not accept base64/data-URI input", message)
                self.assertIn("Tailscale-only", message)
                self.assertIn("asset 6", message)
                self.assertIn("no public", message.lower())

    def test_asset_plus_explicit_url_is_allowed(self):
        motion._require_public_image(motion.PROVIDERS[KIE_RUN], 6, IMAGE_URL)
        motion._require_public_image(motion.PROVIDERS[WS_RUN], 6, IMAGE_URL)
        motion._require_public_image(motion.PROVIDERS[KIE_RUN], None, None)


# =========================================================================== hash + cost
class HashAndCostTests(unittest.TestCase):
    def test_request_hash_is_deterministic_and_whitespace_stable(self):
        first = motion._request_hash(KIE_RUN, motion.KLING_MODEL, "a   slow\npan", None,
                                     None, 5, "720p")
        second = motion._request_hash(KIE_RUN, motion.KLING_MODEL, "a slow pan", None,
                                      None, 5, "720p")
        self.assertEqual(first, second)
        self.assertRegex(first, r"^[0-9a-f]{64}$")

    def test_request_hash_changes_with_every_material_field(self):
        base = motion._request_hash(KIE_RUN, motion.KLING_MODEL, "a pan", None, None,
                                    5, "720p")
        variants = {
            "provider": motion._request_hash(WS_RUN, motion.KLING_MODEL, "a pan", None,
                                             None, 5, "720p"),
            "model": motion._request_hash(KIE_RUN, "other-model", "a pan", None, None,
                                          5, "720p"),
            "prompt": motion._request_hash(KIE_RUN, motion.KLING_MODEL, "a tilt", None,
                                           None, 5, "720p"),
            "asset": motion._request_hash(KIE_RUN, motion.KLING_MODEL, "a pan", 6,
                                          IMAGE_URL, 5, "720p"),
            "url": motion._request_hash(KIE_RUN, motion.KLING_MODEL, "a pan", 6,
                                        "https://other.example/a.png", 5, "720p"),
            "seconds": motion._request_hash(KIE_RUN, motion.KLING_MODEL, "a pan", None,
                                            None, 6, "720p"),
            "resolution": motion._request_hash(KIE_RUN, motion.KLING_MODEL, "a pan", None,
                                               None, 5, "1080p"),
        }
        for name, digest in variants.items():
            self.assertNotEqual(base, digest, msg=name)

    def test_cost_estimate_is_integer_minor_units(self):
        kie = motion.PROVIDERS[KIE_RUN]
        ws = motion.PROVIDERS[WS_RUN]
        self.assertEqual(motion._estimate_minor(kie, 5, "720p"), 38)    # 5 x $0.0755
        self.assertEqual(motion._estimate_minor(kie, 10, "1080p"), 101)  # 10 x $0.101
        self.assertEqual(motion._estimate_minor(kie, 5, "4k"), 189)      # 5 x $0.3775
        self.assertEqual(motion._estimate_minor(ws, 5, "480p"), 90)
        self.assertEqual(motion._estimate_minor(ws, 5, "720p"), 180)
        self.assertEqual(motion._estimate_minor(ws, 5, "1080p"), 450)
        self.assertEqual(motion._estimate_minor(ws, 5, "4k"), 900)
        for estimate in (motion._estimate_minor(kie, 5, "720p"),
                         motion._estimate_minor(ws, 5, "720p")):
            self.assertIsInstance(estimate, int)


# =========================================================================== kie submit
class KlingSubmitTests(_Base):
    def test_text_to_video_body_matches_the_documented_shape(self):
        self.arrange_kie()
        motion.generate(KIE_RUN, prompt=PROMPT)
        call = self.call_for("/api/v1/jobs/createTask")
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], "https://api.kie.ai/api/v1/jobs/createTask")
        self.assertEqual(call["timeout"], motion.REQUEST_TIMEOUT)
        self.assertEqual(header(call, "Content-Type"), "application/json")
        self.assertEqual(header(call, "Authorization"), f"Bearer {KIE_KEY}")
        self.assertEqual(header(call, "Accept"), "application/json")
        self.assertEqual(self.json_body(call), {
            "model": "kling-3.0/video",
            "input": {
                "prompt": PROMPT,
                "sound": False,
                "duration": "5",
                "mode": "std",
                "multi_shots": False,
                "aspect_ratio": "16:9",
            },
        })
        self.assertNotIn(KIE_KEY, (call["data"] or b"").decode("utf-8"))

    def test_image_to_video_body_carries_only_the_public_url(self):
        self.arrange_kie()
        motion.generate(KIE_RUN, prompt=PROMPT, image_asset_id=IMAGE_ID,
                        image_url=IMAGE_URL)
        body = self.json_body(self.call_for("/createTask"))
        self.assertEqual(body["input"]["image_urls"], [IMAGE_URL])
        self.assertNotIn("aspect_ratio", body["input"])
        blob = (self.call_for("/createTask")["data"] or b"").decode("utf-8")
        self.assertNotIn(IMAGE_NAME, blob)       # no local path/name leaks
        self.assertIn(IMAGE_URL, blob)

    def test_resolution_maps_to_the_documented_kling_mode(self):
        for resolution, mode, seconds, estimate in (
            ("720p", "std", 5, 38),
            ("1080p", "pro", 10, 101),
            ("4k", "4K", 5, 189),
        ):
            with self.subTest(resolution=resolution):
                self.setUp()
                self.arrange_kie()
                result = motion.generate(KIE_RUN, prompt=PROMPT, resolution=resolution,
                                         seconds=seconds)
                body = self.json_body(self.call_for("/createTask"))
                self.assertEqual(body["input"]["mode"], mode)
                self.assertEqual(body["input"]["duration"], str(seconds))
                self.assertEqual(result["cost_estimate_minor"], estimate)

    def test_task_id_is_read_from_the_documented_envelope(self):
        self.queue_kie_submit(task_id="task_alt_1")
        self.queue_kie_poll("success")
        self.queue_download()
        motion.generate(KIE_RUN, prompt=PROMPT)
        polls = self.calls_for("/api/v1/jobs/recordInfo")
        self.assertIn("taskId=task_alt_1", polls[0]["url"])

    def test_submit_without_a_task_id_is_a_request_error(self):
        self.queue_json({"code": 200, "msg": "success", "data": {"state": "queued"}})
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertIn("no usable task id", str(ctx.exception))

    def test_submit_envelope_error_is_typed_and_scrubbed(self):
        self.queue_json({"code": 401, "msg": "Unauthorized", "data": None})
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        message = str(ctx.exception)
        self.assertIn("code 401", message)
        self.assertIn("Unauthorized", message)
        self.assertNotIn(KIE_KEY, message)

    def test_submit_http_error_is_a_typed_failure(self):
        self.urlopen.responses.append(FakeResponse(b"{}", status=500))
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertIn("HTTP 500", str(ctx.exception))

    def test_non_json_submit_response_is_a_typed_failure(self):
        self.urlopen.responses.append(FakeResponse(b"<html>oops</html>"))
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertIn("non-JSON", str(ctx.exception))

    def test_foreign_redirect_is_refused_before_the_body_is_read(self):
        redirect = FakeResponse(
            json.dumps({"code": 200, "data": {"taskId": "x"}}).encode(),
            final_url="https://evil.example/createTask",
        )
        self.urlopen.responses.append(redirect)
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertIn("redirected off the provider host", str(ctx.exception))
        self.assertEqual(redirect.reads, 0)

    def test_oversized_metadata_body_is_refused(self):
        self.queue_kie_submit()
        with mock.patch.object(motion, "BODY_LIMIT", 8):
            with self.assertRaises(motion.MotionRequestError) as ctx:
                motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertIn("byte cap", str(ctx.exception))


# =========================================================================== kie poll
class KlingPollTests(_Base):
    def test_polls_until_success_and_sleeps_between_reads(self):
        self.arrange_kie(states=("waiting", "queuing", "generating", "success"))
        result = motion.generate(KIE_RUN, prompt=PROMPT)
        polls = self.calls_for("/api/v1/jobs/recordInfo")
        self.assertEqual(len(polls), 4)
        self.assertEqual(self.sleeps, [5.0, 5.0, 5.0])
        self.assertEqual(header(polls[0], "Authorization"), f"Bearer {KIE_KEY}")
        self.assertTrue(result["file"].startswith("motion_kling_kie_"))
        self.assertTrue(result["file"].endswith(".mp4"))

    def test_fail_state_maps_to_a_typed_error_with_failmsg(self):
        self.queue_kie_submit()
        self.queue_kie_poll("fail", extra={"failCode": "400",
                                           "failMsg": "prompt violates policy\nretry"})
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        message = str(ctx.exception)
        self.assertIn("generation failed", message)
        self.assertIn("prompt violates policy retry", message)
        self.assertNotIn("\n", message)

    def test_fail_state_falls_back_to_the_fail_code(self):
        self.queue_kie_submit()
        self.queue_kie_poll("fail", extra={"failCode": "500"})
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertIn("failCode 500", str(ctx.exception))

    def test_unknown_state_fails_fast_instead_of_polling_forever(self):
        self.queue_kie_submit()
        self.queue_kie_poll("weird_state")
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertIn("unexpected state", str(ctx.exception))
        self.assertEqual(self.sleeps, [])

    def test_missing_state_is_a_shape_error(self):
        for data in ({"taskId": KIE_TASK_ID}, {"taskId": KIE_TASK_ID, "state": 7}):
            with self.subTest(data=data):
                self.setUp()
                self.queue_kie_submit()
                self.queue_json({"code": 200, "msg": "success", "data": data})
                with self.assertRaises(motion.MotionRequestError) as ctx:
                    motion.generate(KIE_RUN, prompt=PROMPT)
                self.assertIn("no usable state", str(ctx.exception))

    def test_poll_envelope_error_is_typed(self):
        self.queue_kie_submit()
        self.queue_json({"code": 422, "msg": "recordInfo is null", "data": None})
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertIn("code 422", str(ctx.exception))
        self.assertIn("recordInfo is null", str(ctx.exception))

    def test_task_id_is_url_quoted(self):
        with mock.patch.object(
            motion, "_get_json", return_value={"code": 200, "data": {"state": "success"}}
        ) as get_json:
            motion._poll(motion.PROVIDERS[KIE_RUN], KIE_BASE, "a b/c")
        self.assertEqual(get_json.call_args[0][2],
                         "/api/v1/jobs/recordInfo?taskId=a%20b%2Fc")
        with mock.patch.object(
            motion, "_get_json", return_value={"code": 200, "data": {"status": "completed"}}
        ) as get_json:
            motion._poll(motion.PROVIDERS[WS_RUN], WS_BASE, "a b/c")
        self.assertEqual(get_json.call_args[0][2],
                         "/predictions/a%20b%2Fc/result")

    def test_poll_deadline_is_900_seconds(self):
        self.assertEqual(motion.POLL_DEADLINE, 900.0)
        self.queue_kie_submit()
        self.queue_kie_poll("generating")
        clock = iter([0.0, 0.0, 0.0, 901.0])
        with mock.patch.object(motion, "_clock", lambda: next(clock, 901.0)):
            with self.assertRaises(motion.MotionRequestError) as ctx:
                motion.generate(KIE_RUN, prompt=PROMPT)
        message = str(ctx.exception)
        self.assertIn("900 s", message)
        self.assertIn("not resubmitted", message)

    def test_poll_http_error_is_a_typed_failure(self):
        self.queue_kie_submit()
        self.urlopen.responses.append(FakeResponse(b"{}", status=503))
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertIn("HTTP 503", str(ctx.exception))


# =========================================================================== wavespeed submit
class WavespeedSubmitTests(_Base):
    def test_text_to_video_posts_the_documented_model_endpoint(self):
        self.arrange_ws()
        motion.generate(WS_RUN, prompt=PROMPT)
        call = self.call_for("/bytedance/seedance-2.5/text-to-video")
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"],
                         "https://api.wavespeed.ai/api/v3/bytedance/seedance-2.5/text-to-video")
        self.assertEqual(call["timeout"], motion.REQUEST_TIMEOUT)
        self.assertEqual(header(call, "Authorization"), f"Bearer {WS_KEY}")
        self.assertEqual(header(call, "Content-Type"), "application/json")
        self.assertEqual(self.json_body(call), {
            "prompt": PROMPT,
            "duration": 5,
            "resolution": "720p",
            "generate_audio": False,
        })
        self.assertNotIn(WS_KEY, (call["data"] or b"").decode("utf-8"))

    def test_image_to_video_uses_the_image_endpoint_and_public_url(self):
        self.arrange_ws()
        motion.generate(WS_RUN, prompt=PROMPT, image_asset_id=IMAGE_ID,
                        image_url=IMAGE_URL)
        call = self.call_for("/image-to-video")
        self.assertEqual(call["url"],
                         "https://api.wavespeed.ai/api/v3/bytedance/seedance-2.5/image-to-video")
        self.assertEqual(self.json_body(call)["image"], IMAGE_URL)
        blob = (call["data"] or b"").decode("utf-8")
        self.assertNotIn(IMAGE_NAME, blob)

    def test_task_id_is_read_from_the_documented_envelope(self):
        self.queue_ws_submit(task_id="pred_alt_9")
        self.queue_ws_poll("completed")
        self.queue_download(url=WS_VIDEO_URL)
        motion.generate(WS_RUN, prompt=PROMPT)
        self.assertIn("/predictions/pred_alt_9/result",
                      self.call_for("/predictions/pred_alt_9/result")["url"])

    def test_submit_envelope_error_is_typed(self):
        self.queue_json({"code": 400, "message": "invalid parameters", "data": None})
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(WS_RUN, prompt=PROMPT)
        message = str(ctx.exception)
        self.assertIn("code 400", message)
        self.assertIn("invalid parameters", message)
        self.assertNotIn(WS_KEY, message)

    def test_submit_without_an_id_is_a_request_error(self):
        self.queue_json({"code": 200, "message": "success",
                         "data": {"status": "created"}})
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(WS_RUN, prompt=PROMPT)
        self.assertIn("no usable task id", str(ctx.exception))

    def test_foreign_redirect_is_refused_before_the_body_is_read(self):
        redirect = FakeResponse(
            json.dumps({"code": 200, "data": {"id": "x"}}).encode(),
            final_url="https://evil.example/predict",
        )
        self.urlopen.responses.append(redirect)
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(WS_RUN, prompt=PROMPT)
        self.assertIn("redirected off the provider host", str(ctx.exception))
        self.assertEqual(redirect.reads, 0)


# =========================================================================== wavespeed poll
class WavespeedPollTests(_Base):
    def test_polls_created_processing_then_completed(self):
        self.arrange_ws(statuses=("created", "processing", "completed"))
        result = motion.generate(WS_RUN, prompt=PROMPT)
        self.assertEqual(len(self.calls_for("/predictions/")), 3)
        self.assertEqual(self.sleeps, [5.0, 5.0])
        self.assertTrue(result["file"].startswith("motion_seedance_wavespeed_"))

    def test_failure_statuses_are_terminal_and_carry_the_reason(self):
        for status in ("failed", "cancelled", "timeout", "deleted"):
            with self.subTest(status=status):
                self.setUp()
                self.queue_ws_submit()
                self.queue_ws_poll(status, extra={"error": f"{status} by provider"})
                with self.assertRaises(motion.MotionRequestError) as ctx:
                    motion.generate(WS_RUN, prompt=PROMPT)
                message = str(ctx.exception)
                self.assertIn("generation failed", message)
                self.assertIn(f"{status} by provider", message)
                self.assertEqual(self.sleeps, [])

    def test_unknown_status_keeps_polling_per_the_documented_contract(self):
        self.queue_ws_submit()
        self.queue_ws_poll("queued")
        self.queue_ws_poll("completed")
        self.queue_download(url=WS_VIDEO_URL)
        result = motion.generate(WS_RUN, prompt=PROMPT)
        self.assertEqual(len(self.calls_for("/predictions/")), 2)
        self.assertEqual(self.sleeps, [5.0])
        self.assertEqual(result["file"], self.output_name(WS_RUN))

    def test_unknown_status_stops_at_the_deadline(self):
        self.queue_ws_submit()
        self.queue_ws_poll("queued")
        clock = iter([0.0, 0.0, 0.0, 901.0])
        with mock.patch.object(motion, "_clock", lambda: next(clock, 901.0)):
            with self.assertRaises(motion.MotionRequestError) as ctx:
                motion.generate(WS_RUN, prompt=PROMPT)
        self.assertIn("900 s", str(ctx.exception))

    def test_missing_status_is_a_shape_error(self):
        self.queue_ws_submit()
        self.queue_json({"code": 200, "message": "success",
                         "data": {"id": WS_TASK_ID}})
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(WS_RUN, prompt=PROMPT)
        self.assertIn("no usable status", str(ctx.exception))

    def test_poll_envelope_error_is_typed(self):
        self.queue_ws_submit()
        self.queue_json({"code": 500, "message": "server error", "data": None})
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(WS_RUN, prompt=PROMPT)
        self.assertIn("code 500", str(ctx.exception))


# =========================================================================== download
class DownloadTests(_Base):
    def test_download_sends_no_api_key_and_writes_the_video(self):
        self.arrange_kie()
        result = motion.generate(KIE_RUN, prompt=PROMPT)
        download = self.calls_for(KIE_VIDEO_URL)[0]
        self.assertEqual(download["method"], "GET")
        self.assertIsNone(header(download, "Authorization"))
        self.assertIn("video/", header(download, "Accept") or "")
        self.assertEqual(download["timeout"], motion.DOWNLOAD_TIMEOUT)
        self.assertEqual(pathlib.Path(self.media, result["file"]).read_bytes(), VIDEO)
        self.assertEqual(result["file"], self.output_name(KIE_RUN))

    def test_content_type_selects_the_extension(self):
        for content_type, extension in (("video/webm", ".webm"), ("video/quicktime", ".mov"),
                                        ("video/mp4", ".mp4")):
            with self.subTest(content_type=content_type):
                self.setUp()
                self.arrange_ws(content_type=content_type)
                result = motion.generate(WS_RUN, prompt=PROMPT)
                self.assertTrue(result["file"].endswith(extension), result["file"])

    def test_unknown_content_type_falls_back_to_the_url_suffix(self):
        self.arrange_ws(video_url="https://cdn.wavespeed.ai/v/abc.webm",
                        content_type=None)
        result = motion.generate(WS_RUN, prompt=PROMPT)
        self.assertTrue(result["file"].endswith(".webm"), result["file"])

    def test_unknown_type_and_suffix_default_to_mp4(self):
        self.arrange_ws(video_url="https://cdn.wavespeed.ai/result", content_type=None)
        result = motion.generate(WS_RUN, prompt=PROMPT)
        self.assertTrue(result["file"].endswith(".mp4"), result["file"])

    def test_download_redirect_off_the_host_is_refused_before_the_body(self):
        self.queue_kie_submit()
        self.queue_kie_poll("success")
        redirect = FakeResponse(VIDEO, final_url="https://evil.example/video.mp4",
                                content_type="video/mp4", url=KIE_VIDEO_URL)
        self.urlopen.responses.append(redirect)
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertIn("redirected off the provider host", str(ctx.exception))
        self.assertEqual(redirect.reads, 0)
        self.assertFalse(any(name.startswith("motion_") for name in self.media_files()))

    def test_oversized_download_is_refused(self):
        self.arrange_kie()
        with mock.patch.object(motion, "MAX_OUTPUT_BYTES", 8):
            with self.assertRaises(motion.MotionRequestError) as ctx:
                motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertIn("byte cap", str(ctx.exception))
        self.assertFalse(any(name.startswith("motion_") for name in self.media_files()))

    def test_empty_download_is_a_request_error(self):
        self.arrange_kie(video=b"")
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertIn("empty body", str(ctx.exception))

    def test_download_http_error_is_a_typed_failure(self):
        self.queue_kie_submit()
        self.queue_kie_poll("success")
        self.urlopen.responses.append(FakeResponse(b"", status=404))
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertIn("HTTP 404", str(ctx.exception))

    def test_kling_result_url_from_resultjson_and_fallbacks(self):
        cases = (
            ({"resultJson": json.dumps({"resultUrls": [KIE_VIDEO_URL]})}, KIE_VIDEO_URL),
            ({"response": {"resultUrls": [KIE_VIDEO_URL]}}, KIE_VIDEO_URL),
            ({"resultJson": json.dumps({"resultUrls": KIE_VIDEO_URL})}, KIE_VIDEO_URL),
            ({"url": KIE_VIDEO_URL}, KIE_VIDEO_URL),
            ({"video_url": KIE_VIDEO_URL}, KIE_VIDEO_URL),
            ({"result": {"download_url": KIE_VIDEO_URL}}, KIE_VIDEO_URL),
        )
        for payload, expected in cases:
            with self.subTest(payload=payload):
                self.assertEqual(motion._kling_result_url(payload), expected)

    def test_kling_result_url_refusals(self):
        for payload in (
            {},
            {"resultJson": json.dumps({"resultUrls": []})},
            {"resultJson": "not json"},
            {"url": "ftp://example.com/x.mp4"},
            {"url": "https://user:pass@example.com/x.mp4"},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(motion.MotionRequestError):
                    motion._kling_result_url(payload)

    def test_wavespeed_result_url_from_outputs_and_fallbacks(self):
        cases = (
            ({"outputs": [WS_VIDEO_URL]}, WS_VIDEO_URL),
            ({"outputs": WS_VIDEO_URL}, WS_VIDEO_URL),
            ({"output": {"outputs": [WS_VIDEO_URL]}}, WS_VIDEO_URL),
            ({"output": {"url": WS_VIDEO_URL}}, WS_VIDEO_URL),
            ({"download_url": WS_VIDEO_URL}, WS_VIDEO_URL),
        )
        for payload, expected in cases:
            with self.subTest(payload=payload):
                self.assertEqual(motion._seedance_result_url(payload), expected)

    def test_wavespeed_result_url_refusals(self):
        for payload in ({}, {"outputs": []}, {"outputs": "ftp://example.com/x.mp4"}):
            with self.subTest(payload=payload):
                with self.assertRaises(motion.MotionRequestError):
                    motion._seedance_result_url(payload)


# =========================================================================== success
class SuccessTests(_Base):
    def test_full_kling_run_records_asset_provenance_and_usage(self):
        self.arrange_kie()
        result = motion.generate(KIE_RUN, prompt=PROMPT)

        self.assertEqual(set(result), RETURN_KEYS)
        self.assertEqual(result["provider"], KIE_RUN)
        self.assertEqual(result["model"], motion.KLING_MODEL)
        self.assertEqual(result["mode"], "text_to_video")
        self.assertEqual(result["prompt"], PROMPT)
        self.assertIsNone(result["image_asset_id"])
        self.assertIsNone(result["image_url_host"])
        self.assertEqual(result["seconds"], SECONDS)
        self.assertEqual(result["resolution"], RESOLUTION)
        self.assertEqual(result["licence"], "lab-owned")
        self.assertFalse(result["reused"])
        self.assertIs(result["provisional"], True)
        self.assertIsInstance(result["elapsed_seconds"], float)
        self.assertRegex(result["file"], r"^motion_kling_kie_[0-9a-f]{16}\.mp4$")
        self.assertEqual(result["url"], f"/media/{result['file']}")
        self.assertEqual(result["cost_estimate_minor"], 38)
        self.assertIn("estimate only", result["cost_estimate_note"])

        written = pathlib.Path(self.media, result["file"])
        self.assertTrue(written.is_file())
        self.assertEqual(written.read_bytes(), VIDEO)

        row = self.fake.inserted[-1]
        self.assertIsNone(row["brand_id"])  # text-to-video has no source asset
        self.assertEqual(row["prompt"], PROMPT)
        self.assertEqual(row["file"], result["file"])

        recorded = self.fake.assets[result["asset_id"]]
        self.assertEqual(recorded["model"], motion.KLING_MODEL)
        self.assertEqual(recorded["licence"], "lab-owned")
        self.assertEqual(recorded["prompt_sha256"], provenance.prompt_sha256(PROMPT))
        self.assertIsNone(recorded["source_url"])

        self.assertEqual(len(self.fake.usage), 1)
        usage = self.fake.usage[0]
        self.assertEqual(usage["workspace_id"], WORKSPACE)
        self.assertEqual(usage["kind"], "other")
        self.assertEqual(usage["unit"], "second")
        self.assertEqual(usage["quantity"], SECONDS)
        self.assertEqual(usage["reserved_minor"], 38)
        self.assertEqual(usage["settled_minor"], 0)
        self.assertEqual(usage["provider"], "kling_kie")
        self.assertEqual(usage["model"], motion.KLING_MODEL)

    def test_full_wavespeed_run_records_its_own_provider_and_model(self):
        self.arrange_ws()
        result = motion.generate(WS_RUN, prompt=PROMPT, resolution="1080p")
        self.assertEqual(result["provider"], "seedance_wavespeed")
        self.assertEqual(result["model"], motion.SEEDANCE_T2V_MODEL)
        self.assertEqual(result["cost_estimate_minor"], 450)
        self.assertEqual(result["file"], self.output_name(WS_RUN, resolution="1080p"))
        self.assertEqual(self.fake.usage[0]["provider"], "seedance_wavespeed")
        self.assertEqual(self.fake.usage[0]["model"], motion.SEEDANCE_T2V_MODEL)
        self.assertEqual(self.fake.usage[0]["reserved_minor"], 450)

    def test_image_to_video_run_keeps_the_asset_as_provenance_source(self):
        self.arrange_kie()
        result = motion.generate(KIE_RUN, prompt=PROMPT, image_asset_id=IMAGE_ID,
                                 image_url=IMAGE_URL)
        self.assertEqual(result["mode"], "image_to_video")
        self.assertEqual(result["image_asset_id"], IMAGE_ID)
        self.assertEqual(result["image_url_host"], "cdn.example.com")
        self.assertNotIn(IMAGE_URL, json.dumps(result))  # host only, never the signed URL
        self.assertEqual(self.fake.inserted[-1]["brand_id"], 1)
        self.assertEqual(self.fake.usage[0]["quantity"], SECONDS)

    def test_image_to_video_prompt_falls_back_to_the_deterministic_form(self):
        self.arrange_ws()
        result = motion.generate(WS_RUN, image_asset_id=IMAGE_ID, image_url=IMAGE_URL)
        self.assertEqual(result["prompt"], f"motion of asset {IMAGE_ID}")
        self.assertEqual(self.fake.inserted[-1]["prompt"], f"motion of asset {IMAGE_ID}")
        self.assertEqual(result["model"], motion.SEEDANCE_I2V_MODEL)

    def test_no_temp_or_part_file_is_left_behind(self):
        self.arrange_ws()
        motion.generate(WS_RUN, prompt=PROMPT)
        leftovers = [name for name in self.media_files() if name.endswith(".part")]
        self.assertEqual(leftovers, [])

    def test_db_failure_removes_the_freshly_written_video(self):
        def explode(sql, params):
            if normalise(sql).startswith("insert into asset("):
                raise RuntimeError("insert failed")

        self.fake.pre_execute = explode
        self.arrange_kie()
        with self.assertRaises(RuntimeError):
            motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertFalse(any(name.startswith("motion_") for name in self.media_files()))

    def test_failure_after_write_keeps_a_pre_existing_file(self):
        self.arrange_kie()
        first = motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertTrue(pathlib.Path(self.media, first["file"]).is_file())

        def explode(sql, params):
            if normalise(sql).startswith("insert into asset("):
                raise RuntimeError("insert failed")

        self.fake.pre_execute = explode
        self.arrange_kie()
        with self.assertRaises(RuntimeError):
            motion.generate(KIE_RUN, prompt=PROMPT, force=True)
        self.assertTrue(pathlib.Path(self.media, first["file"]).is_file())

    def test_no_usage_or_asset_row_is_written_before_the_download(self):
        self.queue_kie_submit()
        self.queue_kie_poll("success")
        self.queue_download(b"")
        with self.assertRaises(motion.MotionRequestError):
            motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertEqual(self.fake.inserted, [])
        self.assertEqual(self.fake.usage, [])

    def test_success_is_logged_without_the_api_keys(self):
        self.arrange_kie()
        with self.assertLogs("motion", level="INFO") as captured:
            motion.generate(KIE_RUN, prompt=PROMPT)
        text = "\n".join(captured.output)
        self.assertIn("motion_kling_kie_", text)
        self.assertNotIn(KIE_KEY, text)
        self.assertNotIn(WS_KEY, text)

    def test_string_asset_and_seconds_are_accepted(self):
        self.arrange_ws()
        result = motion.generate(WS_RUN, prompt=PROMPT, image_asset_id=str(IMAGE_ID),
                                 image_url=IMAGE_URL, seconds="6")
        self.assertEqual(result["image_asset_id"], IMAGE_ID)
        self.assertEqual(result["seconds"], 6)
        self.assertEqual(self.json_body(self.call_for("/image-to-video"))["duration"], 6)

    def test_local_still_validation_refuses_a_non_image(self):
        self.media_path().write_bytes(b"\x00" * 64)
        self.arrange_kie()
        with self.assertRaises(motion.MotionAssetError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT, image_asset_id=IMAGE_ID,
                            image_url=IMAGE_URL)
        self.assertIn("not a supported image", str(ctx.exception))
        self.assertEqual(self.urlopen.calls, [])

    def test_local_still_validation_refuses_missing_row_and_file(self):
        with self.assertRaises(motion.MotionAssetError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT, image_asset_id=999,
                            image_url=IMAGE_URL)
        self.assertIn("not found", str(ctx.exception))
        self.media_path().unlink()
        with self.assertRaises(motion.MotionAssetError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT, image_asset_id=IMAGE_ID,
                            image_url=IMAGE_URL)
        self.assertIn("missing from the media directory", str(ctx.exception))
        self.assertEqual(self.urlopen.calls, [])

    def test_local_still_validation_refuses_oversize(self):
        with mock.patch.object(motion, "MAX_IMAGE_BYTES", 8):
            with self.assertRaises(motion.MotionAssetError) as ctx:
                motion.generate(KIE_RUN, prompt=PROMPT, image_asset_id=IMAGE_ID,
                                image_url=IMAGE_URL)
        self.assertIn("cap is 8", str(ctx.exception))


# =========================================================================== idempotency
class IdempotencyTests(_Base):
    def test_existing_row_and_file_are_reused_without_network(self):
        name = self.output_name(KIE_RUN)
        self.fake.add_motion_row(asset_id=200, filename=name)
        pathlib.Path(self.media, name).write_bytes(VIDEO)
        result = motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertEqual(self.urlopen.calls, [])
        self.assertTrue(result["reused"])
        self.assertEqual(result["asset_id"], 200)
        self.assertEqual(result["file"], name)
        self.assertEqual(result["elapsed_seconds"], 0.0)
        self.assertEqual(result["request_hash"], self.hash_for(KIE_RUN))
        self.assertEqual(result["url"], f"/media/{name}")
        self.assertEqual(set(result), RETURN_KEYS)

    def test_reuse_requires_the_exact_request_hash_in_the_file_name(self):
        self.fake.add_motion_row(asset_id=201,
                                 filename=f"motion_kling_kie_{'0' * 16}.mp4")
        pathlib.Path(self.media, f"motion_kling_kie_{'0' * 16}.mp4").write_bytes(VIDEO)
        self.arrange_kie()
        result = motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertFalse(result["reused"])

    def test_reuse_requires_the_file_to_exist(self):
        self.fake.add_motion_row(asset_id=202, filename=self.output_name(KIE_RUN))
        self.arrange_kie()
        result = motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertFalse(result["reused"])

    def test_reuse_is_per_provider_model(self):
        self.fake.add_motion_row(asset_id=203, filename=self.output_name(KIE_RUN),
                                 model=motion.SEEDANCE_T2V_MODEL,
                                 prompt=PROMPT)
        self.arrange_kie()
        result = motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertFalse(result["reused"])

    def test_changed_request_fields_are_not_reused(self):
        self.fake.add_motion_row(asset_id=204, filename=self.output_name(KIE_RUN))
        pathlib.Path(self.media, self.output_name(KIE_RUN)).write_bytes(VIDEO)
        self.arrange_kie()
        for kwargs in ({"seconds": 6}, {"resolution": "1080p"},
                       {"prompt": "a different pan"}):
            with self.subTest(kwargs=kwargs):
                self.setUp()
                self.fake.add_motion_row(asset_id=205,
                                         filename=self.output_name(KIE_RUN))
                pathlib.Path(self.media,
                             self.output_name(KIE_RUN)).write_bytes(VIDEO)
                self.arrange_kie()
                result = motion.generate(KIE_RUN, **{"prompt": PROMPT, **kwargs})
                self.assertFalse(result["reused"])

    def test_force_runs_the_generation_again_and_adds_a_row(self):
        self.arrange_kie()
        first = motion.generate(KIE_RUN, prompt=PROMPT)
        self.arrange_kie()
        second = motion.generate(KIE_RUN, prompt=PROMPT, force=True)
        self.assertFalse(second["reused"])
        self.assertNotEqual(first["asset_id"], second["asset_id"])
        self.assertEqual(len(self.fake.inserted), 2)
        self.assertEqual(second["file"], first["file"])


# =========================================================================== SQL / safety
class SqlSafetyTests(_Base):
    def test_every_statement_is_parameterized(self):
        self.arrange_kie()
        motion.generate(KIE_RUN, prompt=PROMPT, image_asset_id=IMAGE_ID,
                        image_url=IMAGE_URL)
        statements = self.fake.statements()
        self.assertGreaterEqual(len(statements), 5)
        for call in statements:
            self.assertIn("%s", call["sql"], msg=call["sql"][:120])
            self.assertGreaterEqual(placeholders(call["raw_sql"]), len(call["params"]),
                                    msg=call["sql"][:120])

    def test_queries_pass_the_single_workspace_id(self):
        self.arrange_kie()
        motion.generate(KIE_RUN, prompt=PROMPT, image_asset_id=IMAGE_ID,
                        image_url=IMAGE_URL)
        for call in self.fake.calls:
            self.assertEqual(call["ws"], WORKSPACE)

    def test_no_ddl_is_ever_executed(self):
        self.arrange_kie()
        motion.generate(KIE_RUN, prompt=PROMPT)
        for call in self.fake.statements():
            for keyword in (" create ", " alter ", " drop ", "truncate"):
                self.assertNotIn(keyword, f" {call['sql']} ", msg=call["sql"][:120])

    def test_source_query_uses_a_bound_id(self):
        self.arrange_kie()
        motion.generate(KIE_RUN, prompt=PROMPT, image_asset_id=IMAGE_ID,
                        image_url=IMAGE_URL)
        source_calls = [
            call for call in self.fake.calls
            if call["sql"].startswith("select id, file, brand_id")
        ]
        self.assertEqual(len(source_calls), 1)
        self.assertEqual(source_calls[0]["params"], (IMAGE_ID,))

    def test_usage_entry_uses_the_allowed_vocabulary_and_estimate_columns(self):
        self.arrange_kie()
        motion.generate(KIE_RUN, prompt=PROMPT)
        params = self.fake.params_for("insert into usage_entry")
        self.assertEqual(len(params), 7)
        self.assertEqual(params[0], WORKSPACE)
        self.assertIn(params[1], ("llm", "image", "embedding", "render", "storage", "other"))
        self.assertIn(params[2], ("token", "image", "second", "request", "byte", "other"))
        self.assertEqual(params[3], SECONDS)
        self.assertEqual(params[4], 38)          # estimate in reserved_minor
        self.assertEqual(params[5], "kling_kie")
        self.assertEqual(params[6], motion.KLING_MODEL)
        sql = self.fake.sql_for("insert into usage_entry")
        self.assertIn("settled_minor", sql)
        self.assertIn("0, %s, %s", sql)          # settled_minor is a literal 0, not a param

    def test_no_tenant_or_publication_tables_are_written(self):
        self.arrange_kie()
        motion.generate(KIE_RUN, prompt=PROMPT)
        blob = " ".join(call["sql"] for call in self.fake.statements())
        for table in ("content_version", "publication", "approval", "jobs"):
            self.assertNotIn(f" {table}", blob)


# =========================================================================== error hygiene
class SafetyTests(_Base):
    def test_error_text_scrubs_both_keys_and_url_query_strings(self):
        self.urlopen.error = urllib.error.URLError(
            f"cannot reach {KIE_BASE}/createTask?api_key={KIE_KEY}&sig=SUPER "
            f"or {WS_BASE}/x?key={WS_KEY}"
        )
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        message = str(ctx.exception)
        self.assertNotIn(KIE_KEY, message)
        self.assertNotIn(WS_KEY, message)
        self.assertNotIn("SUPER", message)
        self.assertNotIn("api_key=", message)
        self.assertIn("api.kie.ai", message)

    def test_timeout_is_reported_as_a_timeout(self):
        self.urlopen.error = TimeoutError("timed out")
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertIn("timed out", str(ctx.exception))

    def test_http_error_carries_the_status(self):
        self.urlopen.error = urllib.error.HTTPError(
            f"{KIE_BASE}/api/v1/jobs/createTask", 429, "Too Many Requests", {}, None
        )
        with self.assertRaises(motion.MotionRequestError) as ctx:
            motion.generate(KIE_RUN, prompt=PROMPT)
        self.assertIn("HTTP 429", str(ctx.exception))
        self.assertNotIn(KIE_KEY, str(ctx.exception))

    def test_source_is_stdlib_only_and_has_no_shell_or_ddl(self):
        source = pathlib.Path(motion.__file__).read_text(encoding="utf-8")
        for token in ("import requests", "import httpx", "import subprocess",
                      "os.system", "shell=True", "sys.argv", "create table",
                      "alter table", "drop table"):
            self.assertNotIn(token, source, f"motion.py must not contain {token!r}")

    def test_no_network_call_happens_at_import_time(self):
        source = pathlib.Path(motion.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue  # bodies are only reached when called
            segment = ast.get_source_segment(source, node) or ""
            for token in ("urlopen(", "socket.", "requests.", "connect("):
                self.assertNotIn(token, segment, f"import-time call: {token!r}")

    def test_public_surface_is_complete(self):
        for name in ("generate", "describe", "MotionUnavailable", "MotionRequestError",
                     "MotionAssetError", "PROVIDERS", "KIE_API_KEY_ENV",
                     "WAVESPEED_API_KEY_ENV", "POLL_DEADLINE", "NOTE", "PROVISIONAL"):
            self.assertIn(name, motion.__all__)
        self.assertIn("first live call must be verified", motion.NOTE)
        self.assertIs(motion.PROVISIONAL, True)

    def test_provider_registry_is_untouched_and_not_imported(self):
        import providers

        before = [dict(row) for row in providers.describe()]
        motion.describe(KIE_RUN)
        motion.describe(WS_RUN)
        after = [dict(row) for row in providers.describe()]
        self.assertEqual(before, after)

        rows = {row["id"]: row for row in after}
        self.assertIn("kling_kie", rows)
        self.assertIn("seedance_wavespeed", rows)
        self.assertEqual(tuple(rows["kling_kie"]["env_required"]), ("KIE_API_KEY",))
        self.assertEqual(tuple(rows["seedance_wavespeed"]["env_required"]),
                         ("WAVESPEED_API_KEY",))
        self.assertEqual(rows["kling_kie"]["cost_hint"], "$0.0755/s (720p std, no audio)")
        self.assertEqual(rows["seedance_wavespeed"]["cost_hint"], "from $0.18/s (480p; 720p $0.36/s)")
        self.assertEqual(rows["kling_kie"]["job"], "video")
        self.assertEqual(rows["seedance_wavespeed"]["job"], "video")

        source = pathlib.Path(motion.__file__).read_text(encoding="utf-8")
        self.assertNotIn("import providers", source)
        self.assertNotIn("from providers", source)

    def test_no_secret_ever_appears_in_a_result_or_row(self):
        self.arrange_kie()
        result = motion.generate(KIE_RUN, prompt=PROMPT)
        blob = json.dumps(result)
        self.assertNotIn(KIE_KEY, blob)
        self.assertNotIn(WS_KEY, blob)
        for row in self.fake.inserted:
            self.assertNotIn(KIE_KEY, json.dumps(row))
        for entry in self.fake.usage:
            self.assertNotIn(KIE_KEY, json.dumps(entry))


class FalReplicateLanestest(unittest.TestCase):
    """fal_video / replicate_video: the parts that need no network (shape, state, result)."""

    def test_lanes_are_registered_with_their_wire_differences(self):
        fal = motion.PROVIDERS["fal_video"]
        rep = motion.PROVIDERS["replicate_video"]
        self.assertEqual(fal["api_key_env"], "FAL_KEY")
        self.assertEqual(fal["auth_scheme"], "key")          # fal: `Authorization: Key ...`
        self.assertEqual(fal["envelope"], "flat")            # no {code,data} wrapper
        self.assertTrue(fal["supports"]["text_to_video"])
        self.assertFalse(fal["supports"]["image_to_video"])  # deliberately text-to-video only
        self.assertEqual(rep["api_key_env"], "REPLICATE_API_TOKEN")
        self.assertEqual(rep["auth_scheme"], "bearer")
        self.assertEqual(rep["envelope"], "flat")
        self.assertFalse(rep["supports"]["image_to_video"])

    def test_model_id_honours_the_env_override(self):
        cfg = motion.PROVIDERS["fal_video"]
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(motion._model_id(cfg), cfg["model"])
        with mock.patch.dict(os.environ, {"FAL_MODEL": "fal-ai/other/model"}, clear=True):
            self.assertEqual(motion._model_id(cfg), "fal-ai/other/model")

    def test_flat_envelope_returns_the_body_itself(self):
        cfg = motion.PROVIDERS["replicate_video"]
        body = {"id": "abc", "status": "starting"}
        self.assertEqual(motion._envelope(cfg, body, "submit"), body)

    def test_fal_status_mapping(self):
        self.assertEqual(motion._fal_state({"status": "COMPLETED"})[0], "complete")
        self.assertEqual(motion._fal_state({"status": "IN_QUEUE"})[0], "pending")
        self.assertEqual(motion._fal_state({"status": "IN_PROGRESS"})[0], "pending")
        self.assertEqual(motion._fal_state({"status": "FAILED"})[0], "error")
        with self.assertRaises(motion.MotionRequestError):
            motion._fal_state({})

    def test_replicate_status_mapping(self):
        self.assertEqual(motion._replicate_state({"status": "succeeded"})[0], "complete")
        self.assertEqual(motion._replicate_state({"status": "processing"})[0], "pending")
        kind, _, detail = motion._replicate_state({"status": "failed", "error": "boom"})
        self.assertEqual(kind, "error")
        self.assertIn("boom", detail)
        with self.assertRaises(motion.MotionRequestError):
            motion._replicate_state({"status": ""})

    def test_flat_result_url_reads_nested_video_and_output(self):
        self.assertEqual(
            motion._flat_result_url("fal_video", {"video": {"url": "https://cdn/x.mp4"}}),
            "https://cdn/x.mp4",
        )
        self.assertEqual(
            motion._flat_result_url("replicate_video", {"output": ["https://cdn/y.mp4"]}),
            "https://cdn/y.mp4",
        )
        with self.assertRaises(motion.MotionRequestError):
            motion._flat_result_url("fal_video", {"status": "COMPLETED"})

    def test_text_only_lanes_refuse_an_image_submit(self):
        with self.assertRaises(motion.MotionAssetError):
            motion._fal_submit(motion.PROVIDERS["fal_video"], "https://q", "p",
                               "https://img/x.png", 5)
        with self.assertRaises(motion.MotionAssetError):
            motion._replicate_submit(motion.PROVIDERS["replicate_video"], "https://api", "p",
                                     "https://img/x.png", 5)


if __name__ == "__main__":
    unittest.main()
