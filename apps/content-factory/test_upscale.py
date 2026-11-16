"""Unit tests for upscale.py -- stdlib ``unittest`` only, fully hermetic.

Run from the app directory with::

    python -m unittest test_upscale -v

What is faked
-------------
* **psycopg** -- a stub module is registered before ``db`` is imported when the real driver is
  not installed (the host Python has none). ``upscale.query`` / ``upscale.tx`` are monkeypatched
  to an in-memory ``FakeDB``; no connection is opened. The real ``provenance.record_asset``
  runs against the fake cursor, so the provenance columns are exercised for real.
* **HTTP** -- ``urllib.request.urlopen`` is replaced by ``FakeUrlopen``: every request's URL,
  method, headers, body and timeout are inspected; responses are in-memory JSON. No network,
  no ComfyUI, no key.
* **MEDIA and /comfy-output** -- every test gets fresh temporary directories through
  ``MEDIA_DIR`` and ``COMFY_OUTPUT_DIR``; PNG fixtures are generated with ``zlib``+``struct``
  (no Pillow), and the test asserts the module reads their real IHDR dimensions.

Covers: fail-closed ``COMFY_URL`` handling, argument validation, the exact API-format graph and
its drift against the committed artifact, object_info model discovery plus default fallback,
the multipart upload to ``/upload/image`` (field, filename, mime, overwrite, subfolder join),
``/prompt`` submission and ``/history`` polling (deadline + error status), output extraction
and path-escape refusal, the copy into ``MEDIA`` with real dimensions, the asset + provenance
transaction, idempotent reuse and ``force``, cleanup on DB failure, the shared GPU lock,
parameterized SQL, no DDL, no ``usage_entry`` writes, and URL-scrubbed error text.
"""

from __future__ import annotations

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
            RuntimeError("test_upscale: a real connection must never be opened")
        )
        sys.modules.setdefault("psycopg", psycopg_stub)
        sys.modules.setdefault("psycopg.rows", rows_stub)


_stub_psycopg_if_missing()

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import upscale  # noqa: E402  (after the psycopg stub)
import provenance  # noqa: E402
from db import WS as WORKSPACE  # noqa: E402

COMFY_BASE = "http://comfyui:18188"
COMFY_PROMPT_ID = "9b2f6a4e-1c7d-4a8e-9f01-2ab3cd4e5f60"
MODEL = "RealESRGAN_x4plus.pth"
FALLBACK_MODEL = "4x-UltraSharp.safetensors"
ASSET_ID = 6
SOURCE_NAME = "cf_1_18322820.png"
PROMPT = f"upscale of asset {ASSET_ID}"
OUTPUT_COMFY_NAME = "upscale_6_00001_.png"
EXPECTED_FILE = f"upscale_{ASSET_ID}_4x.png"
WORKFLOW_PATH = APP_DIR.parents[1] / "compose" / "heavy" / "workflows" / "upscale-4x.json"


