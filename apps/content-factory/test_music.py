"""Unit tests for music.py -- stdlib ``unittest`` only, fully hermetic.

Run from the app directory with::

    python -m unittest test_stock test_music -v

What is faked
-------------
* **psycopg** -- a stub module is registered before ``db`` is imported when the real driver is
  not installed (the host Python has none). ``music.query`` / ``music.tx`` are monkeypatched to
  an in-memory ``FakeDB``; no connection is opened. The real ``provenance.record_asset`` runs
  against the fake cursor, so the provenance columns are exercised for real.
* **HTTP** -- ``urllib.request.urlopen`` is replaced by ``FakeUrlopen``: the POST body
  (``{prompt, duration}``), URL, headers, method and 300 s timeout are inspected; responses
  are in-memory JSON ``{url}`` or raw audio bytes. No network, no ACE-Step service, no key.
* **MEDIA** -- every test gets a fresh temporary directory through ``MEDIA_DIR``.

Covers: fail-closed ``MUSIC_URL`` handling, argument validation, the documented request shape,
raw-audio and JSON-``url`` responses (absolute and relative), the bearer key staying on the
service origin, the audio extension heuristics, the 25 MB cap, empty bodies, HTTP/network
failures, the asset+provenance+usage transaction, ``usage_entry`` vocabulary, idempotent
reuse and ``force``, deterministic file names, cleanup on DB failure, parameterized SQL,
no DDL and no ``content_version`` writes, secret/brief-free messages and logs, and the
``describe()`` surface.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import http.client
import io
import json
import os
import pathlib
import shutil
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import wave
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
            RuntimeError("test_music: a real connection must never be opened")
        )
        sys.modules.setdefault("psycopg", psycopg_stub)
        sys.modules.setdefault("psycopg.rows", rows_stub)


_stub_psycopg_if_missing()

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import music  # noqa: E402  (after the psycopg stub)
import provenance  # noqa: E402
from db import WS as WORKSPACE  # noqa: E402

MUSIC_BASE = "http://ace-step:8001"
MUSIC_KEY = "MUSIC-SENTINEL-KEY-77aa"
COMFY_BASE = "http://comfyui:18188"
COMFY_PROMPT_ID = "ba532e5c-ec01-479a-82bf-40529bbedfba"
BRIEF = "driving synthwave bed, 90 bpm"
LYRICS = "[inst]"
FLAC = b"fLaC\x00\x00\x00\x22" + b"\x00" * 128
RETURN_KEYS = {"asset_id", "file", "licence", "model", "seconds", "reused", "url"}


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


def make_wav(seconds: float = 1.0, rate: int = 8000) -> bytes:
    """A real PCM WAV, so the RIFF/WAVE magic detection is exercised for real."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x01\x00" * int(rate * seconds))
    return buffer.getvalue()


WAV = make_wav()
MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 32
EXPECTED_NAME = f"music_{hashlib.sha256(f'{BRIEF}|30'.encode()).hexdigest()}.wav"
#: The committed workflow artifact (drift check; absent when the app runs outside the repo).
WORKFLOW_PATH = APP_DIR.parents[1] / "compose" / "heavy" / "workflows" / "ace-step-music.json"


# --------------------------------------------------------------------------- fake HTTP
class FakeResponse:
    """Stand-in for ``http.client.HTTPResponse`` (the fields music.py reads)."""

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


