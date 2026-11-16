"""Unit tests for render.py -- stdlib ``unittest`` only, fully hermetic.

Run from the app directory with::

    python -m unittest test_render -v

What is faked
-------------
* **psycopg** -- a stub module is registered before ``db`` is imported when the real driver is
  not installed (the host Python 3.13 has none). Every database call is then served by the
  in-memory ``FakeDB`` below via monkeypatching ``render.query`` / ``render.execute`` /
  ``render.tx``; no connection is ever opened.
* **HTTP** -- ``urllib.request.urlopen`` is replaced, so the TTS request is inspected (URL,
  method, JSON body, headers, timeout 120) and the audio comes from a real in-memory WAV
  built with the stdlib ``wave`` module. No network, no running TTS container.
* **subprocess** -- ``subprocess.run`` is replaced. ffmpeg/ffprobe never execute: the fake
  writes a placeholder artefact where ffmpeg would have written one and records every argv
  list. The tests assert the argv *content*: ``-shortest``, ``scale=1080:1920``,
  ``pad=1080:1920``, ``concat``, h264/aac, the audio path and the output path, and that the
  call is an argv list with no ``shell=True``.
* **MEDIA** -- every test gets a fresh temporary directory via ``MEDIA_DIR``; nothing outside
  it is read or written. The script text used as a fixture carries a unique marker so the
  tests can prove it never reaches an argv, the stored meta, or a log line.

Covers: registration; the happy path (producing -> review, meta.render, ledger, provenance,
thumbnail, single transaction); the exact ffmpeg argv shape; per-slide duration maths; TTS
request/defaults/api-key handling; TTS outage (retryable, status restored, no silent video);
missing script/status/assets/files; ffmpeg missing/non-zero/timeout; thumbnail best-effort;
idempotency and force; MP3 fallback through ffprobe; MEDIA traversal rejection; workspace
predicates on every content_version statement; no secret/script logging; enqueue_render and
render_status contracts.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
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
            RuntimeError("test_render: a real connection must never be opened")
        )
        sys.modules.setdefault("psycopg", psycopg_stub)
        sys.modules.setdefault("psycopg.rows", rows_stub)


_stub_psycopg_if_missing()

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import jobs  # noqa: E402  (after the psycopg stub)
import provenance  # noqa: E402
import render  # noqa: E402
from db import WS as WORKSPACE  # noqa: E402

CID = "7d3f9a4e-2b1c-4d6e-9f80-a1b2c3d4e5f6"
OTHER_CID = "2a1b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
JOB_ID = "3c2b1a09-8f7e-4d6c-b5a4-9382716048fe"
JOB_RETURNED = "9f8e7d6c-5b4a-4392-8170-605948372615"
#: Marker text: must never appear in an argv, a stored meta value, or a log line.
SCRIPT = "SECRET-SCRIPT-MARKER the owner approved this exact script about a lighthouse."
TITLE = "Launch video"


# --------------------------------------------------------------------------- fixtures
def make_wav(seconds: float = 2.0, rate: int = 24000) -> bytes:
    """A real PCM WAV built with the stdlib, so duration parsing is exercised for real."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x01\x00" * int(rate * seconds))
    return buffer.getvalue()