# --------------------------------------------------------------------------- fixtures
def make_png(width: int, height: int, rgb: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    """A genuinely valid RGB PNG (correct CRCs), so the module's sniffer and IHDR read are real."""
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


SOURCE_PNG = make_png(64, 48)
OUTPUT_PNG = make_png(256, 192)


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
    """Stand-in for ``http.client.HTTPResponse`` (the fields upscale.py reads)."""

    def __init__(self, body: bytes = b"", *, status: int = 200,
                 content_type: str | None = "application/json",
                 chunk_size: int | None = None,
                 read_error: BaseException | None = None):
        self.body = bytes(body)
        self.status = status
        self.headers: dict[str, str] = {}
        if content_type is not None:
            self.headers["Content-Type"] = content_type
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
        #: Raise ``error`` only at this zero-based call index (None = every call).
        self.error_call: int | None = None
        #: Set by the lock test; each call records whether the lock was held at that moment.
        self.lock = None
        self.lock_held: list[bool] = []

    def __call__(self, request, timeout=None, **kwargs):
        url = getattr(request, "full_url", str(request))
        self.lock_held.append(bool(self.lock is not None and getattr(self.lock, "depth", 0) > 0))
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


class RecordingLock:
    """Context-manager stand-in for ``upscale.COMFY_LOCK`` recording enter/exit and depth."""

    def __init__(self):
        self.depth = 0
        self.entries = 0
        self.exits = 0

    def __enter__(self):
        self.depth += 1
        self.entries += 1
        return self

    def __exit__(self, *exc_info):
        self.depth -= 1
        self.exits += 1
        return False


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
    """In-memory database covering exactly upscale.py's statements + provenance's UPDATE."""

    def __init__(self):
        self.workspace_id = WORKSPACE
        self.assets: dict[int, dict] = {}
        self.inserted: list[dict] = []
        self.calls: list[dict] = []
        self._next_id = 100
        self.fail_query = False
        self.fail_execute = False
        self.pre_execute = None

    # -- fixtures ----------------------------------------------------------
    def add_source(self, *, asset_id: int = ASSET_ID, filename: str = SOURCE_NAME,
                   brand_id: int | None = 1, prompt: str = "a scandinavian living room",
                   width: int | None = 64, height: int | None = 48,
                   model: str = "RealVisXL_V5.0_Lightning_fp16.safetensors") -> dict:
        row = {
            "id": asset_id,
            "file": filename,
            "brand_id": brand_id,
            "prompt": prompt,
            "width": width,
            "height": height,
            "model": model,
            "licence": "lab-owned",
            "status": "approved",
        }
        self.assets[asset_id] = row
        self._next_id = max(self._next_id, asset_id + 100)
        return row

    def add_upscale_row(self, *, asset_id: int = 200, filename: str = EXPECTED_FILE,
                        prompt: str = PROMPT, model: str = MODEL,
                        width: int | None = 256, height: int | None = 192) -> dict:
        row = {
            "id": asset_id,
            "file": filename,
            "brand_id": 1,
            "prompt": prompt,
            "width": width,
            "height": height,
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

    def tx_calls(self) -> list[dict]:
        return [call for call in self.calls if call["kind"] == "tx"]

    # -- SQL dispatch ------------------------------------------------------
    def dispatch(self, sql, params):
        query = normalise(sql)
        if query.startswith("select id, file, brand_id, prompt, width, height from asset"):
            asset_id = int(params[0])
            row = self.assets.get(asset_id)
            return ([dict(row)] if row else []), (1 if row else 0)
        if query.startswith("select id, file, width, height from asset"):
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
        raise AssertionError(f"FakeDB: unexpected SQL: {query[:160]}")

    def _insert_asset(self, params):
        brand_id, prompt, filename, width, height, steps = params
        asset_id = self._next_id
        self._next_id += 1
        row = {
            "id": asset_id,
            "brand_id": brand_id,
            "prompt": prompt,
            "file": filename,
            "width": width,
            "height": height,
            "steps": steps,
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


# --------------------------------------------------------------------------- base case
class _Base(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDB()
        self.fake.add_source()
        self.urlopen = FakeUrlopen()
        self.media = tempfile.mkdtemp(prefix="upscale-test-")
        self.addCleanup(shutil.rmtree, self.media, True)
        (pathlib.Path(self.media) / SOURCE_NAME).write_bytes(SOURCE_PNG)
        self.output_root = tempfile.mkdtemp(prefix="comfy-output-")
        self.addCleanup(shutil.rmtree, self.output_root, True)

        self.patchers = [
            mock.patch.dict(
                os.environ,
                {
                    "MEDIA_DIR": self.media,
                    "MEDIA": "",
                    "COMFY_URL": COMFY_BASE,
                    "COMFY_OUTPUT_DIR": self.output_root,
                    "UPSCALE_MODEL": "",
                },
            ),
            mock.patch.object(upscale, "query", self.fake.query),
            mock.patch.object(upscale, "tx", self.fake.tx),
            mock.patch.object(upscale.urllib.request, "urlopen", self.urlopen),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    # -- helpers -----------------------------------------------------------
    def media_files(self) -> list[str]:
        return sorted(path.name for path in pathlib.Path(self.media).iterdir())

    def media_path(self) -> pathlib.Path:
        return pathlib.Path(self.media) / SOURCE_NAME

    def output_path(self, filename: str = OUTPUT_COMFY_NAME, subfolder: str = "upscale",
                    data: bytes = OUTPUT_PNG) -> pathlib.Path:
        """Create the file ComfyUI would have written under its output mount."""
        directory = pathlib.Path(self.output_root)
        if subfolder:
            directory = directory / subfolder
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / filename
        path.write_bytes(data)
        return path

    def queue_json(self, payload, status: int = 200) -> FakeResponse:
        response = FakeResponse(json.dumps(payload).encode("utf-8"), status=status)
        self.urlopen.responses.append(response)
        return response

    def queue_object_info(self, models: list[str] | None = None,
                          entry: list | None = None) -> FakeResponse:
        options = [MODEL] if models is None else models
        model_name = entry if entry is not None else ["COMBO", {"multiselect": False,
                                                                "options": options}]
        return self.queue_json(
            {"UpscaleModelLoader": {"input": {"required": {"model_name": model_name}}}}
        )

    def queue_upload(self, name: str = f"cf_upscale_{ASSET_ID}.png",
                     subfolder: str = "") -> FakeResponse:
        return self.queue_json({"name": name, "subfolder": subfolder, "type": "input"})

    def queue_prompt(self, prompt_id: str = COMFY_PROMPT_ID) -> FakeResponse:
        return self.queue_json({"prompt_id": prompt_id, "number": 1, "node_errors": {}})

    def success_entry(self, filename: str = OUTPUT_COMFY_NAME, subfolder: str = "upscale",
                      status: str = "success", completed: bool = True) -> dict:
        return {
            "status": {"status_str": status, "completed": completed},
            "outputs": {"save_image": {"images": [
                {"filename": filename, "subfolder": subfolder, "type": "output"}
            ]}},
        }

    def queue_history(self, entry: dict | None = None, *, payload=None) -> FakeResponse:
        if payload is not None:
            body = payload
        else:
            body = {COMFY_PROMPT_ID: entry} if entry is not None else {}
        return self.queue_json(body)

    def arrange_success(self, *, models: list[str] | None = None,
                        filename: str = OUTPUT_COMFY_NAME, subfolder: str = "upscale",
                        data: bytes = OUTPUT_PNG) -> pathlib.Path:
        """Queue the four responses of one full run and create its ComfyUI output file."""
        source = self.output_path(filename, subfolder, data)
        self.queue_object_info(models)
        self.queue_upload(f"cf_upscale_{ASSET_ID}.png", subfolder="")
        self.queue_prompt()
        self.queue_history(self.success_entry(filename, subfolder))
        return source

    def json_body(self, call: dict) -> dict:
        return json.loads((call["data"] or b"{}").decode("utf-8"))

    def call_for(self, suffix: str) -> dict:
        for call in self.urlopen.calls:
            if suffix in call["url"]:
                return call
        raise AssertionError(f"no request to {suffix}; calls: {self.urlopen.paths()}")


# =========================================================================== availability
def _without(*names: str) -> dict:
    """A copy of the environment with ``names`` removed (used with clear=True patches)."""
    env = dict(os.environ)
    for name in names:
        env.pop(name, None)
    return env


class AvailabilityTests(unittest.TestCase):
    def test_available_requires_a_non_blank_comfy_url(self):
        for value in ("", "   "):
            with mock.patch.dict(os.environ, {"COMFY_URL": value}):
                self.assertFalse(upscale.available(), msg=repr(value))
        with mock.patch.dict(os.environ, _without("COMFY_URL"), clear=True):
            self.assertFalse(upscale.available())
        with mock.patch.dict(os.environ, {"COMFY_URL": COMFY_BASE}):
            self.assertTrue(upscale.available())

    def test_comfy_url_strips_trailing_slashes(self):
        with mock.patch.dict(os.environ, {"COMFY_URL": "  http://comfyui:18188//  "}):
            self.assertEqual(upscale.comfy_url(), COMFY_BASE)

    def test_unset_comfy_url_fails_closed_naming_the_env_var(self):
        with mock.patch.dict(os.environ, {"COMFY_URL": ""}):
            with self.assertRaises(upscale.UpscaleUnavailable) as ctx:
                upscale.comfy_url()
        self.assertEqual(ctx.exception.env_names, ("COMFY_URL",))
        self.assertIn("COMFY_URL", str(ctx.exception))

    def test_malformed_comfy_url_is_a_request_error_naming_the_env_var(self):
        for bad in ("comfyui:18188", "http://", "ftp://comfyui:18188"):
            with mock.patch.dict(os.environ, {"COMFY_URL": bad}):
                with self.assertRaises(upscale.UpscaleRequestError, msg=bad) as ctx:
                    upscale.comfy_url()
            self.assertIn("COMFY_URL", str(ctx.exception))
            self.assertNotIn(bad, str(ctx.exception))

    def test_configured_model_reads_the_env_and_defaults(self):
        with mock.patch.dict(os.environ, {"UPSCALE_MODEL": ""}):
            self.assertEqual(upscale.configured_model(), upscale.DEFAULT_MODEL)
        with mock.patch.dict(os.environ, {"UPSCALE_MODEL": " 4x-UltraSharp.safetensors "}):
            self.assertEqual(upscale.configured_model(), FALLBACK_MODEL)

    def test_upscale_asset_fails_closed_before_any_db_or_network_call(self):
        with mock.patch.dict(os.environ, {"COMFY_URL": ""}):
            with mock.patch.object(upscale, "query",
                                   side_effect=AssertionError("db must not be touched")):
                with mock.patch.object(upscale.urllib.request, "urlopen",
                                       side_effect=AssertionError("network must not be touched")):
                    with self.assertRaises(upscale.UpscaleUnavailable):
                        upscale.upscale_asset(ASSET_ID)


# =========================================================================== validation
class ValidationTests(unittest.TestCase):
    def test_asset_id_accepts_positive_ints_and_digits_only(self):
        self.assertEqual(upscale._asset_id_value(6), 6)
        self.assertEqual(upscale._asset_id_value(" 42 "), 42)

    def test_asset_id_rejects_everything_else(self):
        for bad in (0, -1, True, False, 1.5, None, "abc", "", "0", "-3"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                upscale._asset_id_value(bad)

    def test_model_name_accepts_the_deployed_checkpoints(self):
        for name in (MODEL, FALLBACK_MODEL, "4x_foolhardy.pth", "ESRGAN-4x.pt"):
            self.assertEqual(upscale._model_value(name), name)
        self.assertEqual(upscale._model_value(f"  {MODEL}  "), MODEL)

    def test_model_name_rejects_unsafe_or_unknown_suffixes(self):
        for bad in ("", "   ", None, 7, "sub/dir.pth", "..\\escape.pth", "model.exe",
                    "mod el.pth", "a" * 200 + ".pth"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                upscale._model_value(bad)

    def test_asset_error_is_a_value_error_for_route_mapping(self):
        self.assertTrue(issubclass(upscale.UpscaleAssetError, ValueError))
        self.assertTrue(issubclass(upscale.UpscaleAssetError, upscale.UpscaleError))
        self.assertFalse(issubclass(upscale.UpscaleRequestError, ValueError))

    def test_safe_relative_parts_rejects_escapes(self):
        self.assertEqual(upscale._safe_relative_parts("a/b.png", "x"), ["a", "b.png"])
        self.assertEqual(upscale._safe_relative_parts("", "x"), [])
        for bad in ("/abs.png", "../up.png", "a/../../b.png", ".."):
            with self.assertRaises(upscale.UpscaleRequestError, msg=bad):
                upscale._safe_relative_parts(bad, "x")

    def test_resolve_media_refuses_traversal_and_missing_files(self):
        with tempfile.TemporaryDirectory() as root:
            (pathlib.Path(root) / "ok.png").write_bytes(SOURCE_PNG)
            with mock.patch.dict(os.environ, {"MEDIA_DIR": root}):
                self.assertEqual(upscale._resolve_media("ok.png"),
                                 (pathlib.Path(root) / "ok.png").resolve())
                self.assertIsNone(upscale._resolve_media("../ok.png"))
                self.assertIsNone(upscale._resolve_media("/etc/passwd"))
                self.assertIsNone(upscale._resolve_media("missing.png"))


# =========================================================================== describe
class DescribeTests(unittest.TestCase):
    def test_describe_reports_the_lane_without_values(self):
        with mock.patch.dict(os.environ, {"COMFY_URL": COMFY_BASE, "UPSCALE_MODEL": ""}):
            info = upscale.describe()
        self.assertTrue(info["configured"])
        self.assertEqual(info["provider"], "real-esrgan")
        self.assertEqual(info["job"], "upscale")
        self.assertEqual(info["env_required"], ["COMFY_URL"])
        self.assertIn("UPSCALE_MODEL", info["optional_env"])
        self.assertEqual(info["endpoint"], f"{COMFY_BASE}/prompt")
        self.assertEqual(info["upload_endpoint"], f"{COMFY_BASE}/upload/image")
        self.assertEqual(info["model"], MODEL)
        self.assertEqual(info["scale"], 4)
        self.assertEqual(info["licence"], "lab-owned")
        self.assertEqual(info["poll_deadline"], 300.0)
        self.assertEqual(info["output_dir"], str(upscale.comfy_output_dir()))

    def test_describe_is_unconfigured_without_comfy_url(self):
        with mock.patch.dict(os.environ, {"COMFY_URL": ""}):
            info = upscale.describe()
        self.assertFalse(info["configured"])
        self.assertIsNone(info["endpoint"])
        self.assertIsNone(info["upload_endpoint"])
        self.assertIsNone(info["output_dir"])
        self.assertIn("COMFY_URL", info["notes"])

    def test_describe_never_exposes_url_credentials(self):
        with mock.patch.dict(os.environ, {"COMFY_URL": "http://user:s3cret@comfyui:18188/?k=v"}):
            info = upscale.describe()
        blob = json.dumps(info)
        self.assertNotIn("s3cret", blob)
        self.assertNotIn("user:", blob)
        self.assertEqual(info["endpoint"], f"{COMFY_BASE}/prompt")


# =========================================================================== source image
class SourceImageTests(_Base):
    def test_missing_asset_row_is_an_asset_error(self):
        del self.fake.assets[ASSET_ID]
        with self.assertRaises(upscale.UpscaleAssetError) as ctx:
            upscale.upscale_asset(ASSET_ID)
        self.assertIn("not found", str(ctx.exception))
        self.assertEqual(self.urlopen.calls, [])

    def test_source_row_without_a_file_is_an_asset_error(self):
        self.fake.assets[ASSET_ID]["file"] = ""
        with self.assertRaises(upscale.UpscaleAssetError):
            upscale.upscale_asset(ASSET_ID)

    def test_source_file_missing_from_media_is_an_asset_error(self):
        pathlib.Path(self.media, SOURCE_NAME).unlink()
        with self.assertRaises(upscale.UpscaleAssetError) as ctx:
            upscale.upscale_asset(ASSET_ID)
        self.assertIn("missing from the media directory", str(ctx.exception))

    def test_source_file_with_traversal_is_refused(self):
        self.fake.assets[ASSET_ID]["file"] = "../escape.png"
        with self.assertRaises(upscale.UpscaleAssetError):
            upscale.upscale_asset(ASSET_ID)

    def test_non_image_file_is_refused(self):
        pathlib.Path(self.media, SOURCE_NAME).write_text("not an image at all")
        with self.assertRaises(upscale.UpscaleAssetError) as ctx:
            upscale.upscale_asset(ASSET_ID)
        self.assertIn("not a supported image", str(ctx.exception))
        self.assertEqual(self.urlopen.calls, [])

    def test_empty_file_is_refused(self):
        pathlib.Path(self.media, SOURCE_NAME).write_bytes(b"")
        with self.assertRaises(upscale.UpscaleAssetError) as ctx:
            upscale.upscale_asset(ASSET_ID)
        self.assertIn("empty", str(ctx.exception))

    def test_oversized_source_is_refused(self):
        with mock.patch.object(upscale, "MAX_IMAGE_BYTES", 16):
            with self.assertRaises(upscale.UpscaleAssetError) as ctx:
                upscale.upscale_asset(ASSET_ID)
        self.assertIn("cap is 16", str(ctx.exception))

    def test_magic_bytes_decide_not_the_file_name(self):
        disguised = pathlib.Path(self.media, "disguised.dat")
        disguised.write_bytes(SOURCE_PNG)
        self.fake.assets[ASSET_ID]["file"] = "disguised.dat"
        self.arrange_success()
        result = upscale.upscale_asset(ASSET_ID)
        upload = self.call_for("/upload/image")
        self.assertIn(b'filename="cf_upscale_6.png"', upload["data"])
        self.assertIn("Content-Type: image/png", upload["data"].decode("latin-1"))
        self.assertEqual(result["file"], EXPECTED_FILE)

    def test_nested_media_path_is_allowed_but_escape_is_not(self):
        nested = pathlib.Path(self.media, "renders")
        nested.mkdir()
        (nested / "frame.png").write_bytes(SOURCE_PNG)
        self.fake.assets[ASSET_ID]["file"] = "renders/frame.png"
        self.arrange_success()
        self.assertEqual(upscale.upscale_asset(ASSET_ID)["file"], EXPECTED_FILE)


# =========================================================================== workflow
class WorkflowTests(unittest.TestCase):
    def test_workflow_overrides_only_the_three_inputs(self):
        workflow = upscale.build_workflow("cf_upscale_6.png", MODEL, "upscale/upscale_6")
        self.assertEqual(workflow["load_image"]["class_type"], "LoadImage")
        self.assertEqual(workflow["load_image"]["inputs"]["image"], "cf_upscale_6.png")
        self.assertEqual(workflow["upscale_model"]["class_type"], "UpscaleModelLoader")
        self.assertEqual(workflow["upscale_model"]["inputs"]["model_name"], MODEL)
        self.assertEqual(workflow["upscale"]["class_type"], "ImageUpscaleWithModel")
        self.assertEqual(workflow["upscale"]["inputs"],
                         {"upscale_model": ["upscale_model", 0], "image": ["load_image", 0]})
        self.assertEqual(workflow["save_image"]["class_type"], "SaveImage")
        self.assertEqual(workflow["save_image"]["inputs"],
                         {"images": ["upscale", 0], "filename_prefix": "upscale/upscale_6"})

    def test_workflow_template_is_not_mutated(self):
        before = json.dumps(upscale.COMFY_WORKFLOW, sort_keys=True)
        upscale.build_workflow("one.png", MODEL, "upscale/a")
        upscale.build_workflow("two.png", FALLBACK_MODEL, "upscale/b")
        self.assertEqual(json.dumps(upscale.COMFY_WORKFLOW, sort_keys=True), before)

    def test_workflow_is_deterministic_and_seed_free(self):
        first = upscale.build_workflow("x.png", MODEL, "upscale/x")
        second = upscale.build_workflow("x.png", MODEL, "upscale/x")
        self.assertEqual(first, second)
        self.assertNotIn("seed", json.dumps(first).lower())

    def test_output_prefix_is_unique_and_traceable(self):
        prefixes = {upscale.output_prefix(ASSET_ID) for _ in range(200)}
        self.assertEqual(len(prefixes), 200)  # no collision across 200 requests
        for prefix in prefixes:
            self.assertRegex(prefix, rf"^upscale/upscale_{ASSET_ID}_[0-9a-f]{{10}}$")
        with self.assertRaises(ValueError):
            upscale.output_prefix(0)

    @unittest.skipUnless(WORKFLOW_PATH.is_file(), "workflow artifact not in this checkout")
    def test_committed_artifact_matches_the_inlined_template(self):
        artifact = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
        self.assertEqual(artifact, upscale.COMFY_WORKFLOW)


# =========================================================================== object_info
class ObjectInfoTests(_Base):
    def test_installed_models_parses_the_0_3_77_combo_shape(self):
        self.queue_object_info([MODEL, FALLBACK_MODEL])
        self.assertEqual(upscale._installed_models(COMFY_BASE), [MODEL, FALLBACK_MODEL])
        self.assertEqual(self.urlopen.paths(), [f"{COMFY_BASE}/object_info/UpscaleModelLoader"])

    def test_installed_models_parses_the_legacy_list_shape(self):
        self.queue_object_info(entry=[[MODEL, FALLBACK_MODEL], {"multiselect": False}])
        self.assertEqual(upscale._installed_models(COMFY_BASE), [MODEL, FALLBACK_MODEL])

    def test_unknown_object_info_shape_means_no_list(self):
        self.queue_json({"UpscaleModelLoader": {"input": {"required": {"model_name": ["COMBO"]}}}})
        self.assertEqual(upscale._installed_models(COMFY_BASE), [])
        self.queue_json({"UpscaleModelLoader": {"input": {}}})
        self.assertEqual(upscale._installed_models(COMFY_BASE), [])
        self.queue_json(["not", "an", "object"])
        self.assertEqual(upscale._installed_models(COMFY_BASE), [])

    def test_empty_options_are_an_empty_list(self):
        self.queue_object_info([])
        self.assertEqual(upscale._installed_models(COMFY_BASE), [])

    def test_object_info_http_error_is_a_request_error(self):
        self.urlopen.responses.append(FakeResponse(b"{}", status=500))
        with self.assertRaises(upscale.UpscaleRequestError) as ctx:
            upscale._installed_models(COMFY_BASE)
        self.assertIn("HTTP 500", str(ctx.exception))

    def test_object_info_network_error_is_a_request_error(self):
        self.urlopen.error = urllib.error.URLError("connection refused")
        with self.assertRaises(upscale.UpscaleRequestError) as ctx:
            upscale._installed_models(COMFY_BASE)
        self.assertIn("object_info", str(ctx.exception))


# =========================================================================== model choice
class ModelSelectionTests(_Base):
    def test_explicit_installed_model_is_used(self):
        self.assertEqual(upscale._select_model(MODEL, [FALLBACK_MODEL, MODEL]), MODEL)

    def test_explicit_missing_model_is_refused_and_lists_what_exists(self):
        with self.assertRaises(upscale.UpscaleAssetError) as ctx:
            upscale._select_model(MODEL, [FALLBACK_MODEL])
        self.assertIn(FALLBACK_MODEL, str(ctx.exception))
        self.assertIn(MODEL, str(ctx.exception))

    def test_default_falls_back_to_an_installed_checkpoint(self):
        with mock.patch.dict(os.environ, {"UPSCALE_MODEL": ""}):
            self.assertEqual(upscale._select_model(None, [FALLBACK_MODEL]), FALLBACK_MODEL)

    def test_default_is_trusted_when_comfy_reports_no_list(self):
        with mock.patch.dict(os.environ, {"UPSCALE_MODEL": ""}):
            self.assertEqual(upscale._select_model(None, []), MODEL)
            self.assertEqual(upscale._select_model("Custom.pth", []), "Custom.pth")

    def test_env_model_is_the_default_candidate(self):
        with mock.patch.dict(os.environ, {"UPSCALE_MODEL": FALLBACK_MODEL}):
            self.assertEqual(upscale._select_model(None, [MODEL, FALLBACK_MODEL]),
                             FALLBACK_MODEL)

    def test_fallback_model_is_used_in_the_job_and_its_provenance(self):
        self.arrange_success(models=[FALLBACK_MODEL])
        result = upscale.upscale_asset(ASSET_ID)
        workflow = self.json_body(self.call_for("/prompt"))["prompt"]
        self.assertEqual(workflow["upscale_model"]["inputs"]["model_name"], FALLBACK_MODEL)
        self.assertEqual(result["model"], FALLBACK_MODEL)
        self.assertEqual(self.fake.assets[result["asset_id"]]["model"], FALLBACK_MODEL)


# =========================================================================== upload
class UploadTests(_Base):
    def test_upload_posts_one_multipart_image_field(self):
        self.arrange_success()
        upscale.upscale_asset(ASSET_ID)
        upload = self.call_for("/upload/image")
        self.assertEqual(upload["method"], "POST")
        self.assertEqual(upload["timeout"], upscale.COMFY_REQUEST_TIMEOUT)
        content_type = header(upload, "Content-Type") or ""
        self.assertTrue(content_type.startswith("multipart/form-data; boundary="))
        body = upload["data"]
        self.assertIn(b'Content-Disposition: form-data; name="image"; '
                      b'filename="cf_upscale_6.png"', body)
        self.assertIn(b"Content-Type: image/png", body)
        self.assertIn(b'name="type"', body)
        self.assertIn(b"input", body)
        self.assertIn(b'name="overwrite"', body)
        self.assertIn(b"true", body)
        self.assertIn(SOURCE_PNG, body)

    def test_upload_response_subfolder_is_joined_for_load_image(self):
        self.output_path()
        self.queue_object_info()
        self.queue_upload("cf_upscale_6.png", subfolder="incoming")
        self.queue_prompt()
        self.queue_history(self.success_entry())
        upscale.upscale_asset(ASSET_ID)
        workflow = self.json_body(self.call_for("/prompt"))["prompt"]
        self.assertEqual(workflow["load_image"]["inputs"]["image"],
                         "incoming/cf_upscale_6.png")

    def test_upload_without_a_name_is_a_request_error(self):
        self.output_path()
        self.queue_object_info()
        self.queue_json({"subfolder": "", "type": "input"})
        with self.assertRaises(upscale.UpscaleRequestError) as ctx:
            upscale.upscale_asset(ASSET_ID)
        self.assertIn("no image name", str(ctx.exception))

    def test_upload_with_an_absolute_name_is_refused(self):
        self.output_path()
        self.queue_object_info()
        self.queue_upload("/tmp/evil.png")
        with self.assertRaises(upscale.UpscaleRequestError):
            upscale.upscale_asset(ASSET_ID)

    def test_upload_http_error_is_a_request_error_and_frees_no_file(self):
        self.queue_object_info()
        self.urlopen.responses.append(FakeResponse(b"{}", status=500))
        with self.assertRaises(upscale.UpscaleRequestError) as ctx:
            upscale.upscale_asset(ASSET_ID)
        self.assertIn("HTTP 500", str(ctx.exception))
        self.assertEqual(self.media_files(), [SOURCE_NAME])


# =========================================================================== submit / poll
class SubmitTests(_Base):
    def test_prompt_body_carries_the_graph_and_the_client_id(self):
        self.arrange_success()
        upscale.upscale_asset(ASSET_ID)
        submit = self.call_for("/prompt")
        body = self.json_body(submit)
        self.assertEqual(body["client_id"], "factory")
        workflow = body["prompt"]
        self.assertEqual(workflow["load_image"]["class_type"], "LoadImage")
        self.assertEqual(workflow["load_image"]["inputs"]["image"],
                         f"cf_upscale_{ASSET_ID}.png")
        self.assertEqual(workflow["upscale_model"]["inputs"]["model_name"], MODEL)
        self.assertEqual(workflow["upscale"]["inputs"],
                         {"upscale_model": ["upscale_model", 0],
                          "image": ["load_image", 0]})
        # The SaveImage prefix is generated per request; it must be unique and traceable.
        self.assertRegex(workflow["save_image"]["inputs"]["filename_prefix"],
                         rf"^upscale/upscale_{ASSET_ID}_[0-9a-f]{{10}}$")
        self.assertEqual(len(self.urlopen.calls), 4)  # object_info, upload, prompt, history

    def test_prompt_node_errors_are_a_typed_rejection(self):
        self.queue_object_info()
        self.queue_upload()
        self.queue_json({"prompt_id": COMFY_PROMPT_ID, "node_errors": {
            "upscale": {"errors": [{"message": "bad model"}]}}})
        with self.assertRaises(upscale.UpscaleRequestError) as ctx:
            upscale.upscale_asset(ASSET_ID)
        self.assertIn("rejected the workflow", str(ctx.exception))

    def test_prompt_without_prompt_id_is_a_request_error(self):
        self.queue_object_info()
        self.queue_upload()
        self.queue_json({"number": 1})
        with self.assertRaises(upscale.UpscaleRequestError) as ctx:
            upscale.upscale_asset(ASSET_ID)
        self.assertIn("no prompt_id", str(ctx.exception))

    def test_unusable_prompt_id_is_a_request_error(self):
        for bad in ("../../etc", "a b", "x" * 140):
            with self.subTest(prompt_id=bad):
                self.urlopen = FakeUrlopen()
                with mock.patch.object(upscale.urllib.request, "urlopen", self.urlopen):
                    self.queue_object_info()
                    self.queue_upload()
                    self.queue_json({"prompt_id": bad})
                    with self.assertRaises(upscale.UpscaleRequestError):
                        upscale.upscale_asset(ASSET_ID)

    def test_prompt_http_error_is_a_request_error(self):
        self.queue_object_info()
        self.queue_upload()
        self.urlopen.responses.append(FakeResponse(b"{}", status=502))
        with self.assertRaises(upscale.UpscaleRequestError) as ctx:
            upscale.upscale_asset(ASSET_ID)
        self.assertIn("HTTP 502", str(ctx.exception))


class PollTests(_Base):
    def test_polls_until_the_entry_appears(self):
        self.output_path()
        self.queue_object_info()
        self.queue_upload()
        self.queue_prompt()
        self.queue_history()                      # still running
        self.queue_history(self.success_entry())
        sleep_calls: list[float] = []
        with mock.patch.object(upscale, "_sleep", sleep_calls.append):
            result = upscale.upscale_asset(ASSET_ID)
        self.assertEqual(sleep_calls, [upscale.COMFY_POLL_INTERVAL])
        self.assertFalse(result["reused"])
        self.assertIn(f"/history/{COMFY_PROMPT_ID}", self.call_for("/history")["url"])

    def test_error_status_is_a_typed_failure_with_its_reason(self):
        self.queue_object_info()
        self.queue_upload()
        self.queue_prompt()
        self.queue_json({COMFY_PROMPT_ID: {
            "status": {"status_str": "error", "completed": False, "messages": [
                ["execution_error", {"exception_message": "CUDA out of memory\n"}]]},
            "outputs": {},
        }})
        with self.assertRaises(upscale.UpscaleRequestError) as ctx:
            upscale.upscale_asset(ASSET_ID)
        self.assertIn("status error", str(ctx.exception))
        self.assertIn("CUDA out of memory", str(ctx.exception))

    def test_completed_false_with_success_status_counts_as_finished(self):
        self.queue_object_info()
        self.queue_upload()
        self.queue_prompt()
        self.queue_json({COMFY_PROMPT_ID: self.success_entry(completed=False)})
        self.output_path()
        self.assertEqual(upscale.upscale_asset(ASSET_ID)["file"], EXPECTED_FILE)

    def test_deadline_is_300_seconds(self):
        self.assertEqual(upscale.COMFY_POLL_DEADLINE, 300.0)
        self.queue_object_info()
        self.queue_upload()
        self.queue_prompt()
        self.queue_history()                      # still running when the fake clock jumps
        clock = iter([0.0, 0.0, 301.0])
        with mock.patch.object(upscale, "_clock", lambda: next(clock, 301.0)):
            with mock.patch.object(upscale, "_sleep", lambda seconds: None):
                with self.assertRaises(upscale.UpscaleRequestError) as ctx:
                    upscale.upscale_asset(ASSET_ID)
        self.assertIn("300 s", str(ctx.exception))
        self.assertIn("output is left", str(ctx.exception))


# =========================================================================== output parsing
class OutputTests(_Base):
    def test_output_extraction_rejects_missing_shapes(self):
        for entry in ({}, {"outputs": {}},
                      {"outputs": {"save_image": {}}},
                      {"outputs": {"save_image": {"images": []}}},
                      {"outputs": {"save_image": {"images": [{"subfolder": "upscale"}]}}}):
            with self.subTest(entry=entry):
                with self.assertRaises(upscale.UpscaleRequestError):
                    upscale._comfy_image_output(entry)

    def test_output_extraction_accepts_a_subfolder(self):
        filename, subfolder = upscale._comfy_image_output(
            self.success_entry("x.png", "upscale/deep"))
        self.assertEqual((filename, subfolder), ("x.png", "upscale/deep"))

    def test_output_path_must_stay_inside_the_mount(self):
        self.output_path()
        with self.assertRaises(upscale.UpscaleRequestError):
            upscale._comfy_source_path("../../etc/passwd", "")
        with self.assertRaises(upscale.UpscaleRequestError):
            upscale._comfy_source_path("x.png", "../..")

    def test_missing_output_file_surfaces_a_clear_retry_not_a_phantom_success(self):
        """Regression: a cached/absent SaveImage output must fail loudly, not fake success.

        ComfyUI can answer a repeat prompt entirely from its node cache; with a constant
        SaveImage prefix it reports the old filename while writing nothing. The unique prefix
        avoids that, but if a reported output is still absent the lane must raise an actionable
        retry error and must not insert an asset row or copy anything.
        """
        self.queue_object_info()
        self.queue_upload()
        self.queue_prompt()
        self.queue_history(self.success_entry("upscale_6_stale000000_00001_.png"))
        with self.assertRaises(upscale.UpscaleRequestError) as ctx:
            upscale.upscale_asset(ASSET_ID)
        message = str(ctx.exception)
        self.assertIn("not present", message)
        self.assertIn("retry", message)
        self.assertIn("upscale_6_stale000000_00001_.png", message)
        self.assertEqual(self.fake.inserted, [])
        self.assertEqual(self.media_files(), [SOURCE_NAME])

    def test_stale_cached_filename_that_now_exists_is_copied_fine(self):
        """The copy trusts only the filename history reports, never a prefix guess."""
        self.output_path(filename="upscale_6_deadbeef00_00001_.png")
        self.queue_object_info()
        self.queue_upload()
        self.queue_prompt()
        self.queue_history(self.success_entry("upscale_6_deadbeef00_00001_.png"))
        result = upscale.upscale_asset(ASSET_ID)
        self.assertEqual(result["file"], EXPECTED_FILE)
        self.assertEqual(pathlib.Path(self.media, EXPECTED_FILE).read_bytes(), OUTPUT_PNG)

    def test_output_extension_defaults_to_png(self):
        self.assertEqual(upscale._output_extension("x.png"), ".png")
        self.assertEqual(upscale._output_extension("x.PNG"), ".png")
        self.assertEqual(upscale._output_extension("x.webp"), ".webp")
        self.assertEqual(upscale._output_extension("x.mp4"), ".png")


# =========================================================================== success path
class SuccessTests(_Base):
    def test_full_run_records_the_asset_file_and_provenance(self):
        self.arrange_success()
        result = upscale.upscale_asset(ASSET_ID)

        self.assertEqual(result["file"], EXPECTED_FILE)
        self.assertEqual(result["width"], 256)
        self.assertEqual(result["height"], 192)
        self.assertEqual(result["model"], MODEL)
        self.assertEqual(result["licence"], "lab-owned")
        self.assertEqual(result["source_asset_id"], ASSET_ID)
        self.assertEqual(result["source_file"], SOURCE_NAME)
        self.assertEqual(result["scale"], 4)
        self.assertEqual(result["url"], f"/media/{EXPECTED_FILE}")
        self.assertFalse(result["reused"])
        self.assertIsInstance(result["seconds"], float)
        self.assertGreaterEqual(result["seconds"], 0.0)

        copied = pathlib.Path(self.media, EXPECTED_FILE)
        self.assertTrue(copied.is_file())
        self.assertEqual(copied.read_bytes(), OUTPUT_PNG)

        row = self.fake.inserted[-1]
        self.assertEqual(row["brand_id"], 1)
        self.assertEqual(row["prompt"], PROMPT)
        self.assertEqual(row["file"], EXPECTED_FILE)
        self.assertEqual((row["width"], row["height"]), (256, 192))
        self.assertIsNone(row["steps"])

        recorded = self.fake.assets[result["asset_id"]]
        self.assertEqual(recorded["model"], MODEL)
        self.assertEqual(recorded["licence"], "lab-owned")
        self.assertEqual(recorded["prompt_sha256"], provenance.prompt_sha256(PROMPT))
        self.assertIsNone(recorded["source_url"])

    def test_no_temp_or_part_file_is_left_behind(self):
        self.arrange_success()
        upscale.upscale_asset(ASSET_ID)
        leftovers = [name for name in self.media_files() if name.endswith(".part")]
        self.assertEqual(leftovers, [])

    def test_the_upscale_writes_no_usage_entry(self):
        self.arrange_success()
        upscale.upscale_asset(ASSET_ID)
        statements = " ".join(call["sql"] for call in self.fake.statements())
        self.assertNotIn("usage_entry", statements)

    def test_gpu_lock_wraps_submit_and_poll_only(self):
        lock = RecordingLock()
        self.urlopen.lock = lock
        with mock.patch.object(upscale, "COMFY_LOCK", lock):
            self.arrange_success()
            upscale.upscale_asset(ASSET_ID)
        self.assertEqual(lock.entries, 1)
        self.assertEqual(lock.exits, 1)
        # object_info, upload, prompt, history in that order; the lock is held from /prompt on.
        self.assertEqual(self.urlopen.lock_held, [False, False, True, True])

    def test_seconds_is_zero_and_no_network_on_reuse(self):
        self.fake.add_upscale_row(asset_id=200)
        pathlib.Path(self.media, EXPECTED_FILE).write_bytes(OUTPUT_PNG)
        result = upscale.upscale_asset(ASSET_ID)
        self.assertEqual(self.urlopen.calls, [])
        self.assertTrue(result["reused"])
        self.assertEqual(result["seconds"], 0.0)
        self.assertEqual(result["asset_id"], 200)
        self.assertEqual((result["width"], result["height"]), (256, 192))
        self.assertEqual(result["source_file"], SOURCE_NAME)

    def test_reuse_survives_missing_row_dimensions_by_reading_the_file(self):
        self.fake.add_upscale_row(asset_id=201, width=None, height=None)
        pathlib.Path(self.media, EXPECTED_FILE).write_bytes(OUTPUT_PNG)
        result = upscale.upscale_asset(ASSET_ID)
        self.assertTrue(result["reused"])
        self.assertEqual((result["width"], result["height"]), (256, 192))

    def test_reuse_is_skipped_when_the_file_is_gone(self):
        self.fake.add_upscale_row(asset_id=202)
        self.arrange_success()
        result = upscale.upscale_asset(ASSET_ID)
        self.assertFalse(result["reused"])
        self.assertEqual(len(self.urlopen.calls), 4)

    def test_force_runs_the_job_again_and_adds_a_row(self):
        self.arrange_success()
        first = upscale.upscale_asset(ASSET_ID)
        self.arrange_success()
        second = upscale.upscale_asset(ASSET_ID, force=True)
        self.assertFalse(second["reused"])
        self.assertNotEqual(first["asset_id"], second["asset_id"])
        self.assertEqual(len(self.fake.inserted), 2)
        self.assertEqual(second["file"], EXPECTED_FILE)

    def test_each_run_passes_a_unique_prefix_to_save_image(self):
        """Regression: a constant SaveImage prefix lets ComfyUI replay a cached node."""
        self.arrange_success(filename="upscale_6_aaaaaaaaaa_00001_.png")
        upscale.upscale_asset(ASSET_ID)
        self.arrange_success(filename="upscale_6_bbbbbbbbbb_00001_.png")
        upscale.upscale_asset(ASSET_ID, force=True)
        prompts = [
            self.json_body(call)["prompt"]["save_image"]["inputs"]["filename_prefix"]
            for call in self.urlopen.calls
            if call["url"].endswith("/prompt")
        ]
        self.assertEqual(len(prompts), 2)
        self.assertNotEqual(prompts[0], prompts[1])
        for prefix in prompts:
            self.assertRegex(prefix, rf"^upscale/upscale_{ASSET_ID}_[0-9a-f]{{10}}$")
        self.assertTrue(pathlib.Path(self.media, EXPECTED_FILE).is_file())

    def test_reuse_is_per_model(self):
        self.fake.add_upscale_row(asset_id=203, model=FALLBACK_MODEL)
        pathlib.Path(self.media, EXPECTED_FILE).write_bytes(OUTPUT_PNG)
        result = upscale.upscale_asset(ASSET_ID, model_name=FALLBACK_MODEL)
        self.assertTrue(result["reused"])
        self.assertEqual(result["model"], FALLBACK_MODEL)

    def test_explicit_model_is_used_end_to_end(self):
        self.arrange_success(models=[MODEL, FALLBACK_MODEL])
        result = upscale.upscale_asset(ASSET_ID, model_name=FALLBACK_MODEL)
        workflow = self.json_body(self.call_for("/prompt"))["prompt"]
        self.assertEqual(workflow["upscale_model"]["inputs"]["model_name"], FALLBACK_MODEL)
        self.assertEqual(result["model"], FALLBACK_MODEL)

    def test_db_failure_removes_the_freshly_copied_file(self):
        def explode(sql, params):
            if normalise(sql).startswith("insert into asset("):
                raise RuntimeError("insert failed")

        self.fake.pre_execute = explode
        self.arrange_success()
        with self.assertRaises(RuntimeError):
            upscale.upscale_asset(ASSET_ID)
        self.assertFalse(pathlib.Path(self.media, EXPECTED_FILE).exists())
        self.assertEqual(self.media_files(), [SOURCE_NAME])

    def test_failure_after_copy_keeps_a_pre_existing_file(self):
        self.arrange_success()
        upscale.upscale_asset(ASSET_ID)
        self.assertTrue(pathlib.Path(self.media, EXPECTED_FILE).is_file())

        def explode(sql, params):
            if normalise(sql).startswith("insert into asset("):
                raise RuntimeError("insert failed")

        self.fake.pre_execute = explode
        self.arrange_success()
        with self.assertRaises(RuntimeError):
            upscale.upscale_asset(ASSET_ID, force=True)
        self.assertTrue(pathlib.Path(self.media, EXPECTED_FILE).is_file())


# =========================================================================== SQL / safety
class SqlTests(_Base):
    def test_every_statement_is_parameterized(self):
        self.arrange_success()
        upscale.upscale_asset(ASSET_ID)
        statements = self.fake.statements()
        self.assertGreaterEqual(len(statements), 3)
        for call in statements:
            self.assertIn("%s", call["sql"], msg=call["sql"][:120])
            self.assertGreaterEqual(placeholders(call["raw_sql"]), len(call["params"]),
                                    msg=call["sql"][:120])

    def test_queries_pass_the_single_workspace_id(self):
        self.arrange_success()
        upscale.upscale_asset(ASSET_ID)
        for call in self.fake.calls:
            self.assertEqual(call["ws"], WORKSPACE)

    def test_no_ddl_is_ever_executed(self):
        self.arrange_success()
        upscale.upscale_asset(ASSET_ID)
        for call in self.fake.statements():
            for keyword in (" create ", " alter ", " drop ", "truncate"):
                self.assertNotIn(keyword, f" {call['sql']} ", msg=call["sql"][:120])

    def test_source_query_uses_a_bound_id_not_an_f_string(self):
        self.arrange_success()
        upscale.upscale_asset(ASSET_ID)
        source_calls = [call for call in self.fake.calls
                        if "where id = %s" in call["sql"]]
        self.assertTrue(source_calls)
        self.assertEqual(source_calls[0]["params"], (ASSET_ID,))
        self.assertNotIn(str(ASSET_ID), source_calls[0]["raw_sql"].split("where")[1])

    def test_error_text_scrubs_url_query_strings_and_has_no_secrets(self):
        self.urlopen.error = urllib.error.URLError(
            "cannot reach http://comfyui:18188/prompt?token=SUPER-SECRET&x=1"
        )
        with self.assertRaises(upscale.UpscaleRequestError) as ctx:
            upscale.upscale_asset(ASSET_ID)
        message = str(ctx.exception)
        self.assertNotIn("SUPER-SECRET", message)
        self.assertNotIn("token=", message)
        self.assertIn("http://comfyui:18188/prompt", message)

    def test_timeout_is_reported_as_a_timeout(self):
        self.urlopen.error = TimeoutError("timed out")
        with self.assertRaises(upscale.UpscaleRequestError) as ctx:
            upscale.upscale_asset(ASSET_ID)
        self.assertIn("timed out", str(ctx.exception))


# =========================================================================== image size
class ImageSizeTests(unittest.TestCase):
    def test_reads_png_dimensions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory, "x.png")
            path.write_bytes(make_png(320, 200))
            self.assertEqual(upscale._image_size(path), (320, 200))

    def test_reads_jpeg_sof_dimensions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory, "x.jpg")
            path.write_bytes(b"\xff\xd8\xff\xc0" + struct.pack(">H", 17) + b"\x08"
                             + struct.pack(">H", 48) + struct.pack(">H", 64) + b"\x03")
            self.assertEqual(upscale._image_size(path), (64, 48))

    def test_reads_bmp_dimensions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory, "x.bmp")
            path.write_bytes(b"BM" + b"\x00" * 16 + struct.pack("<I", 64)
                             + struct.pack("<I", 48))
            self.assertEqual(upscale._image_size(path), (64, 48))

    def test_returns_none_for_unknown_or_missing_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory, "x.txt")
            path.write_text("nope")
            self.assertEqual(upscale._image_size(path), (None, None))
            self.assertEqual(upscale._image_size(pathlib.Path(directory, "gone.png")),
                             (None, None))


if __name__ == "__main__":
    unittest.main()