class RecordingLock:
    """Context-manager stand-in for ``music.COMFY_LOCK`` recording enter/exit and depth."""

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
    """In-memory database covering exactly music.py's statements + provenance's UPDATE."""

    def __init__(self):
        self.workspace_id = WORKSPACE
        self.assets: dict[int, dict] = {}
        self.usage: list[tuple] = []
        self.calls: list[dict] = []
        self._next_id = 1
        self.fail_query = False
        self.fail_execute = False
        self.pre_execute = None

    # -- fixtures ----------------------------------------------------------
    def add_existing(self, *, asset_id: int = 90, filename: str = EXPECTED_NAME,
                     prompt_sha256: str | None = None, model: str = "ace-step") -> dict:
        row = {
            "id": asset_id,
            "prompt": BRIEF,
            "file": filename,
            "model": model,
            "licence": "lab-owned",
            "source_url": None,
            "prompt_sha256": prompt_sha256,
        }
        self.assets[asset_id] = row
        self._next_id = max(self._next_id, asset_id + 1)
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
        if query.startswith("select id, file from asset"):
            digest, model = params
            rows = [
                dict(row)
                for _, row in sorted(self.assets.items(), reverse=True)
                if row.get("prompt_sha256") == digest and row.get("model") == model
            ]
            return rows, len(rows)
        if query.startswith("insert into asset"):
            return self._insert_asset(params)
        if query.startswith("update asset") and "returning" in query:
            return self._record_provenance(params)
        if query.startswith("insert into usage_entry"):
            self.usage.append(tuple(params))
            return [], 1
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
        self.media = tempfile.mkdtemp(prefix="music-test-")
        self.addCleanup(shutil.rmtree, self.media, True)

        self.patchers = [
            mock.patch.dict(
                os.environ,
                {
                    "MEDIA_DIR": self.media,
                    "MEDIA": "",
                    "MUSIC_URL": MUSIC_BASE,
                    "MUSIC_API_KEY": "",
                    "COMFY_URL": "",
                    "COMFY_OUTPUT_DIR": "",
                },
            ),
            mock.patch.object(music, "query", self.fake.query),
            mock.patch.object(music, "tx", self.fake.tx),
            mock.patch.object(music.urllib.request, "urlopen", self.urlopen),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    # -- helpers -----------------------------------------------------------
    def media_files(self) -> list[str]:
        return sorted(path.name for path in pathlib.Path(self.media).iterdir())

    def configure_key(self, key: str = MUSIC_KEY) -> None:
        patcher = mock.patch.dict(os.environ, {"MUSIC_API_KEY": key})
        patcher.start()
        self.addCleanup(patcher.stop)

    def queue_audio(self, body: bytes = WAV, content_type: str = "audio/wav",
                    **kwargs) -> FakeResponse:
        response = FakeResponse(body, content_type=content_type, **kwargs)
        self.urlopen.responses.append(response)
        return response

    def queue_json(self, payload: dict | None = None, body: bytes | None = None) -> FakeResponse:
        raw = body if body is not None else json.dumps(payload or {}).encode("utf-8")
        response = FakeResponse(raw, content_type="application/json")
        self.urlopen.responses.append(response)
        return response

    def generate_ok(self, brief: str = BRIEF, seconds: int = 30, **kwargs) -> dict:
        self.queue_audio()
        return music.generate(brief, seconds=seconds, **kwargs)

    def post_call(self) -> dict:
        return self.urlopen.calls[0]


# --------------------------------------------------------------------- comfy base case
class _ComfyBase(_Base):
    """REST lane disabled; the ComfyUI lane points at a temporary /comfy-output mount."""

    def setUp(self):
        super().setUp()
        self.output_root = tempfile.mkdtemp(prefix="comfy-output-")
        self.addCleanup(shutil.rmtree, self.output_root, True)
        (pathlib.Path(self.output_root) / "music").mkdir(parents=True, exist_ok=True)
        patcher = mock.patch.dict(
            os.environ,
            {
                "MUSIC_URL": "",
                "COMFY_URL": COMFY_BASE,
                "COMFY_OUTPUT_DIR": self.output_root,
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    # -- helpers -----------------------------------------------------------
    def output_path(self, filename: str = "ace-step_00001_.flac",
                    subfolder: str = "music", data: bytes = FLAC) -> pathlib.Path:
        """Create the file ComfyUI would have written under its output mount."""
        directory = pathlib.Path(self.output_root)
        if subfolder:
            directory = directory / subfolder
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / filename
        path.write_bytes(data)
        return path

    def queue_prompt(self, payload=None, prompt_id: str = COMFY_PROMPT_ID) -> FakeResponse:
        body = payload if payload is not None else {
            "prompt_id": prompt_id, "number": 1, "node_errors": {}
        }
        response = FakeResponse(json.dumps(body).encode("utf-8"), content_type="application/json")
        self.urlopen.responses.append(response)
        return response

    def success_entry(self, filename: str = "ace-step_00001_.flac",
                      subfolder: str = "music", status: str = "success",
                      completed: bool = True) -> dict:
        return {
            "status": {"status_str": status, "completed": completed},
            "outputs": {"save_audio": {"audio": [
                {"filename": filename, "subfolder": subfolder, "type": "output"}
            ]}},
        }

    def queue_history(self, entry=None, *, prompt_id: str = COMFY_PROMPT_ID,
                      payload=None, body: bytes | None = None) -> FakeResponse:
        if body is not None:
            raw = body
        elif payload is not None:
            raw = json.dumps(payload).encode("utf-8")
        else:
            content = {prompt_id: entry} if entry is not None else {}
            raw = json.dumps(content).encode("utf-8")
        response = FakeResponse(raw, content_type="application/json")
        self.urlopen.responses.append(response)
        return response

    def arrange_success(self, *, filename: str = "ace-step_00001_.flac",
                        subfolder: str = "music", data: bytes = FLAC) -> pathlib.Path:
        source = self.output_path(filename, subfolder, data)
        self.queue_prompt()
        self.queue_history(self.success_entry(filename, subfolder))
        return source

    def expected_filename(self, brief: str = BRIEF, seconds: int = 10,
                          steps: int = music.DEFAULT_STEPS, seed: int = music.DEFAULT_SEED,
                          lyrics: str = LYRICS) -> str:
        digest = music._comfy_digest(brief, lyrics, seconds, steps, seed)
        return f"music_{digest[:12]}.flac"


# =========================================================================== availability
def _without(*names: str) -> dict:
    """A copy of the environment with ``names`` removed (used with clear=True patches)."""
    env = dict(os.environ)
    for name in names:
        env.pop(name, None)
    return env


class AvailabilityTests(unittest.TestCase):
    def test_available_requires_a_non_blank_url(self):
        with mock.patch.dict(os.environ, {"MUSIC_URL": MUSIC_BASE, "COMFY_URL": ""}):
            self.assertTrue(music.available())
        with mock.patch.dict(os.environ, {"MUSIC_URL": "", "COMFY_URL": ""}):
            self.assertFalse(music.available())
        with mock.patch.dict(os.environ, {"MUSIC_URL": "   ", "COMFY_URL": "  "}):
            self.assertFalse(music.available())
        with mock.patch.dict(os.environ, _without("MUSIC_URL", "COMFY_URL"), clear=True):
            self.assertFalse(music.available())

    def test_available_true_on_the_comfyui_lane(self):
        with mock.patch.dict(os.environ, {"MUSIC_URL": "", "COMFY_URL": COMFY_BASE}):
            self.assertTrue(music.available())
            self.assertEqual(music.backend(), music.BACKEND_COMFYUI)
            self.assertEqual(music.comfy_url(), COMFY_BASE)

    def test_backend_prefers_rest_when_both_are_set(self):
        with mock.patch.dict(os.environ, {"MUSIC_URL": MUSIC_BASE, "COMFY_URL": COMFY_BASE}):
            self.assertEqual(music.backend(), music.BACKEND_REST)

    def test_backend_is_none_without_either_lane(self):
        with mock.patch.dict(os.environ, _without("MUSIC_URL", "COMFY_URL"), clear=True):
            self.assertIsNone(music.backend())

    def test_comfy_url_fails_closed_with_an_empty_env_name_list(self):
        with mock.patch.dict(os.environ, {"COMFY_URL": ""}):
            with self.assertRaises(music.MusicUnavailable) as ctx:
                music.comfy_url()
        self.assertEqual(ctx.exception.env_names, ())
        self.assertIn("COMFY_URL", str(ctx.exception))

    def test_comfy_url_strips_trailing_slashes(self):
        with mock.patch.dict(os.environ, {"COMFY_URL": "  http://comfyui:18188//  "}):
            self.assertEqual(music.comfy_url(), "http://comfyui:18188")

    def test_malformed_comfy_url_is_a_request_error_naming_the_env_var(self):
        for bad in ("comfyui:18188", "http://", "ftp://comfyui:18188"):
            with mock.patch.dict(os.environ, {"COMFY_URL": bad}):
                with self.assertRaises(music.MusicRequestError, msg=bad) as ctx:
                    music.comfy_url()
                self.assertIn("COMFY_URL", str(ctx.exception))

    def test_music_url_fails_closed_with_a_typed_error(self):
        with mock.patch.dict(os.environ, {"MUSIC_URL": ""}):
            with self.assertRaises(music.MusicUnavailable) as ctx:
                music.music_url()
        self.assertEqual(ctx.exception.env_names, ("MUSIC_URL",))
        self.assertIn("MUSIC_URL", str(ctx.exception))

    def test_music_url_strips_trailing_slashes_and_spaces(self):
        with mock.patch.dict(os.environ, {"MUSIC_URL": "  http://ace-step:8001///  "}):
            self.assertEqual(music.music_url(), "http://ace-step:8001")

    def test_malformed_url_is_a_request_error_naming_the_env_var(self):
        for bad in ("ace-step:8001", "http://", "ftp://ace-step:8001"):
            with mock.patch.dict(os.environ, {"MUSIC_URL": bad}):
                with self.assertRaises(music.MusicRequestError, msg=bad) as ctx:
                    music.music_url()
                self.assertIn("MUSIC_URL", str(ctx.exception))


# =========================================================================== describe
class DescribeTests(unittest.TestCase):
    def test_describe_reports_not_configured_honestly(self):
        with mock.patch.dict(os.environ, {"MUSIC_URL": "", "COMFY_URL": ""}):
            described = music.describe()
        self.assertFalse(described["configured"])
        self.assertIsNone(described["backend"])
        self.assertEqual(described["env_required"], ["MUSIC_URL", "COMFY_URL"])
        self.assertEqual(described["optional_env"], ["MUSIC_API_KEY"])
        self.assertIsNone(described["endpoint"])
        self.assertEqual(described["licence"], "lab-owned")
        self.assertEqual(described["model"], "ace-step")
        self.assertIn("ACE-Step not deployed yet; the adapter is ready", described["notes"])

    def test_describe_exposes_only_safe_urls(self):
        with mock.patch.dict(
            os.environ,
            {"MUSIC_URL": "http://user:secret@ace-step:8001/?token=SEKRET-TOKEN", "COMFY_URL": ""},
        ):
            described = music.describe()
        self.assertTrue(described["configured"])
        self.assertEqual(described["backend"], music.BACKEND_REST)
        self.assertEqual(described["endpoint"], "http://ace-step:8001/generate")
        self.assertEqual(described["poll_deadline"], 600)
        rendered = repr(described)
        self.assertNotIn("secret", rendered)
        self.assertNotIn("SEKRET-TOKEN", rendered)

    def test_describe_reports_the_comfyui_backend(self):
        with mock.patch.dict(
            os.environ,
            {
                "MUSIC_URL": "",
                "COMFY_URL": "http://user:secret@comfyui:18188/?token=SEKRET-TOKEN",
            },
        ):
            described = music.describe()
        self.assertTrue(described["configured"])
        self.assertEqual(described["backend"], music.BACKEND_COMFYUI)
        self.assertEqual(described["endpoint"], "http://comfyui:18188/prompt")
        self.assertEqual(described["checkpoint"], "ace_step_v1_3.5b.safetensors")
        self.assertEqual(described["poll_deadline"], 600)
        self.assertEqual(
            pathlib.Path(described["output_dir"]),
            pathlib.Path(music.DEFAULT_COMFY_OUTPUT_DIR),
        )
        self.assertIn("ACE-Step v1 through ComfyUI", described["notes"])
        rendered = repr(described)
        self.assertNotIn("secret", rendered)
        self.assertNotIn("SEKRET-TOKEN", rendered)

    def test_describe_never_renders_the_api_key(self):
        with mock.patch.dict(
            os.environ, {"MUSIC_URL": MUSIC_BASE, "MUSIC_API_KEY": MUSIC_KEY, "COMFY_URL": ""}
        ):
            rendered = repr(music.describe())
        self.assertNotIn(MUSIC_KEY, rendered)


# =========================================================================== validation
class ValidationTests(_Base):
    def test_brief_validation(self):
        for bad in ("", "   ", None, 42, ["x"], "x" * (music.MAX_BRIEF_CHARS + 1)):
            with self.assertRaises(ValueError, msg=repr(bad)):
                music.generate(bad)
        self.assertEqual(self.urlopen.calls, [])
        self.assertEqual(self.fake.calls, [])

    def test_seconds_validation(self):
        for bad in (0, -5, music.MAX_SECONDS + 1, True, False, "abc", 1.5, None, [30]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                music.generate(BRIEF, seconds=bad)
        self.assertEqual(self.urlopen.calls, [])

    def test_seconds_boundaries_and_digit_strings_accepted(self):
        for seconds in (1, music.MAX_SECONDS, "30"):
            self.queue_audio()
            self.assertIn("asset_id", music.generate(BRIEF, seconds=seconds))
        self.assertEqual(len(self.urlopen.calls), 3)

    def test_generate_without_any_backend_fails_closed_before_network_or_db(self):
        with mock.patch.dict(os.environ, {"MUSIC_URL": "", "COMFY_URL": ""}):
            with self.assertRaises(music.MusicUnavailable) as ctx:
                music.generate(BRIEF)
        # Neither lane is configured: the typed error carries no single env name...
        self.assertEqual(ctx.exception.env_names, ())
        # ...but its message names both variables that would enable a lane.
        self.assertIn("MUSIC_URL", str(ctx.exception))
        self.assertIn("COMFY_URL", str(ctx.exception))
        self.assertEqual(self.urlopen.calls, [])
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.media_files(), [])

    def test_seed_steps_and_lyrics_validation(self):
        for bad in (True, -1, 2**63, "abc", 1.5, None, [42]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                music.generate(BRIEF, seed=bad)
        for bad in (0, -1, music.MAX_STEPS + 1, True, "abc", 1.5, None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                music.generate(BRIEF, steps=bad)
        for bad in ("", "   ", None, 42, "x" * (music.MAX_LYRICS_CHARS + 1)):
            with self.assertRaises(ValueError, msg=repr(bad)):
                music.generate(BRIEF, lyrics=bad)
        self.assertEqual(self.urlopen.calls, [])
        self.assertEqual(self.fake.calls, [])

    def test_rest_lane_ignores_seed_steps_and_lyrics(self):
        self.queue_audio()
        music.generate(BRIEF, seconds=30, seed=7, steps=12, lyrics="[verse] hello")
        body = json.loads(self.post_call()["data"].decode("utf-8"))
        self.assertEqual(body, {"prompt": BRIEF, "duration": 30})

    def test_malformed_url_generation_is_typed_and_offline(self):
        with mock.patch.dict(os.environ, {"MUSIC_URL": "ace-step:8001"}):
            with self.assertRaises(music.MusicRequestError) as ctx:
                music.generate(BRIEF)
        self.assertIn("MUSIC_URL", str(ctx.exception))
        self.assertEqual(self.urlopen.calls, [])
        self.assertEqual(self.fake.calls, [])

    def test_error_hierarchy(self):
        self.assertTrue(issubclass(music.MusicUnavailable, music.MusicError))
        self.assertTrue(issubclass(music.MusicRequestError, music.MusicError))
        self.assertTrue(issubclass(music.MusicError, Exception))


# =========================================================================== request shape
class GenerateRequestTests(_Base):
    def test_documented_post_shape(self):
        self.generate_ok()
        call = self.post_call()
        self.assertEqual(call["url"], f"{MUSIC_BASE}/generate")
        self.assertEqual(call["method"], "POST")
        self.assertEqual(header(call, "Content-Type"), "application/json")
        self.assertIn("application/json", header(call, "Accept"))
        self.assertEqual(header(call, "User-Agent"), music.USER_AGENT)
        self.assertEqual(call["timeout"], music.MUSIC_TIMEOUT)
        self.assertEqual(call["timeout"], 300)
        self.assertIsNone(header(call, "Authorization"))
        body = json.loads(call["data"].decode("utf-8"))
        self.assertEqual(body, {"prompt": BRIEF, "duration": 30})

    def test_brief_is_normalised_in_the_request_body(self):
        self.queue_audio()
        music.generate("  driving   synthwave\tbed, 90 bpm  ")
        body = json.loads(self.post_call()["data"].decode("utf-8"))
        self.assertEqual(body["prompt"], BRIEF)

    def test_api_key_is_a_bearer_header_only(self):
        self.configure_key()
        self.generate_ok()
        call = self.post_call()
        self.assertEqual(header(call, "Authorization"), f"Bearer {MUSIC_KEY}")
        self.assertNotIn(MUSIC_KEY, call["url"])
        self.assertNotIn(MUSIC_KEY, call["data"].decode("utf-8"))

    def test_generate_response_is_closed(self):
        response = self.queue_audio()
        music.generate(BRIEF)
        self.assertTrue(response.closed)


# =========================================================================== raw audio
class RawAudioTests(_Base):
    def test_wav_bytes_are_saved_and_recorded(self):
        result = self.generate_ok()
        self.assertEqual(set(result), RETURN_KEYS)
        self.assertEqual(result["file"], EXPECTED_NAME)
        self.assertEqual(result["licence"], "lab-owned")
        self.assertEqual(result["model"], "ace-step")
        self.assertEqual(result["seconds"], 30)
        self.assertFalse(result["reused"])
        self.assertEqual(result["url"], f"/media/{EXPECTED_NAME}")
        self.assertEqual(result["asset_id"], 1)

        path = pathlib.Path(self.media) / EXPECTED_NAME
        self.assertTrue(path.is_file())
        self.assertEqual(path.read_bytes(), WAV)
        self.assertEqual(self.media_files(), [EXPECTED_NAME])  # no .part left

        row = self.fake.assets[1]
        self.assertEqual(row["prompt"], BRIEF)
        self.assertEqual(row["file"], EXPECTED_NAME)
        self.assertEqual(row["model"], "ace-step")
        self.assertEqual(row["licence"], "lab-owned")
        self.assertIsNone(row["source_url"])
        self.assertEqual(row["prompt_sha256"], provenance.prompt_sha256(BRIEF))

    def test_file_is_written_before_the_transaction(self):
        observed: list[list[str]] = []

        def hook(sql, params):
            if normalise(sql).startswith("insert into asset"):
                observed.append(self.media_files())

        self.fake.pre_execute = hook
        self.generate_ok()
        self.assertEqual(observed, [[EXPECTED_NAME]])
        self.assertEqual(len(self.fake.tx_calls()), 1)

    def test_extension_from_content_type(self):
        cases = (
            (MP3, "audio/mpeg", ".mp3"),
            (MP3, "audio/mp3", ".mp3"),
            (b"OggS" + b"\x00" * 32, "audio/ogg", ".ogg"),
            (b"fLaC" + b"\x00" * 32, "audio/flac", ".flac"),
            (b"\x00\x00\x00\x18ftypM4A " + b"\x00" * 16, "audio/mp4", ".m4a"),
            (b"unknown-bytes", "", ".bin"),
        )
        for index, (body, content_type, suffix) in enumerate(cases):
            self.queue_audio(body, content_type)
            result = music.generate(f"case {index}", seconds=10)
            self.assertTrue(result["file"].endswith(suffix), (content_type, result["file"]))
        self.assertEqual(len(self.fake.assets), len(cases))

    def test_magic_bytes_drive_the_extension_without_a_usable_content_type(self):
        self.queue_audio(MP3, "application/octet-stream")
        result = music.generate("mp3 magic")
        self.assertTrue(result["file"].endswith(".mp3"))

    def test_wav_magic_wins_for_octet_stream(self):
        self.queue_audio(WAV, "application/octet-stream")
        self.assertTrue(music.generate("wav magic")["file"].endswith(".wav"))

    def test_empty_body_is_refused(self):
        self.queue_audio(b"", "audio/wav")
        with self.assertRaises(music.MusicRequestError):
            music.generate(BRIEF)
        self.assertEqual(self.media_files(), [])
        self.assertEqual(self.fake.assets, {})
        self.assertEqual(self.fake.usage, [])

    def test_declared_content_length_over_cap_is_refused(self):
        self.queue_audio(
            b"x", "audio/wav", headers={"Content-Length": str(music.MAX_DOWNLOAD_BYTES + 1)}
        )
        with self.assertRaises(music.MusicRequestError) as ctx:
            music.generate(BRIEF)
        self.assertIn("cap", str(ctx.exception))
        self.assertEqual(self.media_files(), [])

    def test_streamed_body_over_cap_leaves_no_file(self):
        with mock.patch.object(music, "MAX_DOWNLOAD_BYTES", 1024):
            self.queue_audio(b"x" * 4096, "audio/wav", chunk_size=512)
            with self.assertRaises(music.MusicRequestError):
                music.generate(BRIEF)
        self.assertEqual(self.media_files(), [])
        self.assertEqual(self.fake.assets, {})

    def test_non_2xx_status_is_refused(self):
        self.queue_audio(WAV, "audio/wav", status=503)
        with self.assertRaises(music.MusicRequestError) as ctx:
            music.generate(BRIEF)
        self.assertIn("503", str(ctx.exception))

    def test_2xx_statuses_are_accepted(self):
        self.queue_audio(WAV, "audio/wav", status=202)
        self.assertIn("asset_id", music.generate(BRIEF))

    def test_http_error_is_a_typed_request_error(self):
        self.urlopen.error = urllib.error.HTTPError(
            f"{MUSIC_BASE}/generate", 500, "Internal Server Error", {}, io.BytesIO(b"")
        )
        with self.assertRaises(music.MusicRequestError) as ctx:
            music.generate(BRIEF)
        self.assertIn("500", str(ctx.exception))
        self.assertEqual(self.media_files(), [])

    def test_network_error_and_timeout_are_typed(self):
        for error in (urllib.error.URLError("connection refused"), TimeoutError()):
            self.urlopen.error = error
            with self.assertRaises(music.MusicRequestError, msg=repr(error)):
                music.generate(BRIEF)
        self.assertEqual(self.media_files(), [])

    def test_error_text_scrubs_the_api_key_and_url_tokens(self):
        self.configure_key()
        self.urlopen.error = urllib.error.URLError(
            f"upstream said no for {MUSIC_BASE}/generate?token=SEKRET-TOKEN {MUSIC_KEY}"
        )
        with self.assertRaises(music.MusicRequestError) as ctx:
            music.generate(BRIEF)
        message = str(ctx.exception)
        self.assertNotIn(MUSIC_KEY, message)
        self.assertNotIn("SEKRET-TOKEN", message)
        self.assertNotIn("?token=", message)

    def test_body_read_failure_is_typed(self):
        self.urlopen.responses.append(
            FakeResponse(
                b"", content_type="audio/wav",
                read_error=http.client.IncompleteRead(b"partial"),
            )
        )
        with self.assertRaises(music.MusicRequestError):
            music.generate(BRIEF)
        self.assertEqual(self.media_files(), [])
        self.assertEqual(self.fake.assets, {})

    def test_write_failure_is_typed_and_leaves_no_file(self):
        self.queue_audio()
        with mock.patch.object(music, "_write_atomic", side_effect=OSError("disk full")):
            with self.assertRaises(music.MusicRequestError):
                music.generate(BRIEF)
        self.assertEqual(self.media_files(), [])
        self.assertEqual(self.fake.assets, {})

    def test_scrub_redacts_urls_and_the_key(self):
        self.configure_key()
        scrubbed = music._scrub(
            f"x {MUSIC_BASE}/files/a.wav?token=SEKRET {MUSIC_KEY}\ny"
        )
        self.assertNotIn("SEKRET", scrubbed)
        self.assertNotIn(MUSIC_KEY, scrubbed)
        self.assertNotIn("?token=", scrubbed)
        self.assertNotIn("\n", scrubbed)


# =========================================================================== JSON url lane
class JsonUrlTests(_Base):
    def test_json_url_then_download(self):
        self.queue_json({"url": f"{MUSIC_BASE}/files/track.wav"})
        self.queue_audio(WAV, "audio/wav")
        result = music.generate(BRIEF)

        self.assertEqual(len(self.urlopen.calls), 2)
        download = self.urlopen.calls[1]
        self.assertEqual(download["url"], f"{MUSIC_BASE}/files/track.wav")
        self.assertEqual(download["method"], "GET")
        self.assertEqual(download["timeout"], music.MUSIC_TIMEOUT)
        self.assertEqual(header(download, "Accept"), "audio/*, application/octet-stream")
        self.assertIsNone(download["data"])
        self.assertTrue(result["file"].endswith(".wav"))

    def test_relative_url_is_resolved_against_music_url(self):
        self.queue_json({"url": "/files/track.wav"})
        self.queue_audio(WAV)
        music.generate(BRIEF)
        self.assertEqual(self.urlopen.calls[1]["url"], f"{MUSIC_BASE}/files/track.wav")

    def test_json_without_content_type_still_works_when_it_looks_like_json(self):
        self.urlopen.responses.append(
            FakeResponse(json.dumps({"url": f"{MUSIC_BASE}/f/a.wav"}).encode(), content_type=None)
        )
        self.queue_audio(WAV)
        music.generate(BRIEF)
        self.assertEqual(self.urlopen.calls[1]["url"], f"{MUSIC_BASE}/f/a.wav")

    def test_invalid_json_body_is_refused(self):
        self.urlopen.responses.append(FakeResponse(b"{not json", content_type="application/json"))
        with self.assertRaises(music.MusicRequestError):
            music.generate(BRIEF)
        self.assertEqual(self.media_files(), [])

    def test_json_without_url_is_refused(self):
        for payload in ({}, {"url": ""}, {"url": None}, {"audio": "x"}):
            self.queue_json(payload)
            with self.assertRaises(music.MusicRequestError, msg=repr(payload)):
                music.generate(BRIEF)
        self.assertEqual(self.media_files(), [])

    def test_json_non_object_is_refused(self):
        self.queue_json(body=b'[{"url": "http://x/y.wav"}]')
        with self.assertRaises(music.MusicRequestError):
            music.generate(BRIEF)

    def test_json_url_must_be_plain_http(self):
        for bad in ("file:///etc/passwd", "javascript:alert(1)", "ftp://ace-step/x.wav"):
            self.queue_json({"url": bad})
            with self.assertRaises(music.MusicRequestError, msg=bad):
                music.generate(BRIEF)
        self.assertEqual(len(self.urlopen.calls), 3)  # only the three POSTs, no downloads

    def test_key_is_not_forwarded_to_a_foreign_download_host(self):
        self.configure_key()
        self.queue_json({"url": "http://other.example/track.wav"})
        self.queue_audio(WAV)
        music.generate(BRIEF)
        self.assertEqual(self.urlopen.calls[1]["url"], "http://other.example/track.wav")
        self.assertIsNone(header(self.urlopen.calls[1], "Authorization"))

    def test_key_is_forwarded_to_the_configured_origin(self):
        self.configure_key()
        self.queue_json({"url": f"{MUSIC_BASE}/files/track.wav"})
        self.queue_audio(WAV)
        music.generate(BRIEF)
        self.assertEqual(
            header(self.urlopen.calls[1], "Authorization"), f"Bearer {MUSIC_KEY}"
        )

    def test_download_body_read_failure_is_typed(self):
        self.queue_json({"url": f"{MUSIC_BASE}/files/track.wav"})
        self.urlopen.responses.append(
            FakeResponse(b"", content_type="audio/wav", read_error=OSError("reset by peer"))
        )
        with self.assertRaises(music.MusicRequestError):
            music.generate(BRIEF)
        self.assertEqual(self.media_files(), [])


# =========================================================================== idempotency
class IdempotencyTests(_Base):
    def test_identical_request_reuses_the_existing_asset(self):
        first = self.generate_ok()
        calls_before = len(self.urlopen.calls)
        second = music.generate(BRIEF)

        self.assertTrue(second["reused"])
        self.assertEqual(second["asset_id"], first["asset_id"])
        self.assertEqual(second["file"], first["file"])
        self.assertEqual(len(self.urlopen.calls), calls_before)  # no extra network
        self.assertEqual(len(self.fake.assets), 1)
        self.assertEqual(len(self.fake.usage), 1)
        self.assertEqual(len(self.fake.tx_calls()), 1)

    def test_reuse_matches_on_normalised_brief_and_duration(self):
        first = self.generate_ok("driving synthwave bed,  90 bpm")
        second = music.generate("  driving   synthwave bed, 90 bpm ")
        self.assertTrue(second["reused"])
        self.assertEqual(second["file"], first["file"])

    def test_reuse_query_is_parameterized_and_workspace_pinned(self):
        self.generate_ok()
        music.generate(BRIEF)
        query = [call for call in self.fake.calls if call["kind"] == "query"][0]
        self.assertEqual(query["ws"], WORKSPACE)
        self.assertEqual(placeholders(query["raw_sql"]), len(query["params"]))
        self.assertEqual(query["params"], (provenance.prompt_sha256(BRIEF), "ace-step"))
        self.assertNotIn("workspace_id", query["sql"])  # legacy asset table has no tenant column

    def test_identical_request_regenerates_when_the_file_is_gone(self):
        first = self.generate_ok()
        (pathlib.Path(self.media) / first["file"]).unlink()
        self.queue_audio(WAV)
        second = music.generate(BRIEF)
        self.assertFalse(second["reused"])
        self.assertNotEqual(second["asset_id"], first["asset_id"])
        self.assertTrue((pathlib.Path(self.media) / first["file"]).is_file())

    def test_a_different_duration_regenerates(self):
        first = self.generate_ok(seconds=30)
        self.queue_audio(WAV)
        second = music.generate(BRIEF, seconds=31)
        self.assertFalse(second["reused"])
        self.assertNotEqual(second["file"], first["file"])
        self.assertEqual(second["seconds"], 31)

    def test_force_regenerates_the_same_file_with_a_new_row(self):
        first = self.generate_ok()
        self.queue_audio(WAV)
        second = music.generate(BRIEF, force=True)
        self.assertFalse(second["reused"])
        self.assertEqual(second["file"], first["file"])
        self.assertNotEqual(second["asset_id"], first["asset_id"])
        self.assertEqual(len(self.urlopen.calls), 2)
        self.assertEqual(len(self.fake.assets), 2)

    def test_deterministic_file_name_is_the_documented_hash(self):
        self.assertEqual(
            music._content_digest(BRIEF, 30),
            hashlib.sha256(f"{BRIEF}|30".encode("utf-8")).hexdigest(),
        )
        self.assertEqual(
            music._content_digest("a  b", 10), music._content_digest("a b", 10)
        )
        self.assertNotEqual(
            music._content_digest("a b", 10), music._content_digest("a b", 11)
        )


# =========================================================================== DB writes
class PersistenceTests(_Base):
    def test_usage_entry_uses_the_allowed_vocabulary(self):
        self.generate_ok(seconds=42)
        self.assertEqual(len(self.fake.usage), 1)
        params = self.fake.usage[0]
        self.assertEqual(
            params,
            (WORKSPACE, "other", "second", 42, "local", "ace-step"),
        )

    def test_usage_row_is_inserted_in_the_same_transaction_as_the_asset(self):
        self.generate_ok()
        self.assertEqual(len(self.fake.tx_calls()), 1)
        kinds = [
            normalise(call["sql"]).split()[0]
            for call in self.fake.statements()
            if call["kind"] == "cursor"
        ]
        self.assertEqual(kinds, ["insert", "update", "insert"])

    def test_asset_insert_and_provenance_are_parameterized(self):
        self.generate_ok()
        cursor_calls = [call for call in self.fake.statements() if call["kind"] == "cursor"]
        asset_insert = cursor_calls[0]
        provenance_update = cursor_calls[1]
        for call in (asset_insert, provenance_update):
            self.assertEqual(placeholders(call["raw_sql"]), len(call["params"]), call["sql"][:100])
            self.assertNotIn(BRIEF, call["sql"])

    def test_sql_is_ddl_free_and_never_touches_content_version(self):
        self.generate_ok()
        banned = ("create ", "alter ", "drop ", "truncate", "delete ", "grant ")
        for call in self.fake.statements():
            for word in banned:
                self.assertNotIn(word, call["sql"], call["sql"][:100])
            self.assertNotIn("content_version", call["sql"])

    def test_db_failure_removes_the_new_file_and_reports(self):
        self.queue_audio()
        self.fake.fail_execute = True
        with self.assertRaises(RuntimeError):
            music.generate(BRIEF)
        self.assertEqual(self.media_files(), [])

    def test_db_failure_keeps_a_preexisting_file(self):
        existing = pathlib.Path(self.media) / EXPECTED_NAME
        existing.write_bytes(b"older track")
        self.queue_audio()
        self.fake.fail_execute = True
        with self.assertRaises(RuntimeError):
            music.generate(BRIEF)
        self.assertTrue(existing.is_file())

    def test_usage_row_is_not_written_when_reusing(self):
        self.generate_ok()
        music.generate(BRIEF)
        self.assertEqual(len(self.fake.usage), 1)


# =========================================================================== logging
class LoggingTests(_Base):
    def test_success_log_names_the_file_but_not_the_brief_or_key(self):
        self.configure_key()
        with self.assertLogs("music", level="INFO") as captured:
            self.generate_ok(brief="SECRET-BRIEF-MARKER synthwave")
        output = "\n".join(captured.output)
        self.assertIn("music_", output)
        self.assertNotIn("SECRET-BRIEF-MARKER", output)
        self.assertNotIn(MUSIC_KEY, output)
        self.assertNotIn(MUSIC_BASE, output)


# =========================================================================== comfy constants
class ComfyConstantsTests(unittest.TestCase):
    def test_poll_deadline_is_600_not_the_image_paths_300(self):
        self.assertEqual(music.COMFY_POLL_DEADLINE, 600.0)
        self.assertEqual(music.COMFY_POLL_INTERVAL, 3.0)
        self.assertEqual(music.COMFY_REQUEST_TIMEOUT, 60.0)

    def test_checkpoint_and_model_names(self):
        self.assertEqual(music.COMFY_CHECKPOINT, "ace_step_v1_3.5b.safetensors")
        self.assertEqual(music.COMFY_MODEL, "ace-step-v1-3.5b")
        self.assertEqual(music.COMFY_CLIENT_ID, "factory")
        self.assertEqual(music.BACKEND_COMFYUI, "comfyui")

    def test_lock_is_a_threading_lock(self):
        self.assertIsInstance(music.COMFY_LOCK, type(threading.Lock()))

    def test_workflow_defaults(self):
        workflow = music.COMFY_WORKFLOW
        self.assertEqual(set(workflow), {
            "checkpoint", "model_sampling", "tonemap", "latent_cfg", "text_encode",
            "negative_zero_out", "empty_latent", "sampler", "vae_decode", "save_audio",
        })
        self.assertEqual(workflow["text_encode"]["inputs"]["lyrics"], "[inst]")
        self.assertEqual(workflow["empty_latent"]["inputs"]["seconds"], 10.0)
        self.assertEqual(workflow["sampler"]["inputs"]["seed"], 42)
        self.assertEqual(workflow["sampler"]["inputs"]["steps"], 30)
        self.assertEqual(
            workflow["save_audio"]["inputs"]["filename_prefix"], "music/ace-step"
        )

    @unittest.skipUnless(WORKFLOW_PATH.is_file(), "committed workflow artifact not in this checkout")
    def test_inline_workflow_matches_the_committed_artifact(self):
        committed = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
        self.assertEqual(music.COMFY_WORKFLOW, committed)


# =========================================================================== comfy requests
class ComfyGenerateTests(_ComfyBase):
    def test_submit_request_shape_and_overrides(self):
        self.arrange_success()
        music.generate(BRIEF, seconds=12, seed=7, steps=25, lyrics="[verse] hello")

        prompt_call = self.urlopen.calls[0]
        self.assertEqual(prompt_call["url"], f"{COMFY_BASE}/prompt")
        self.assertEqual(prompt_call["method"], "POST")
        self.assertEqual(header(prompt_call, "Content-Type"), "application/json")
        self.assertEqual(header(prompt_call, "Accept"), "application/json")
        self.assertEqual(prompt_call["timeout"], music.COMFY_REQUEST_TIMEOUT)
        self.assertIsNone(header(prompt_call, "Authorization"))

        envelope = json.loads(prompt_call["data"].decode("utf-8"))
        self.assertEqual(set(envelope), {"prompt", "client_id"})
        self.assertEqual(envelope["client_id"], "factory")
        workflow = envelope["prompt"]
        self.assertEqual(set(workflow), set(music.COMFY_WORKFLOW))
        self.assertEqual(workflow["text_encode"]["inputs"]["tags"], BRIEF)
        self.assertEqual(workflow["text_encode"]["inputs"]["lyrics"], "[verse] hello")
        self.assertEqual(workflow["empty_latent"]["inputs"]["seconds"], 12.0)
        self.assertEqual(workflow["sampler"]["inputs"]["seed"], 7)
        self.assertEqual(workflow["sampler"]["inputs"]["steps"], 25)
        self.assertEqual(workflow["checkpoint"]["inputs"]["ckpt_name"], music.COMFY_CHECKPOINT)
        self.assertEqual(workflow["save_audio"]["inputs"]["audio"], ["vae_decode", 0])

    def test_defaults_are_seed_42_steps_30_inst(self):
        self.arrange_success()
        music.generate(BRIEF, seconds=10)
        workflow = json.loads(self.urlopen.calls[0]["data"].decode("utf-8"))["prompt"]
        self.assertEqual(workflow["text_encode"]["inputs"]["lyrics"], music.DEFAULT_LYRICS)
        self.assertEqual(workflow["sampler"]["inputs"]["seed"], music.DEFAULT_SEED)
        self.assertEqual(workflow["sampler"]["inputs"]["steps"], music.DEFAULT_STEPS)

    def test_template_is_not_mutated(self):
        before = copy.deepcopy(music.COMFY_WORKFLOW)
        self.arrange_success()
        music.generate("a different brief entirely", seconds=10)
        self.assertEqual(music.COMFY_WORKFLOW, before)
        self.assertEqual(music.build_comfy_workflow("x", "[inst]", 1, 1, 1)["text_encode"]["inputs"]["tags"], "x")
        self.assertEqual(music.COMFY_WORKFLOW, before)

    def test_history_request_shape(self):
        self.arrange_success()
        music.generate(BRIEF, seconds=10)
        history_call = self.urlopen.calls[1]
        self.assertEqual(history_call["url"], f"{COMFY_BASE}/history/{COMFY_PROMPT_ID}")
        self.assertEqual(history_call["method"], "GET")
        self.assertEqual(header(history_call, "Accept"), "application/json")
        self.assertEqual(history_call["timeout"], music.COMFY_REQUEST_TIMEOUT)
        self.assertIsNone(history_call["data"])
        self.assertIsNone(header(history_call, "Authorization"))

    def test_poll_retries_with_the_documented_interval(self):
        self.output_path()
        self.queue_prompt()
        self.queue_history()  # still running: ComfyUI answers {}
        self.queue_history(self.success_entry())
        slept: list[float] = []
        with mock.patch.object(music, "_sleep", slept.append):
            music.generate(BRIEF, seconds=10)
        self.assertEqual(slept, [music.COMFY_POLL_INTERVAL])
        self.assertEqual(len(self.urlopen.calls), 3)  # prompt + 2 history reads

    def test_deadline_exceeded_raises_and_names_600_seconds(self):
        self.output_path()
        self.queue_prompt()
        self.queue_history()
        ticks = iter([0.0, 0.0, 700.0])
        with mock.patch.object(music, "_clock", lambda: next(ticks)):
            with mock.patch.object(music, "_sleep", lambda seconds: None):
                with self.assertRaises(music.MusicRequestError) as ctx:
                    music.generate(BRIEF, seconds=10)
        self.assertIn("600", str(ctx.exception))
        self.assertEqual(len(self.urlopen.calls), 2)  # prompt + one history read
        self.assertEqual(self.media_files(), [])
        self.assertEqual(self.fake.assets, {})

    def test_prompt_node_errors_are_rejected(self):
        self.queue_prompt({"prompt_id": COMFY_PROMPT_ID, "node_errors": {"save_audio": {"error": "bad"}}})
        with self.assertRaises(music.MusicRequestError) as ctx:
            music.generate(BRIEF, seconds=10)
        self.assertIn("rejected", str(ctx.exception))
        self.assertEqual(len(self.urlopen.calls), 1)  # never polls a rejected graph

    def test_prompt_without_prompt_id_is_rejected(self):
        self.queue_prompt({"number": 1})
        with self.assertRaises(music.MusicRequestError):
            music.generate(BRIEF, seconds=10)

    def test_prompt_http_error_is_typed(self):
        self.urlopen.error = urllib.error.HTTPError(
            f"{COMFY_BASE}/prompt", 500, "boom", {}, io.BytesIO(b"")
        )
        self.urlopen.error_call = 0
        with self.assertRaises(music.MusicRequestError) as ctx:
            music.generate(BRIEF, seconds=10)
        self.assertIn("500", str(ctx.exception))

    def test_history_http_error_is_typed(self):
        self.queue_prompt()
        self.urlopen.error = urllib.error.HTTPError(
            f"{COMFY_BASE}/history/x", 503, "busy", {}, io.BytesIO(b"")
        )
        self.urlopen.error_call = 1
        with self.assertRaises(music.MusicRequestError) as ctx:
            music.generate(BRIEF, seconds=10)
        self.assertIn("503", str(ctx.exception))

    def test_history_non_json_is_typed(self):
        self.queue_prompt()
        self.queue_history(body=b"<html>oops</html>")
        with self.assertRaises(music.MusicRequestError):
            music.generate(BRIEF, seconds=10)

    def test_history_unexpected_shape_is_typed(self):
        self.queue_prompt()
        self.queue_history(payload=[])
        with self.assertRaises(music.MusicRequestError):
            music.generate(BRIEF, seconds=10)


# =========================================================================== comfy output
class ComfyOutputTests(_ComfyBase):
    def test_success_copies_flac_and_records_provenance_and_usage(self):
        source = self.arrange_success()
        result = music.generate(BRIEF, seconds=10)

        expected = self.expected_filename()
        self.assertEqual(set(result), RETURN_KEYS)
        self.assertEqual(result["file"], expected)
        self.assertEqual(result["model"], "ace-step-v1-3.5b")
        self.assertEqual(result["licence"], "lab-owned")
        self.assertEqual(result["seconds"], 10)
        self.assertFalse(result["reused"])
        self.assertEqual(result["url"], f"/media/{expected}")

        media_path = pathlib.Path(self.media) / expected
        self.assertTrue(media_path.is_file())
        self.assertEqual(media_path.read_bytes(), FLAC)
        self.assertEqual(self.media_files(), [expected])  # no .part left behind
        self.assertTrue(source.is_file())  # the read-only source is untouched

        row = self.fake.assets[1]
        self.assertEqual(row["prompt"], BRIEF)
        self.assertEqual(row["file"], expected)
        self.assertEqual(row["model"], "ace-step-v1-3.5b")
        self.assertEqual(row["licence"], "lab-owned")
        self.assertIsNone(row["source_url"])
        self.assertEqual(row["prompt_sha256"], provenance.prompt_sha256(BRIEF))
        self.assertEqual(
            self.fake.usage, [(WORKSPACE, "other", "second", 10, "local", "ace-step")]
        )
        self.assertEqual(len(self.fake.tx_calls()), 1)

    def test_output_subfolder_is_honoured(self):
        self.arrange_success(filename="track_00007_.flac", subfolder="music2")
        self.assertIn("asset_id", music.generate(BRIEF, seconds=10))
        self.assertEqual(self.media_files(), [self.expected_filename()])

    def test_nested_output_subfolder_is_honoured(self):
        self.arrange_success(filename="track.flac", subfolder="music/nested")
        self.assertIn("asset_id", music.generate(BRIEF, seconds=10))

    def test_empty_output_subfolder_reads_from_the_mount_root(self):
        self.arrange_success(filename="root.flac", subfolder="")
        self.assertIn("asset_id", music.generate(BRIEF, seconds=10))
        self.assertEqual(self.media_files(), [self.expected_filename()])

    def test_output_uses_the_audio_key_not_images(self):
        self.queue_prompt()
        entry = self.success_entry()
        entry["outputs"]["save_audio"]["images"] = entry["outputs"]["save_audio"].pop("audio")
        self.queue_history(entry)
        with self.assertRaises(music.MusicRequestError) as ctx:
            music.generate(BRIEF, seconds=10)
        self.assertIn("audio", str(ctx.exception))
        self.assertEqual(self.media_files(), [])
        self.assertEqual(self.fake.assets, {})

    def test_missing_save_audio_node_is_rejected(self):
        self.queue_prompt()
        self.queue_history({"outputs": {"other_node": {}}})
        with self.assertRaises(music.MusicRequestError):
            music.generate(BRIEF, seconds=10)

    def test_filename_traversal_is_rejected(self):
        self.queue_prompt()
        self.queue_history(self.success_entry(filename="../../etc/passwd"))
        with self.assertRaises(music.MusicRequestError):
            music.generate(BRIEF, seconds=10)
        self.assertEqual(self.media_files(), [])

    def test_subfolder_traversal_is_rejected(self):
        self.queue_prompt()
        self.queue_history(self.success_entry(subfolder="../evil"))
        with self.assertRaises(music.MusicRequestError):
            music.generate(BRIEF, seconds=10)
        self.assertEqual(self.media_files(), [])

    def test_missing_output_file_under_the_mount_is_typed(self):
        self.queue_prompt()
        self.queue_history(self.success_entry(filename="ghost.flac"))
        with self.assertRaises(music.MusicRequestError) as ctx:
            music.generate(BRIEF, seconds=10)
        self.assertIn("/comfy-output", str(ctx.exception))
        self.assertEqual(self.media_files(), [])
        self.assertEqual(self.fake.assets, {})

    def test_oversized_output_file_is_refused(self):
        self.output_path(data=b"x" * 2048)
        self.queue_prompt()
        self.queue_history(self.success_entry())
        with mock.patch.object(music, "MAX_DOWNLOAD_BYTES", 1024):
            with self.assertRaises(music.MusicRequestError) as ctx:
                music.generate(BRIEF, seconds=10)
        self.assertIn("cap", str(ctx.exception))
        self.assertEqual(self.media_files(), [])
        self.assertEqual(self.fake.assets, {})

    def test_empty_output_file_is_refused(self):
        self.output_path(data=b"")
        self.queue_prompt()
        self.queue_history(self.success_entry())
        with self.assertRaises(music.MusicRequestError):
            music.generate(BRIEF, seconds=10)
        self.assertEqual(self.media_files(), [])

    def test_history_status_error_is_typed_without_creating_files(self):
        self.output_path()
        self.queue_prompt()
        self.queue_history(self.success_entry(status="error", completed=True))
        with self.assertRaises(music.MusicRequestError) as ctx:
            music.generate(BRIEF, seconds=10)
        self.assertIn("failed", str(ctx.exception))
        self.assertEqual(self.media_files(), [])
        self.assertEqual(self.fake.assets, {})

    def test_completed_false_without_success_keeps_polling(self):
        self.output_path()
        self.queue_prompt()
        self.queue_history(self.success_entry(status="in_progress", completed=False))
        self.queue_history(self.success_entry())
        with mock.patch.object(music, "_sleep", lambda seconds: None):
            result = music.generate(BRIEF, seconds=10)
        self.assertIn("asset_id", result)
        self.assertEqual(len(self.urlopen.calls), 3)


# =========================================================================== comfy idempotency
class ComfyIdempotencyTests(_ComfyBase):
    def test_identical_request_reuses_without_network(self):
        self.arrange_success()
        first = music.generate(BRIEF, seconds=10)
        calls_before = len(self.urlopen.calls)
        second = music.generate(BRIEF, seconds=10)

        self.assertTrue(second["reused"])
        self.assertEqual(second["asset_id"], first["asset_id"])
        self.assertEqual(second["file"], first["file"])
        self.assertEqual(second["model"], "ace-step-v1-3.5b")
        self.assertEqual(len(self.urlopen.calls), calls_before)  # no new generation
        self.assertEqual(len(self.fake.assets), 1)
        self.assertEqual(len(self.fake.usage), 1)
        self.assertEqual(len(self.fake.tx_calls()), 1)

    def test_force_regenerates_the_same_file(self):
        self.arrange_success()
        first = music.generate(BRIEF, seconds=10)
        self.arrange_success()
        second = music.generate(BRIEF, seconds=10, force=True)
        self.assertFalse(second["reused"])
        self.assertEqual(second["file"], first["file"])
        self.assertNotEqual(second["asset_id"], first["asset_id"])
        self.assertEqual(len(self.urlopen.calls), 4)  # two prompt+poll pairs
        self.assertEqual(len(self.fake.assets), 2)

    def test_different_seed_regenerates_with_a_different_hash(self):
        self.arrange_success()
        first = music.generate(BRIEF, seconds=10)
        self.arrange_success()
        second = music.generate(BRIEF, seconds=10, seed=7)
        self.assertFalse(second["reused"])
        self.assertNotEqual(second["file"], first["file"])
        self.assertEqual(
            second["file"], self.expected_filename(seed=7)
        )

    def test_different_steps_and_lyrics_change_the_hash(self):
        base = music._comfy_digest(BRIEF, "[inst]", 10, 30, 42)
        self.assertNotEqual(base, music._comfy_digest(BRIEF, "[inst]", 10, 31, 42))
        self.assertNotEqual(base, music._comfy_digest(BRIEF, "[verse] x", 10, 30, 42))
        self.assertNotEqual(base, music._comfy_digest(BRIEF, "[inst]", 11, 30, 42))
        self.assertNotEqual(base, music._comfy_digest(BRIEF, "[inst]", 10, 30, 43))

    def test_filename_is_the_hash12_of_the_request(self):
        self.arrange_success()
        result = music.generate(BRIEF, seconds=10)
        expected = self.expected_filename()
        self.assertEqual(result["file"], expected)
        prefix = result["file"][len("music_"):-len(".flac")]
        self.assertEqual(len(prefix), 12)
        self.assertEqual(prefix, music._comfy_digest(BRIEF, LYRICS, 10, 30, 42)[:12])

    def test_reuse_requires_the_file_to_still_exist(self):
        self.arrange_success()
        first = music.generate(BRIEF, seconds=10)
        (pathlib.Path(self.media) / first["file"]).unlink()
        self.arrange_success()
        second = music.generate(BRIEF, seconds=10)
        self.assertFalse(second["reused"])
        self.assertNotEqual(second["asset_id"], first["asset_id"])
        self.assertTrue((pathlib.Path(self.media) / first["file"]).is_file())

    def test_reuse_query_is_parameterized_and_uses_the_comfy_model(self):
        self.arrange_success()
        music.generate(BRIEF, seconds=10)
        calls_before = len(self.urlopen.calls)
        music.generate(BRIEF, seconds=10)
        self.assertEqual(len(self.urlopen.calls), calls_before)
        query = [call for call in self.fake.calls if call["kind"] == "query"][0]
        self.assertEqual(query["ws"], WORKSPACE)
        self.assertEqual(query["params"], (provenance.prompt_sha256(BRIEF), "ace-step-v1-3.5b"))
        self.assertEqual(placeholders(query["raw_sql"]), len(query["params"]))
        self.assertNotIn("workspace_id", query["sql"])  # legacy asset table has no tenant column

    def test_lock_wraps_submit_and_poll(self):
        self.arrange_success()
        lock = RecordingLock()
        self.urlopen.lock = lock
        with mock.patch.object(music, "COMFY_LOCK", lock):
            music.generate(BRIEF, seconds=10)
        self.assertEqual(lock.entries, 1)
        self.assertEqual(lock.exits, 1)
        self.assertEqual(lock.depth, 0)
        self.assertEqual(len(self.urlopen.calls), 2)
        self.assertEqual(self.urlopen.lock_held, [True, True])

    def test_comfy_sql_is_parameterized_ddl_free_and_never_touches_content_version(self):
        self.arrange_success()
        music.generate(BRIEF, seconds=10)
        cursor_calls = [call for call in self.fake.statements() if call["kind"] == "cursor"]
        self.assertEqual(
            [normalise(call["sql"]).split()[0] for call in cursor_calls],
            ["insert", "update", "insert"],
        )
        banned = ("create ", "alter ", "drop ", "truncate", "delete ", "grant ")
        for call in self.fake.statements():
            for word in banned:
                self.assertNotIn(word, call["sql"], call["sql"][:100])
            self.assertNotIn("content_version", call["sql"])
            self.assertNotIn(BRIEF, call["sql"])
            self.assertEqual(placeholders(call["raw_sql"]), len(call["params"]), call["sql"][:100])

    def test_db_failure_removes_the_new_copy(self):
        self.arrange_success()
        self.fake.fail_execute = True
        with self.assertRaises(RuntimeError):
            music.generate(BRIEF, seconds=10)
        self.assertEqual(self.media_files(), [])

    def test_db_failure_keeps_a_preexisting_file(self):
        existing = pathlib.Path(self.media) / self.expected_filename()
        existing.write_bytes(b"older track")
        self.arrange_success()
        self.fake.fail_execute = True
        with self.assertRaises(RuntimeError):
            music.generate(BRIEF, seconds=10)
        self.assertTrue(existing.is_file())

    def test_success_log_has_no_brief_or_backend_url(self):
        self.arrange_success()
        with self.assertLogs("music", level="INFO") as captured:
            music.generate("SECRET-BRIEF-MARKER synthwave", seconds=10)
        output = "\n".join(captured.output)
        self.assertIn("music_", output)
        self.assertNotIn("SECRET-BRIEF-MARKER", output)
        self.assertNotIn(COMFY_BASE, output)


# =========================================================================== media dir
class MediaDirTests(unittest.TestCase):
    def test_media_dir_wins_over_media(self):
        with mock.patch.dict(os.environ, {"MEDIA_DIR": "/srv/media-a", "MEDIA": "/srv/media-b"}):
            self.assertEqual(music.media_dir(), pathlib.Path("/srv/media-a"))

    def test_media_used_when_media_dir_absent(self):
        with mock.patch.dict(os.environ, {"MEDIA": "/srv/media-b"}):
            os.environ.pop("MEDIA_DIR", None)
            self.assertEqual(music.media_dir(), pathlib.Path("/srv/media-b"))

    def test_default_is_media(self):
        with mock.patch.dict(os.environ, {"MEDIA_DIR": "", "MEDIA": ""}):
            self.assertEqual(music.media_dir(), pathlib.Path("/media"))

    def test_resolve_media_refuses_traversal(self):
        with mock.patch.dict(os.environ, {"MEDIA_DIR": tempfile.mkdtemp(prefix="music-root-")}):
            root = music.media_dir()
            self.assertEqual(music._resolve_media("music_x.wav"), root.resolve() / "music_x.wav")
            for bad in ("../escape.wav", "/etc/passwd", "a/b.wav", "..", "", "C:\\x.wav"):
                self.assertIsNone(music._resolve_media(bad), bad)


if __name__ == "__main__":
    unittest.main()