class FakeCompleted:
    """Stand-in for subprocess.CompletedProcess (only the fields render.py reads)."""

    def __init__(self, returncode: int = 0, stdout: bytes = b"", stderr: bytes = b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class FakeSubprocess:
    """Records every argv list; writes the artefacts ffmpeg would have written."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.video_returncode = 0
        self.video_stderr = b""
        self.thumbnail_returncode = 0
        self.probe_stdout = b"7.25\n"
        self.raise_for_ffmpeg: BaseException | None = None

    def __call__(self, argv, **kwargs):
        recorded = {"argv": list(argv), "kwargs": dict(kwargs)}
        self.calls.append(recorded)
        name = pathlib.PurePath(str(argv[0])).name.lower()
        if name.startswith("ffprobe"):
            return FakeCompleted(stdout=self.probe_stdout)
        if self.raise_for_ffmpeg is not None:
            raise self.raise_for_ffmpeg
        target = pathlib.Path(str(argv[-1]))
        target.parent.mkdir(parents=True, exist_ok=True)
        if "-frames:v" in argv:  # thumbnail run
            if self.thumbnail_returncode != 0:
                return FakeCompleted(returncode=self.thumbnail_returncode, stderr=b"no frame")
            target.write_bytes(b"\x89PNG\r\n\x1a\nthumbnail")
            return FakeCompleted()
        target.write_bytes(b"\x00\x00\x00\x18ftypmp42rendered")
        if self.video_returncode != 0:
            return FakeCompleted(returncode=self.video_returncode, stderr=self.video_stderr)
        return FakeCompleted()

    # -- readers ---------------------------------------------------------
    def video_calls(self) -> list[dict]:
        return [call for call in self.calls if "-frames:v" not in call["argv"]
                and not pathlib.PurePath(str(call["argv"][0])).name.lower().startswith("ffprobe")]

    def thumbnail_calls(self) -> list[dict]:
        return [call for call in self.calls if "-frames:v" in call["argv"]]

    def probe_calls(self) -> list[dict]:
        return [call for call in self.calls
                if pathlib.PurePath(str(call["argv"][0])).name.lower().startswith("ffprobe")]


class FakeResponse:
    def __init__(self, data: bytes, status: int = 200):
        self._data = data
        self.status = status

    def read(self) -> bytes:
        return self._data

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc_info) -> bool:
        return False


class FakeHTTP:
    """Replacement for urllib.request.urlopen: records the request, returns fixed audio."""

    def __init__(self, data: bytes | None = None):
        self.data = make_wav(2.0) if data is None else data
        self.status = 200
        self.error: BaseException | None = None
        self.calls: list[dict] = []

    def __call__(self, request, timeout=None):
        self.calls.append({"request": request, "timeout": timeout})
        if self.error is not None:
            raise self.error
        return FakeResponse(self.data, self.status)


class FakeCursor:
    def __init__(self, state: "FakeDB", ws: str):
        self._state = state
        self._ws = ws
        self._rows: list[dict] = []
        self.rowcount = -1

    def execute(self, sql, params=()):
        self._state.calls.append(("cursor", sql, tuple(params or ()), self._ws))
        self._rows, self.rowcount = self._state.dispatch(sql, tuple(params or ()), self._ws,
                                                         inside_tx=True)
        return None

    def fetchone(self):
        return dict(self._rows[0]) if self._rows else None

    def fetchall(self):
        return [dict(row) for row in self._rows]


class FakeDB:
    """In-memory stand-in for db.py covering exactly render.py's statements."""

    def __init__(self) -> None:
        self.content: dict[str, dict] = {}
        self.assets: dict[int, dict] = {}
        self.calls: list[tuple] = []
        self.content_writes: list[dict] = []
        self.asset_inserts: list[dict] = []
        self.provenance_updates: list[dict] = []
        self.usage_rows: list[dict] = []
        self.ops: list[str] = []
        self.transactions = 0
        self._next_asset_id = 900

    # -- patched db API --------------------------------------------------
    def query(self, ws, sql, params=()):
        self.calls.append(("query", sql, tuple(params or ()), ws))
        rows, _ = self.dispatch(sql, tuple(params or ()), ws)
        return [dict(row) for row in rows]

    def execute(self, ws, sql, params=()):
        self.calls.append(("execute", sql, tuple(params or ()), ws))
        _rows, rowcount = self.dispatch(sql, tuple(params or ()), ws)
        return rowcount

    @contextlib.contextmanager
    def tx(self, ws):
        self.transactions += 1
        cur = FakeCursor(self, ws)
        yield cur

    # -- statement dispatch ----------------------------------------------
    def dispatch(self, sql, params, ws, inside_tx: bool = False):
        text = " ".join(str(sql).split()).lower()
        if text.startswith("select id, workspace_id, title, script"):
            row = self.content.get(str(params[1]))
            return ([dict(row)] if row is not None else []), (1 if row is not None else 0)
        if text.startswith("select id, prompt, file"):
            wanted = list(params[0] or [])
            rows = [dict(self.assets[aid]) for aid in wanted if aid in self.assets]
            return rows, len(rows)
        if text.startswith("update content_version"):
            status, raw_patch, _ws, cid = params
            row = self.content.get(str(cid))
            if row is None:
                return [], 0
            row = dict(row)
            patch = json.loads(raw_patch)
            meta = dict(row.get("meta") or {})
            meta.update(patch)
            row["status"] = status
            row["meta"] = meta
            self.content[str(cid)] = row
            self.content_writes.append(
                {"status": status, "patch": patch, "cid": str(cid), "raw": raw_patch}
            )
            if inside_tx:
                self.ops.append(f"content:{status}")
            return [dict(row)], 1
        if text.startswith("insert into asset ("):
            label, file_name, width, height = params
            asset_id = self._next_asset_id
            self._next_asset_id += 1
            row = {
                "id": asset_id, "prompt": label, "file": file_name,
                "width": width, "height": height, "licence": None, "source_url": None,
                "model": None, "prompt_sha256": None,
            }
            self.assets[asset_id] = row
            self.asset_inserts.append(dict(row))
            if inside_tx:
                self.ops.append("asset-insert")
            return [{"id": asset_id}], 1
        if text.startswith("update asset"):
            model, licence, source_url, digest, asset_id = params
            row = self.assets.get(int(asset_id))
            if row is None:
                return [], 0
            row = dict(row)
            row.update(model=model, licence=licence, source_url=source_url,
                       prompt_sha256=digest or row.get("prompt_sha256"))
            self.assets[int(asset_id)] = row
            self.provenance_updates.append(dict(row))
            if inside_tx:
                self.ops.append("asset-provenance")
            return [{"model": model, "licence": licence, "source_url": source_url,
                     "prompt_sha256": digest}], 1
        if text.startswith("insert into usage_entry"):
            (ws_value, content_id, job_id, kind, unit, quantity,
             provider, model) = params
            self.usage_rows.append({
                "workspace_id": ws_value, "content_version_id": content_id, "job_id": job_id,
                "kind": kind, "unit": unit, "quantity": quantity,
                "provider": provider, "model": model,
            })
            if inside_tx:
                self.ops.append("usage-insert")
            return [], 1
        raise AssertionError(f"unexpected SQL reached the fake database: {text[:100]!r}")


class RenderTESTBase(unittest.TestCase):
    """Fresh MEDIA dir + fake DB/HTTP/subprocess for every test; no logging noise."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.media = pathlib.Path(self.tmp.name)

        env = mock.patch.dict(
            os.environ,
            {"MEDIA_DIR": str(self.media), "TTS_URL": "http://tts.test:8880"},
            clear=False,
        )
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("TTS_API_KEY", None)
        os.environ.pop("TTS_VOICE", None)
        os.environ.pop("MEDIA", None)

        # Keep the module logger quiet and capturable (NullHandler stops logging.lastResort).
        self._saved_handlers = list(render.log.handlers)
        render.log.handlers = [logging.NullHandler()]
        self.addCleanup(lambda: setattr(render.log, "handlers", self._saved_handlers))

        self.db = FakeDB()
        for name_patch in (
            mock.patch.object(render, "query", self.db.query),
            mock.patch.object(render, "execute", self.db.execute),
            mock.patch.object(render, "tx", self.db.tx),
        ):
            name_patch.start()
            self.addCleanup(name_patch.stop)

        self.http = FakeHTTP()
        http_patch = mock.patch("urllib.request.urlopen", self.http)
        http_patch.start()
        self.addCleanup(http_patch.stop)

        self.proc = FakeSubprocess()
        proc_patch = mock.patch.object(render.subprocess, "run", self.proc)
        proc_patch.start()
        self.addCleanup(proc_patch.stop)

        self.enqueued: list[dict] = []

        def fake_enqueue(kind, payload, run_after=None):
            self.enqueued.append({"kind": kind, "payload": dict(payload),
                                  "run_after": run_after})
            return JOB_RETURNED

        enqueue_patch = mock.patch.object(render.jobs, "enqueue", fake_enqueue)
        enqueue_patch.start()
        self.addCleanup(enqueue_patch.stop)

    # -- helpers ---------------------------------------------------------
    def capture_logs(self) -> list[str]:
        messages: list[str] = []

        class _Capture(logging.Handler):
            def emit(self, record):
                messages.append(record.getMessage())

        handler = _Capture()
        render.log.addHandler(handler)
        self.addCleanup(render.log.removeHandler, handler)
        return messages

    def arrange(
        self,
        *,
        status: str = "review",
        script: str = SCRIPT,
        title: str = TITLE,
        assets: tuple[tuple[int, str | None], ...] = ((11, "shot-a.png"), (12, "shot-b.png")),
        meta: dict | None = None,
        write_files: bool = True,
        content_id: str = CID,
    ) -> str:
        self.db.content[content_id] = {
            "id": content_id,
            "workspace_id": WORKSPACE,
            "title": title,
            "script": script,
            "channel": "youtube",
            "asset_ids": [asset_id for asset_id, _ in assets],
            "status": status,
            "meta": dict(meta or {}),
        }
        for asset_id, file_name in assets:
            self.db.assets[asset_id] = {
                "id": asset_id, "prompt": f"prompt {asset_id}", "file": file_name,
                "licence": "lab-owned", "model": "comfyui/realvis",
            }
            fixture = self.fixture_path(file_name)
            if write_files and fixture is not None:
                fixture.parent.mkdir(parents=True, exist_ok=True)
                fixture.write_bytes(b"\x89PNG\r\n\x1a\nfake-image")
        return content_id

    def fixture_path(self, file_name: str | None) -> pathlib.Path | None:
        """Where a legitimate fixture file goes; None for a traversal/absolute fixture name."""
        if not file_name:
            return None
        pure = pathlib.PurePosixPath(file_name.replace("\\", "/"))
        if pure.is_absolute() or ".." in pure.parts:
            return None
        return self.media / pathlib.Path(*pure.parts)

    def renders_dir(self) -> pathlib.Path:
        return self.media / "renders"

    def video_path(self) -> pathlib.Path:
        return self.renders_dir() / f"{CID}.mp4"

    def meta(self, content_id: str = CID) -> dict:
        return dict(self.db.content[content_id]["meta"])

    def content_sql_calls(self) -> list[tuple]:
        """Only statements that actually target the content_version table (not its FK columns)."""
        calls = []
        for call in self.db.calls:
            text = " ".join(str(call[1]).split()).lower()
            if text.startswith("select id, workspace_id, title, script") \
                    or text.startswith("update content_version"):
                calls.append(call)
        return calls

    def run_render(self, **payload):
        body = {"content_version_id": CID}
        body.update(payload)
        return render.render(body)


# --------------------------------------------------------------------------- registration
class RegistrationTests(RenderTESTBase):
    def test_import_registers_the_real_render_handler(self):
        self.assertIs(jobs._HANDLERS.get("render"), render.render)
        self.assertIsNot(jobs._HANDLERS.get("render"), jobs.render)  # jobs' stub is replaced


# --------------------------------------------------------------------------- happy path
class HappyPathTests(RenderTESTBase):
    def test_happy_path_produces_mp4_and_returns_review(self):
        self.arrange()

        result = self.run_render()

        self.assertFalse(result["reused"])
        self.assertEqual(result["video"], f"renders/{CID}.mp4")
        self.assertEqual(result["slides"], 2)
        self.assertAlmostEqual(result["audio_seconds"], 2.0, places=3)
        self.assertTrue(self.video_path().is_file())
        self.assertTrue((self.renders_dir() / f"{CID}.png").is_file())
        self.assertEqual(self.db.content[CID]["status"], "review")
        meta = self.meta()
        self.assertEqual(meta["render"], f"renders/{CID}.mp4")
        self.assertEqual(meta["render_status"], "ready")
        self.assertIsNone(meta["render_error"])
        self.assertEqual(meta["render_meta"]["slides"], 2)
        self.assertEqual(meta["render_meta"]["audio"], f"renders/{CID}.wav")
        self.assertEqual(meta["render_meta"]["thumbnail"], f"renders/{CID}.png")
        self.assertEqual(meta["render_meta"]["model"], "ffmpeg+kokoro")

    def test_status_round_trip_through_producing(self):
        self.arrange()

        self.run_render()

        statuses = [write["status"] for write in self.db.content_writes]
        self.assertEqual(statuses, ["producing", "review"])
        self.assertEqual(self.db.content_writes[0]["patch"]["render_status"], "rendering")

    def test_ledger_and_provenance_rows(self):
        self.arrange()

        result = self.run_render()

        self.assertEqual(len(self.db.usage_rows), 1)
        usage = self.db.usage_rows[0]
        self.assertEqual(usage["kind"], "render")
        self.assertEqual(usage["unit"], "second")
        self.assertEqual(usage["quantity"], 2)
        self.assertEqual(usage["provider"], "local")
        self.assertEqual(usage["model"], "kokoro+ffmpeg")
        self.assertEqual(usage["content_version_id"], CID)
        self.assertEqual(usage["workspace_id"], WORKSPACE)
        self.assertIsNone(usage["job_id"])

        self.assertEqual(len(self.db.asset_inserts), 1)
        inserted = self.db.asset_inserts[0]
        self.assertEqual(inserted["file"], f"renders/{CID}.mp4")
        self.assertEqual((inserted["width"], inserted["height"]), (1080, 1920))
        self.assertNotIn("SECRET-SCRIPT-MARKER", inserted["prompt"])

        self.assertEqual(result["asset_id"], inserted["id"])
        recorded = self.db.provenance_updates[0]
        self.assertEqual(recorded["model"], "ffmpeg+kokoro")
        self.assertEqual(recorded["licence"], "lab-owned")
        self.assertIsNone(recorded["source_url"])
        self.assertEqual(recorded["prompt_sha256"], provenance.prompt_sha256(SCRIPT))

    def test_all_writes_land_in_one_transaction_in_order(self):
        self.arrange()

        self.run_render()

        self.assertEqual(self.db.transactions, 1)
        self.assertEqual(
            self.db.ops,
            ["asset-insert", "asset-provenance", "usage-insert", "content:review"],
        )

    def test_job_id_is_recorded_on_the_usage_row(self):
        self.arrange()

        self.run_render(job_id=JOB_ID)

        self.assertEqual(self.db.usage_rows[0]["job_id"], JOB_ID)

    def test_invalid_job_id_is_ignored_not_fatal(self):
        self.arrange()

        self.run_render(job_id="not-a-uuid")

        self.assertIsNone(self.db.usage_rows[0]["job_id"])

    def test_every_content_statement_is_workspace_scoped(self):
        self.arrange()

        self.run_render()

        calls = self.content_sql_calls()
        self.assertGreaterEqual(len(calls), 2)
        for _kind, sql, params, _ws in calls:
            normalised = " ".join(str(sql).split()).lower()
            self.assertIn("workspace_id = %s", normalised, msg=normalised[:80])
            self.assertIn(WORKSPACE, params)


# --------------------------------------------------------------------------- ffmpeg argv
class FFmpegArgvTests(RenderTESTBase):
    def test_video_argv_shape(self):
        self.arrange()

        self.run_render()

        calls = self.proc.video_calls()
        self.assertEqual(len(calls), 1)
        argv, kwargs = calls[0]["argv"], calls[0]["kwargs"]
        self.assertIsInstance(argv, list)
        self.assertTrue(all(isinstance(part, str) for part in argv))
        self.assertEqual(argv[0], "ffmpeg")
        self.assertIn("-shortest", argv)
        self.assertIn("-pix_fmt", argv)
        self.assertEqual(argv[argv.index("-pix_fmt") + 1], "yuv420p")
        self.assertEqual(argv[argv.index("-c:v") + 1], "libx264")
        self.assertEqual(argv[argv.index("-c:a") + 1], "aac")
        self.assertEqual(argv[argv.index("-map") + 1], "[outv]")
        self.assertEqual(argv[argv.index("-map", argv.index("-map") + 1) + 1], "2:a")

        graph = argv[argv.index("-filter_complex") + 1]
        self.assertIn("scale=1080:1920:force_original_aspect_ratio=decrease", graph)
        self.assertIn("pad=1080:1920", graph)
        self.assertIn("concat=n=2:v=1:a=0", graph)

        audio_path = str(self.renders_dir() / f"{CID}.wav")
        self.assertIn(audio_path, argv)
        self.assertEqual(argv[-1], str(self.video_path()))

        # subprocess.run contract: argv list, captured output, 600 s ceiling, no shell.
        self.assertTrue(kwargs.get("capture_output"))
        self.assertEqual(kwargs.get("timeout"), 600)
        self.assertFalse(kwargs.get("shell", False))
        self.assertFalse(kwargs.get("check", False))

    def test_image_inputs_are_looped_for_the_per_slide_duration(self):
        self.arrange()  # 2 s of audio over 2 slides -> 1.5 s floor per slide

        self.run_render()

        argv = self.proc.video_calls()[0]["argv"]
        durations = [argv[index + 1] for index, part in enumerate(argv) if part == "-t"]
        self.assertEqual(durations, ["1.500", "1.500"])

    def test_script_never_appears_in_an_argv(self):
        self.arrange()

        self.run_render()

        for call in self.proc.calls:
            for part in call["argv"]:
                self.assertNotIn("SECRET-SCRIPT-MARKER", part)

    def test_ffmpeg_argv_builder_maths_and_maps(self):
        images = [pathlib.Path("/m/a.png"), pathlib.Path("/m/b.png")]
        argv = render.build_ffmpeg_argv(images, pathlib.Path("/m/voice.wav"),
                                        pathlib.Path("/m/out.mp4"), 10.0)

        durations = [argv[index + 1] for index, part in enumerate(argv) if part == "-t"]
        self.assertEqual(durations, ["5.000", "5.000"])  # 10 s / 2 slides
        self.assertEqual(argv[argv.index("-map") + 1], "[outv]")
        self.assertEqual(argv[argv.index("-map", argv.index("-map") + 1) + 1], "2:a")

        three = [pathlib.Path(f"/m/{name}.png") for name in "abc"]
        argv3 = render.build_ffmpeg_argv(three, pathlib.Path("/m/voice.wav"),
                                         pathlib.Path("/m/out.mp4"), 2.0)
        self.assertEqual([argv3[i + 1] for i, p in enumerate(argv3) if p == "-t"],
                         ["1.500", "1.500", "1.500"])  # min 1.5 s
        self.assertIn("concat=n=3:v=1:a=0", argv3[argv3.index("-filter_complex") + 1])
        self.assertEqual(argv3[argv3.index("-map", argv3.index("-map") + 1) + 1], "3:a")

    def test_thumbnail_argv_is_a_single_frame(self):
        self.arrange()

        self.run_render()

        calls = self.proc.thumbnail_calls()
        self.assertEqual(len(calls), 1)
        argv = calls[0]["argv"]
        self.assertEqual(argv[0], "ffmpeg")
        self.assertEqual(argv[argv.index("-frames:v") + 1], "1")
        self.assertIn(str(self.video_path()), argv)
        self.assertEqual(argv[-1], str(self.renders_dir() / f"{CID}.png"))


# --------------------------------------------------------------------------- TTS
class TtsRequestTests(RenderTESTBase):
    def test_request_is_openai_compatible_and_carries_the_script(self):
        self.arrange()

        self.run_render()

        self.assertEqual(len(self.http.calls), 1)
        call = self.http.calls[0]
        self.assertEqual(call["timeout"], 120)
        request = call["request"]
        self.assertEqual(request.full_url, "http://tts.test:8880/v1/audio/speech")
        self.assertEqual(request.get_method(), "POST")
        body = json.loads(request.data.decode("utf-8"))
        self.assertEqual(body["input"], SCRIPT)
        self.assertEqual(body["voice"], "af_heart")
        self.assertEqual(body["model"], "kokoro")
        self.assertEqual(body["response_format"], "wav")
        self.assertEqual(request.get_header("Content-type"), "application/json")

    def test_default_tts_url_and_env_overrides(self):
        self.arrange()
        with mock.patch.dict(os.environ, {"MEDIA_DIR": str(self.media)}, clear=True):
            self.assertEqual(render.tts_url(), "http://tts:8880")
        with mock.patch.dict(os.environ, {"TTS_URL": "http://tts:8880/"}, clear=False):
            self.assertEqual(render.tts_url(), "http://tts:8880")
        with mock.patch.dict(os.environ, {"TTS_VOICE": "af_bella", "TTS_MODEL": "kokoro-v1"},
                             clear=False):
            self.run_render()
        body = json.loads(self.http.calls[0]["request"].data.decode("utf-8"))
        self.assertEqual(body["voice"], "af_bella")
        self.assertEqual(body["model"], "kokoro-v1")

    def test_api_key_is_sent_as_a_header_and_never_logged_or_stored(self):
        self.arrange()
        messages = self.capture_logs()
        secret = "sk-render-test-secret-value"

        with mock.patch.dict(os.environ, {"TTS_API_KEY": secret}, clear=False):
            self.run_render()

        request = self.http.calls[0]["request"]
        self.assertEqual(request.get_header("Authorization"), f"Bearer {secret}")
        self.assertNotIn(secret, "\n".join(messages))
        self.assertNotIn(secret, json.dumps(self.meta()))
        self.assertNotIn(secret, json.dumps(self.db.asset_inserts))

    def test_script_is_not_logged(self):
        self.arrange()
        messages = self.capture_logs()

        self.run_render()

        self.assertNotIn("SECRET-SCRIPT-MARKER", "\n".join(messages))

    def test_wav_duration_comes_from_the_header(self):
        self.arrange()
        self.http.data = make_wav(3.5)

        result = self.run_render()

        self.assertAlmostEqual(result["audio_seconds"], 3.5, places=3)
        self.assertAlmostEqual(self.meta()["render_meta"]["audio_seconds"], 3.5, places=3)
        self.assertEqual(self.proc.probe_calls(), [])

    def test_mp3_payload_falls_back_to_ffprobe(self):
        self.arrange()
        self.http.data = b"ID3\x04\x00\x00\x00\x00\x00\x00mp3-ish-bytes"
        self.proc.probe_stdout = b"12.5\n"

        result = self.run_render()

        self.assertEqual(result["audio_seconds"], 12.5)
        self.assertEqual(result["audio"], f"renders/{CID}.mp3")
        self.assertEqual(len(self.proc.probe_calls()), 1)
        self.assertEqual(self.db.usage_rows[0]["quantity"], 12)


# --------------------------------------------------------------------------- TTS failures
class TtsFailureTests(RenderTESTBase):
    def assert_restored_and_raised(self, error: BaseException) -> render.RenderError:
        self.http.error = error
        with self.assertRaises(render.RenderError) as raised:
            self.run_render()
        self.assertTrue(raised.exception.retryable)
        self.assertEqual(self.db.content[CID]["status"], "review")
        meta = self.meta()
        self.assertEqual(meta["render_status"], "failed")
        self.assertTrue(meta["render_error"])
        self.assertFalse(self.video_path().exists())
        self.assertEqual(self.db.transactions, 0)
        self.assertEqual(self.db.asset_inserts, [])
        self.assertEqual(self.db.usage_rows, [])
        self.assertEqual(self.proc.calls, [])
        return raised.exception

    def test_unreachable_tts_is_retryable_and_restores_review(self):
        self.arrange()
        import urllib.error

        error = self.assert_restored_and_raised(
            urllib.error.URLError(ConnectionRefusedError("connection refused"))
        )
        self.assertIn("tts", str(error).lower())

    def test_tts_http_500_is_retryable(self):
        self.arrange()
        import urllib.error

        self.assert_restored_and_raised(
            urllib.error.HTTPError("http://tts.test:8880/v1/audio/speech", 500, "boom",
                                   {}, io.BytesIO(b"boom"))
        )

    def test_tts_timeout_is_retryable(self):
        self.arrange()

        self.assert_restored_and_raised(TimeoutError("timed out"))

    def test_empty_audio_response_fails_rather_than_producing_a_silent_video(self):
        self.arrange()
        self.http.data = b""

        with self.assertRaises(render.RenderError):
            self.run_render()

        self.assertEqual(self.db.content[CID]["status"], "review")
        self.assertFalse(self.video_path().exists())
        self.assertEqual(self.db.asset_inserts, [])


# --------------------------------------------------------------------------- input problems
class BadInputTests(RenderTESTBase):
    def test_missing_content_row(self):
        with self.assertRaises(render.RenderError) as raised:
            render.render({"content_version_id": CID})
        self.assertFalse(raised.exception.retryable)
        self.assertEqual(self.http.calls, [])

    def test_malformed_uuid_in_payload(self):
        with self.assertRaises(render.RenderError):
            render.render({"content_version_id": "nope"})
        self.assertEqual(self.http.calls, [])

    def test_missing_payload(self):
        with self.assertRaises(render.RenderError):
            render.render(None)  # type: ignore[arg-type]

    def test_non_renderable_status(self):
        self.arrange(status="scheduled")

        with self.assertRaises(render.RenderError) as raised:
            self.run_render()

        self.assertFalse(raised.exception.retryable)
        self.assertEqual(self.http.calls, [])
        self.assertEqual(self.db.content[CID]["status"], "scheduled")

    def test_producing_is_accepted_as_a_retry_source(self):
        self.arrange(status="producing")

        result = self.run_render()

        self.assertFalse(result["reused"])
        self.assertEqual(self.db.content[CID]["status"], "review")

    def test_blank_script_is_refused(self):
        self.arrange(script="   ")

        with self.assertRaises(render.RenderError) as raised:
            self.run_render()

        self.assertFalse(raised.exception.retryable)
        self.assertEqual(self.http.calls, [])
        self.assertEqual(self.proc.calls, [])

    def test_no_assets_is_refused(self):
        self.arrange(assets=())

        with self.assertRaises(render.RenderError):
            self.run_render()

        self.assertEqual(self.http.calls, [])

    def test_missing_image_files_are_refused(self):
        self.arrange(write_files=False)

        with self.assertRaises(render.RenderError) as raised:
            self.run_render()

        self.assertFalse(raised.exception.retryable)
        self.assertEqual(self.proc.calls, [])

    def test_one_usable_image_is_enough(self):
        self.arrange()
        (self.media / "shot-b.png").unlink()

        result = self.run_render()

        self.assertEqual(result["slides"], 1)
        graph = self.proc.video_calls()[0]["argv"]
        graph = graph[graph.index("-filter_complex") + 1]
        self.assertIn("concat=n=1:v=1:a=0", graph)

    def test_referenced_asset_row_that_is_missing_is_skipped(self):
        self.arrange()
        del self.db.assets[12]

        result = self.run_render()

        self.assertEqual(result["slides"], 1)

    def test_media_traversal_is_rejected(self):
        self.arrange(assets=((11, "../../etc/passwd"),))

        with self.assertRaises(render.RenderError):
            self.run_render()

        self.assertEqual(self.proc.calls, [])

    def test_absolute_asset_path_is_rejected(self):
        self.arrange(assets=((11, "/etc/passwd"),))

        with self.assertRaises(render.RenderError):
            self.run_render()

        self.assertEqual(self.proc.calls, [])


# --------------------------------------------------------------------------- ffmpeg failures
class FFmpegFailureTests(RenderTESTBase):
    def test_missing_ffmpeg_binary_fails_cleanly(self):
        self.arrange()
        self.proc.raise_for_ffmpeg = FileNotFoundError("ffmpeg")

        with self.assertRaises(render.RenderError) as raised:
            self.run_render()

        self.assertIn("ffmpeg", str(raised.exception).lower())
        self.assertEqual(self.db.content[CID]["status"], "review")
        self.assertEqual(self.meta()["render_status"], "failed")
        self.assertNotIn("render", self.meta())  # never claims a render that did not happen

    def test_non_zero_exit_keeps_stderr_tail_and_removes_the_partial_file(self):
        self.arrange()
        self.proc.video_returncode = 1
        self.proc.video_stderr = b"Invalid data found when processing input"

        with self.assertRaises(render.RenderError) as raised:
            self.run_render()

        self.assertIn("Invalid data found", str(raised.exception))
        self.assertFalse(self.video_path().exists())
        self.assertEqual(self.db.content[CID]["status"], "review")
        self.assertEqual(self.db.asset_inserts, [])
        self.assertEqual(self.db.transactions, 0)

    def test_ffmpeg_timeout_is_reported(self):
        self.arrange()
        self.proc.raise_for_ffmpeg = subprocess.TimeoutExpired(cmd="ffmpeg", timeout=600)

        with self.assertRaises(render.RenderError) as raised:
            self.run_render()

        self.assertIn("timed out", str(raised.exception))
        self.assertEqual(self.db.content[CID]["status"], "review")

    def test_thumbnail_failure_keeps_the_mp4(self):
        self.arrange()
        self.proc.thumbnail_returncode = 1
        messages = self.capture_logs()

        result = self.run_render()

        self.assertIsNone(result["thumbnail"])
        self.assertTrue(self.video_path().is_file())
        self.assertEqual(self.meta()["render_status"], "ready")
        self.assertIsNone(self.meta()["render_meta"]["thumbnail"])
        self.assertTrue(any("thumbnail" in message for message in messages))


# --------------------------------------------------------------------------- idempotency
class IdempotencyTests(RenderTESTBase):
    def test_second_run_is_a_no_op_when_the_file_exists(self):
        self.arrange()
        self.run_render()
        calls_before = (len(self.http.calls), len(self.proc.calls),
                        len(self.db.asset_inserts), len(self.db.usage_rows))

        result = self.run_render()

        self.assertTrue(result["reused"])
        self.assertEqual(result["video"], f"renders/{CID}.mp4")
        self.assertEqual(
            (len(self.http.calls), len(self.proc.calls),
             len(self.db.asset_inserts), len(self.db.usage_rows)),
            calls_before,
        )

    def test_force_re_renders(self):
        self.arrange()
        self.run_render()

        result = self.run_render(force=True)

        self.assertFalse(result["reused"])
        self.assertEqual(len(self.http.calls), 2)
        self.assertEqual(len(self.proc.video_calls()), 2)
        self.assertEqual(len(self.db.asset_inserts), 2)

    def test_meta_render_pointing_at_a_missing_file_re_renders(self):
        self.arrange(meta={"render": "renders/gone.mp4", "render_status": "ready"})

        result = self.run_render()

        self.assertFalse(result["reused"])
        self.assertEqual(len(self.proc.video_calls()), 1)

    def test_flat_scalar_and_object_meta_render_are_both_understood(self):
        self.arrange(meta={"render": f"renders/{CID}.mp4"})
        self.renders_dir().mkdir(parents=True, exist_ok=True)
        self.video_path().write_bytes(b"already here")

        self.assertTrue(self.run_render()["reused"])

        self.db.content[CID]["meta"]["render"] = {
            "path": f"renders/{CID}.mp4", "audio_seconds": 2.0
        }
        self.assertTrue(self.run_render()["reused"])

    def test_stale_producing_status_is_repaired_on_a_no_op(self):
        self.arrange(status="producing", meta={"render": f"renders/{CID}.mp4"})
        self.renders_dir().mkdir(parents=True, exist_ok=True)
        self.video_path().write_bytes(b"already here")

        self.run_render()

        self.assertEqual(self.db.content[CID]["status"], "review")
        self.assertEqual(self.meta()["render_status"], "ready")


# --------------------------------------------------------------------------- status helper
class RenderStatusTests(RenderTESTBase):
    def test_status_after_a_render(self):
        self.arrange()
        self.run_render()

        status = render.render_status(CID)

        self.assertTrue(status["found"])
        self.assertTrue(status["rendered"])
        self.assertEqual(status["status"], "review")
        self.assertEqual(status["render"], f"renders/{CID}.mp4")
        self.assertEqual(status["render_status"], "ready")
        self.assertTrue(status["path"].endswith(f"{CID}.mp4"))
        self.assertEqual(status["url"], f"/media/renders/{CID}.mp4")

    def test_status_reports_an_honest_false_when_the_file_vanished(self):
        self.arrange(meta={"render": f"renders/{CID}.mp4"})

        status = render.render_status(CID)

        self.assertFalse(status["rendered"])
        self.assertIsNone(status["path"])
        self.assertEqual(status["render"], f"renders/{CID}.mp4")

    def test_status_unknown_content_is_an_honest_false(self):
        status = render.render_status(CID)

        self.assertFalse(status["found"])
        self.assertFalse(status["rendered"])
        self.assertIsNone(status["render"])
        self.assertIsNone(status["path"])

    def test_status_malformed_id_does_not_raise(self):
        status = render.render_status("nope")

        self.assertFalse(status["found"])
        self.assertFalse(status["rendered"])
        self.assertEqual(status["content_version_id"], "nope")


# --------------------------------------------------------------------------- enqueue helper
class EnqueueTests(RenderTESTBase):
    def test_enqueue_payload_and_return_value(self):
        job_id = render.enqueue_render(CID)

        self.assertEqual(job_id, JOB_RETURNED)
        self.assertEqual(len(self.enqueued), 1)
        self.assertEqual(self.enqueued[0]["kind"], "render")
        self.assertEqual(self.enqueued[0]["payload"], {"content_version_id": CID})
        self.assertIsNone(self.enqueued[0]["run_after"])

    def test_enqueue_force_sets_the_flag(self):
        render.enqueue_render(CID, force=True)

        self.assertEqual(self.enqueued[0]["payload"],
                         {"content_version_id": CID, "force": True})

    def test_enqueue_rejects_a_malformed_id(self):
        with self.assertRaises(ValueError):
            render.enqueue_render("../etc/passwd")
        self.assertEqual(self.enqueued, [])


# --------------------------------------------------------------------------- media helpers
class MediaHelperTests(RenderTESTBase):
    def test_media_dir_env_precedence_and_default(self):
        with mock.patch.dict(os.environ, {"MEDIA_DIR": "/srv/media"}, clear=False):
            self.assertEqual(render.media_dir(), pathlib.Path("/srv/media"))
        with mock.patch.dict(os.environ,
                             {"MEDIA": "/srv/other", "MEDIA_DIR": ""}, clear=True):
            self.assertEqual(render.media_dir(), pathlib.Path("/srv/other"))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(render.media_dir(), pathlib.Path("/media"))

    def test_resolve_media_rejects_escapes(self):
        self.assertEqual(render._resolve_media(None), None)
        self.assertEqual(render._resolve_media(""), None)
        self.assertEqual(render._resolve_media("../outside.png"), None)
        self.assertEqual(render._resolve_media("renders/../../outside.png"), None)
        self.assertEqual(render._resolve_media("/etc/passwd"), None)
        resolved = render._resolve_media("renders/clip.mp4")
        self.assertIsNotNone(resolved)
        self.assertTrue(str(resolved).endswith("clip.mp4"))

    def test_renders_directory_is_created(self):
        self.arrange()

        self.run_render()

        self.assertTrue(self.renders_dir().is_dir())


if __name__ == "__main__":
    unittest.main()
