"""Render job for CreatorOS Lite: approved content_version -> real vertical MP4.

The job is a plain ``jobs.py`` handler registered on import::

    import render as creator_render  # noqa: F401 - import registers the real "render" job handler

    job_id = creator_render.enqueue_render(content_version_id, force=False)
    state  = creator_render.render_status(content_version_id)

Pipeline (all local, no paid API)::

    content_version (status review)
        -> POST script to Kokoro TTS  (TTS_URL, OpenAI-compatible /v1/audio/speech)
        -> write the audio to MEDIA/renders/<id>.wav
        -> ffmpeg: N images -> 1080x1920 slideshow + that audio -> MEDIA/renders/<id>.mp4
        -> ffmpeg: one frame -> MEDIA/renders/<id>.png
        -> asset row + provenance + usage_entry + content_version.meta.render (one transaction)
        -> content_version (status review again)

Content status -- documented decision
-------------------------------------
``creator_schema.py`` allows ideation/producing/review/approved/scheduled/published/archived.
There is no ``rendered`` state and this module does not add one (it owns no DDL). The job
therefore makes a *round trip* through the existing ``producing`` state:

* source states accepted: **review** (normal) and **producing** (a retry after a crash while
  the row was already claimed);
* on start: ``review -> producing`` plus ``meta.render_status='rendering'``, so the dashboard
  can show work in flight and ``dispatch.create_publication`` (which requires ``review``)
  cannot schedule a row that is mid-render;
* on success: ``producing -> review`` plus ``meta.render`` = the MP4 path relative to MEDIA
  (and ``meta.render_meta`` with audio/thumbnail/seconds/slide count). The row keeps
  ``review`` because that is the state the approval + schedule gate expects;
* on failure: ``producing -> review`` plus ``meta.render_status='failed'`` and
  ``meta.render_error`` (safe, bounded text), and the error is re-raised so ``jobs.py``
  applies its backoff (it retries any handler exception up to MAX_ATTEMPTS).

Consequences worth knowing: rendering is *not* gated on an approval (rendering is local and
cheap, publishing is what the approval gate protects), and a row that is ``scheduled`` /
``published`` / ``archived`` refuses to render.

Rules this module keeps
-----------------------
* the script is never placed in an argv: it travels in the TTS JSON body (and is fingerprinted
  into ``asset.prompt_sha256``). ffmpeg/ffprobe are always argv lists via
  ``subprocess.run(argv, ...)`` -- never a shell string, never ``shell=True``;
* a TTS outage never yields a silent video: the handler raises (retryable) and restores the
  content to ``review`` with ``meta.render_error`` set;
* idempotent: when ``meta.render`` already points at an existing file the job is a no-op
  unless the payload says ``{"force": true}``;
* no content body, no credential is ever logged; the TTS API key is sent only as a header;
* no DDL, no new dependency (stdlib + ffmpeg/ffprobe from the image).
"""
from __future__ import annotations

import io
import json
import logging
import os
import pathlib
import re
import subprocess
import urllib.error
import urllib.request
import wave
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

import jobs
import provenance
from db import WS, execute, query, tx

# --------------------------------------------------------------------------- constants
#: The job kind jobs.py dispatches to :func:`render`.
RENDER_JOB_KIND = "render"
#: Provenance model tag for the MP4 asset.
RENDER_MODEL = "ffmpeg+kokoro"
#: Local generation is lab-owned; provenance.record_asset validates this id.
RENDER_LICENCE = "lab-owned"
#: Ledger row for a render: local work, settled at 0 minor units.
USAGE_KIND = "render"
USAGE_UNIT = "second"
USAGE_PROVIDER = "local"
USAGE_MODEL = "kokoro+ffmpeg"

DEFAULT_MEDIA_DIR = "/media"
RENDERS_SUBDIR = "renders"

#: Vertical short geometry.
WIDTH = 1080
HEIGHT = 1920
FPS = 30
#: Every slide is at least this long, even when the voice is very short.
MIN_SLIDE_SECONDS = 1.5

DEFAULT_TTS_URL = "http://tts:8880"
DEFAULT_TTS_VOICE = "af_heart"
DEFAULT_TTS_MODEL = "kokoro"
#: Seconds. Mirrors the spec: a slow local TTS still fits, a dead one fails.
TTS_TIMEOUT = 120
#: Seconds. 600 s is generous for a handful of stills at 1080x1920.
VIDEO_TIMEOUT = 600
THUMBNAIL_TIMEOUT = 60
PROBE_TIMEOUT = 60

#: Stored error text budget (same as jobs.py / dispatch.py).
ERROR_CHARS = 500
#: Only these content statuses may render (see the module docstring).
RENDERABLE_STATUSES: tuple[str, ...] = ("review", "producing")

# Self-contained logger, same reasoning as jobs.py: uvicorn configures uvicorn.* only.
log = logging.getLogger("render")
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s render: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False


class RenderError(RuntimeError):
    """A render that could not be completed.

    ``retryable`` records the intent (a TTS/ffmpeg outage is worth another attempt, a bad
    content row is not). ``jobs.py`` itself retries every handler exception up to
    ``MAX_ATTEMPTS`` with backoff; the flag is for callers and logs, not a queue contract.
    """

    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.retryable = bool(retryable)


# --------------------------------------------------------------------------- SQL
# One statement per operation, every value bound, every content_version statement
# workspace-scoped. The legacy ``asset`` table has no workspace_id (it predates tenancy), so
# the asset statements are not tenant-filtered -- exactly like provenance.py.

SELECT_CONTENT_SQL = """
SELECT id, workspace_id, title, script, channel, asset_ids, status, meta
FROM content_version
WHERE workspace_id = %s::uuid AND id = %s::uuid
"""

# Status + jsonb patch in one statement: the merge keeps unrelated meta keys intact.
UPDATE_CONTENT_SQL = """
UPDATE content_version
SET status = %s,
    meta = coalesce(meta, '{}'::jsonb) || %s::jsonb,
    updated_at = now()
WHERE workspace_id = %s::uuid AND id = %s::uuid
"""

SELECT_ASSETS_SQL = """
SELECT id, prompt, file, licence, model
FROM asset
WHERE id = ANY(%s::integer[])
"""

INSERT_ASSET_SQL = """
INSERT INTO asset (prompt, file, width, height)
VALUES (%s, %s, %s, %s)
RETURNING id
"""

INSERT_USAGE_SQL = """
INSERT INTO usage_entry
    (workspace_id, content_version_id, job_id, kind, unit, quantity,
     reserved_minor, settled_minor, provider, model)
VALUES
    (%s::uuid, %s::uuid, %s::uuid, %s, %s, %s, 0, 0, %s, %s)
"""


# --------------------------------------------------------------------------- env helpers
def media_dir() -> pathlib.Path:
    """MEDIA root: ``MEDIA_DIR`` (what main.py and compose use), then ``MEDIA``, then /media."""
    raw = (
        os.environ.get("MEDIA_DIR")
        or os.environ.get("MEDIA")
        or DEFAULT_MEDIA_DIR
    )
    return pathlib.Path(str(raw).strip() or DEFAULT_MEDIA_DIR)


def tts_url() -> str:
    """Base URL of the Kokoro TTS service (OpenAI-compatible), no trailing slash."""
    return (os.environ.get("TTS_URL") or DEFAULT_TTS_URL).strip().rstrip("/")


def _tts_voice() -> str:
    return (os.environ.get("TTS_VOICE") or DEFAULT_TTS_VOICE).strip() or DEFAULT_TTS_VOICE


def _tts_model() -> str:
    return (os.environ.get("TTS_MODEL") or DEFAULT_TTS_MODEL).strip() or DEFAULT_TTS_MODEL


def _ffmpeg_bin() -> str:
    return (os.environ.get("FFMPEG_BIN") or "ffmpeg").strip() or "ffmpeg"


def _ffprobe_bin() -> str:
    return (os.environ.get("FFPROBE_BIN") or "ffprobe").strip() or "ffprobe"


# --------------------------------------------------------------------------- small helpers
def _uuid_text(value: Any, field: str) -> str:
    """Validate a uuid argument before it reaches Postgres; raise ValueError."""
    text = "" if value is None else str(value).strip()
    if not text:
        raise ValueError(f"{field} is required")
    try:
        UUID(text)
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"{field} must be a valid UUID") from None
    return text


def _optional_uuid_text(value: Any) -> str | None:
    text = "" if value is None else str(value).strip()
    return _uuid_text(text, "job_id") if text else None


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return False


def _meta(value: Any) -> dict:
    """jsonb normally arrives as dict; tolerate a text/json-encoded one (like jobs.py)."""
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return dict(decoded) if isinstance(decoded, Mapping) else {}
    return {}


def _row_value(row: Any, index: int, key: str, default: Any = None) -> Any:
    """Read a column from a dict-row (db.py uses dict_row) or a tuple-row result."""
    if isinstance(row, Mapping):
        value = row.get(key)
    else:
        try:
            value = row[index]
        except (TypeError, IndexError, KeyError):
            return default
    return default if value is None else value


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# "scheme://user:password@host" -> "scheme://user:***@host": never store a DSN-shaped secret.
_CREDENTIALS = re.compile(r"(://[^:/@\s]+:)[^@\s]+@")


def _safe_error(error: Any, limit: int = ERROR_CHARS) -> str:
    """Single-line, credential-scrubbed, truncated error text for the DB / logs."""
    if isinstance(error, BaseException):
        try:
            text = f"{type(error).__name__}: {error}"
        except Exception:  # a broken __str__ must not break the handler
            text = type(error).__name__
    else:
        text = str(error)
    text = " ".join(text.split())
    text = _CREDENTIALS.sub(r"\1***@", text)
    return text[:limit]


def _tail(raw: Any, limit: int = 400) -> str:
    """Last ``limit`` characters of a captured stderr/stdout stream, single line."""
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8", "replace")
    else:
        text = "" if raw is None else str(raw)
    text = " ".join(text.split())
    return text[-limit:]


def _resolve_media(value: Any) -> pathlib.Path | None:
    """Resolve a MEDIA-relative file name to an absolute path, refusing traversal.

    ``asset.file`` stores a bare file name (see ``/generate-image`` in main.py), but a render
    stores ``renders/<id>.mp4``, so subdirectories are allowed -- as long as the result stays
    inside the MEDIA root. Absolute paths, ``..`` segments and Windows drive/UNC paths are
    rejected (the file name comes from the database, so it is untrusted input).
    """
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("\\", "/")
    pure = pathlib.PurePosixPath(text)
    if pure.is_absolute() or ".." in pure.parts:
        return None
    root = media_dir().resolve()
    candidate = (root / pathlib.Path(*pure.parts)).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def _rel_from_media(path: pathlib.Path) -> str | None:
    """Path -> POSIX path relative to the MEDIA root (portable host/container), or None."""
    try:
        return pathlib.Path(path).resolve().relative_to(media_dir().resolve()).as_posix()
    except ValueError:
        return None


def _render_rel(meta: Mapping[str, Any]) -> str | None:
    """``meta.render`` -> relative MP4 path. Tolerates a legacy scalar or an object."""
    value = meta.get("render")
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, Mapping):
        inner = value.get("path")
        return str(inner).strip() if inner is not None and str(inner).strip() else None
    return None


def _asset_ids(value: Any) -> list[int]:
    """Content asset ids in the order the human chose, ints only, de-duplicated."""
    if value is None:
        return []
    if isinstance(value, (str, bytes, bytearray)):
        return []
    try:
        items = list(value)
    except TypeError:
        return []
    ids: list[int] = []
    for item in items:
        if isinstance(item, bool):
            continue
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number > 0 and number not in ids:
            ids.append(number)
    return ids


def _script(content: Mapping[str, Any]) -> str:
    value = content.get("script")
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    return "" if value is None else str(value)


# --------------------------------------------------------------------------- ffmpeg commands
def build_ffmpeg_argv(
    images: list[pathlib.Path] | tuple[pathlib.Path, ...],
    audio_path: pathlib.Path,
    output_path: pathlib.Path,
    seconds: float,
) -> list[str]:
    """Build the slideshow argv: N stills + voiceover -> 1080x1920 h264/aac MP4.

    Every image is looped for ``max(MIN_SLIDE_SECONDS, seconds / n)`` seconds, scaled to fit
    inside 1080x1920, padded (letterboxed, black) to exactly 1080x1920, normalised to yuv420p
    at 30 fps, then concatenated. The audio is the last input and ``-shortest`` trims the
    slideshow to the voice. Pure function: no process is started, which is what the tests
    assert on. The argv is a list -- it is never joined into a shell string.
    """
    if not images:
        raise ValueError("build_ffmpeg_argv: at least one image is required")
    count = len(images)
    per_slide = max(MIN_SLIDE_SECONDS, float(seconds) / count)

    argv: list[str] = [_ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error"]
    for image in images:
        argv += ["-loop", "1", "-t", f"{per_slide:.3f}", "-i", str(image)]
    argv += ["-i", str(audio_path)]

    chains: list[str] = []
    for index in range(count):
        chains.append(
            f"[{index}:v]"
            f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
            f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"setsar=1,format=yuv420p,fps={FPS},"
            f"trim=duration={per_slide:.3f},setpts=PTS-STARTPTS"
            f"[v{index}]"
        )
    chains.append(
        "".join(f"[v{index}]" for index in range(count)) + f"concat=n={count}:v=1:a=0[outv]"
    )

    argv += [
        "-filter_complex", ";".join(chains),
        "-map", "[outv]",
        "-map", f"{count}:a",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-profile:v", "high",
        "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2",
        "-movflags", "+faststart",
        "-shortest",
        str(output_path),
    ]
    return argv


def build_thumbnail_argv(video_path: pathlib.Path, thumbnail_path: pathlib.Path,
                         seconds: float) -> list[str]:
    """Build the one-frame argv: the middle-ish frame of the render -> PNG."""
    moment = max(0.0, min(10.0, float(seconds) / 2.0))
    return [
        _ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
        "-ss", f"{moment:.3f}",
        "-i", str(video_path),
        "-frames:v", "1",
        str(thumbnail_path),
    ]


def _run(argv: list[str], *, what: str, timeout: float) -> subprocess.CompletedProcess:
    """Run one argv list (never a shell string) and normalise every failure to RenderError."""
    try:
        proc = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError:
        raise RenderError(
            f"{what}: {argv[0]!r} is not installed (missing from the image?)",
            retryable=False,
        ) from None
    except subprocess.TimeoutExpired:
        raise RenderError(f"{what}: timed out after {timeout:g}s", retryable=True) from None
    except OSError as error:
        raise RenderError(
            f"{what}: could not execute {argv[0]!r} ({type(error).__name__})",
            retryable=False,
        ) from None
    returncode = getattr(proc, "returncode", 1)
    if returncode != 0:
        raise RenderError(
            f"{what}: ffmpeg exited {returncode}: {_tail(getattr(proc, 'stderr', b''))}",
            retryable=False,
        )
    return proc


# --------------------------------------------------------------------------- TTS
def _is_wav(data: bytes) -> bool:
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def _wav_seconds(data: bytes) -> float | None:
    """Exact duration of a PCM WAV from its header (stdlib ``wave``, no process needed)."""
    try:
        with wave.open(io.BytesIO(data), "rb") as handle:
            frames, rate = handle.getnframes(), handle.getframerate()
    except (wave.Error, EOFError, OSError, ValueError):
        return None
    if rate <= 0 or frames <= 0:
        return None
    return frames / float(rate)


def _probe_seconds(path: pathlib.Path) -> float:
    """Duration of a non-WAV payload via ffprobe (the only reason ffprobe is called)."""
    argv = [
        _ffprobe_bin(), "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    try:
        proc = subprocess.run(argv, capture_output=True, timeout=PROBE_TIMEOUT, check=False)
    except FileNotFoundError:
        raise RenderError(
            f"tts: {argv[0]!r} is not installed and the audio is not a WAV", retryable=False
        ) from None
    except subprocess.TimeoutExpired:
        raise RenderError("tts: ffprobe timed out", retryable=True) from None
    except OSError as error:
        raise RenderError(
            f"tts: could not execute {argv[0]!r} ({type(error).__name__})", retryable=False
        ) from None
    if getattr(proc, "returncode", 1) != 0:
        raise RenderError(
            f"tts: ffprobe exited {getattr(proc, 'returncode', 1)}: "
            f"{_tail(getattr(proc, 'stderr', b''))}",
            retryable=False,
        )
    text = _tail(getattr(proc, "stdout", b"")).split()
    try:
        value = float(text[0]) if text else 0.0
    except ValueError:
        value = 0.0
    if value <= 0:
        raise RenderError("tts: could not determine the audio duration", retryable=False)
    return value


def _speak(script: str, content_version_id: str, renders: pathlib.Path) -> tuple[pathlib.Path, float]:
    """Synthesise the voiceover with Kokoro and return ``(audio_path, seconds)``.

    The script travels only in the JSON request body -- never in an argv, never in a log
    line. Any transport/HTTP failure raises a retryable RenderError: a silent video is not
    an acceptable outcome.
    """
    url = f"{tts_url()}/v1/audio/speech"
    body = {
        "model": _tts_model(),
        "input": script,
        "voice": _tts_voice(),
        "response_format": "wav",
        "speed": 1.0,
    }
    headers = {"Content-Type": "application/json", "Accept": "audio/wav"}
    api_key = (os.environ.get("TTS_API_KEY") or "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    request = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TTS_TIMEOUT) as response:
            status = int(getattr(response, "status", 200) or 200)
            data = response.read()
    except urllib.error.HTTPError as error:
        raise RenderError(f"tts: http {error.code}", retryable=True) from None
    except urllib.error.URLError as error:
        reason = getattr(error, "reason", None)
        detail = type(reason).__name__ if reason is not None else "URLError"
        raise RenderError(f"tts: unreachable ({detail})", retryable=True) from None
    except (OSError, ValueError) as error:  # timeouts, refused connections, bad URL
        raise RenderError(f"tts: request failed ({type(error).__name__})", retryable=True) from None

    if status >= 400:
        raise RenderError(f"tts: http {status}", retryable=True)
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise RenderError("tts: empty audio response", retryable=True)

    payload = bytes(data)
    suffix = ".wav" if _is_wav(payload) else ".mp3"
    audio_path = renders / f"{content_version_id}{suffix}"
    try:
        audio_path.write_bytes(payload)
    except OSError as error:
        raise RenderError(
            f"render: cannot write {audio_path.name} ({type(error).__name__})", retryable=False
        ) from None

    # A re-render may switch container format: never leave the stale other-extension file.
    stale = renders / f"{content_version_id}{'.mp3' if suffix == '.wav' else '.wav'}"
    if stale.exists():
        try:
            stale.unlink()
        except OSError:
            pass

    seconds = _wav_seconds(payload) if suffix == ".wav" else None
    if seconds is None:
        seconds = _probe_seconds(audio_path)
    if not (seconds and seconds > 0):
        raise RenderError("tts: audio has no duration", retryable=False)
    return audio_path, seconds


# --------------------------------------------------------------------------- content I/O
def _load_content(content_version_id: str) -> dict:
    rows = query(WS, SELECT_CONTENT_SQL, (WS, content_version_id))
    if not rows:
        raise RenderError(
            f"content_version {content_version_id} was not found in this workspace",
            retryable=False,
        )
    return dict(rows[0])


def _patch_content(content_version_id: str, status: str, patch: dict) -> int:
    """Apply one status + meta patch inside the tenant; returns the row count."""
    body = json.dumps(patch, separators=(",", ":"), sort_keys=True)
    return int(execute(WS, UPDATE_CONTENT_SQL, (status, body, WS, content_version_id)) or 0)


def _restore_after_failure(content_version_id: str, message: str) -> None:
    """Put the row back in ``review`` with a safe failure note; never masks the real error."""
    try:
        _patch_content(
            content_version_id,
            "review",
            {"render_status": "failed", "render_error": message[:ERROR_CHARS]},
        )
    except Exception as error:  # noqa: BLE001 - the original failure must still surface
        log.warning(
            "render: content_version %s could not be restored to review (%s)",
            content_version_id, type(error).__name__,
        )


def _resolve_images(asset_ids: list[int]) -> list[tuple[int, pathlib.Path]]:
    """Load the attached assets and keep the ones that exist under MEDIA, in chosen order."""
    rows = query(WS, SELECT_ASSETS_SQL, (asset_ids,))
    by_id: dict[int, dict] = {}
    for row in rows:
        try:
            by_id[int(row.get("id"))] = dict(row)
        except (TypeError, ValueError):
            continue

    images: list[tuple[int, pathlib.Path]] = []
    for asset_id in asset_ids:
        row = by_id.get(asset_id)
        if row is None:
            log.warning("render: asset %s is referenced but missing from the asset table", asset_id)
            continue
        path = _resolve_media(row.get("file"))
        if path is None:
            log.warning("render: asset %s has an unusable file name; skipping", asset_id)
            continue
        if not path.is_file():
            log.warning("render: asset %s file is not present under MEDIA; skipping", asset_id)
            continue
        images.append((asset_id, path))
    return images


# --------------------------------------------------------------------------- handler
def render(payload: dict) -> dict:
    """Job handler: content_version -> MP4 (+ thumbnail, provenance, ledger).

    Idempotent: a second run is a no-op while ``meta.render`` points at an existing file,
    unless the payload carries ``{"force": true}``. Raises RenderError on failure after the
    content row has been restored to ``review`` with ``meta.render_error`` set.
    """
    body = payload if isinstance(payload, Mapping) else {}
    try:
        content_version_id = _uuid_text(body.get("content_version_id"), "content_version_id")
    except ValueError as error:
        raise RenderError(_safe_error(error), retryable=False) from None
    force = _truthy(body.get("force"))
    try:
        job_id = _optional_uuid_text(body.get("job_id"))
    except ValueError:
        job_id = None

    content = _load_content(content_version_id)
    status = str(content.get("status") or "")
    if status not in RENDERABLE_STATUSES:
        raise RenderError(
            f"content_version {content_version_id} cannot render from status "
            f"{status or 'unknown'} (allowed: {', '.join(RENDERABLE_STATUSES)})",
            retryable=False,
        )

    meta = _meta(content.get("meta"))
    previous = _render_rel(meta)
    if not force and previous:
        existing = _resolve_media(previous)
        if existing is not None and existing.is_file():
            log.info(
                "render: content_version %s already rendered (%s); no-op",
                content_version_id, previous,
            )
            if status != "review":  # a crash between "file written" and "status restored"
                try:
                    _patch_content(content_version_id, "review", {"render_status": "ready"})
                except Exception:  # noqa: BLE001 - the file is the deliverable
                    pass
            return {
                "content_version_id": content_version_id,
                "video": previous,
                "reused": True,
                "render_meta": _meta(meta.get("render_meta")),
            }

    script = _script(content)
    if not script.strip():
        raise RenderError(
            f"content_version {content_version_id} has no script; nothing to speak",
            retryable=False,
        )
    asset_ids = _asset_ids(content.get("asset_ids"))
    if not asset_ids:
        raise RenderError(
            f"content_version {content_version_id} has no asset_ids; nothing to show",
            retryable=False,
        )
    images = _resolve_images(asset_ids)
    if not images:
        raise RenderError(
            f"content_version {content_version_id} has no usable image files under MEDIA",
            retryable=False,
        )

    renders = media_dir() / RENDERS_SUBDIR
    try:
        renders.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise RenderError(
            f"render: cannot create {renders} ({type(error).__name__})", retryable=False
        ) from None

    video_path = renders / f"{content_version_id}.mp4"
    thumbnail_path = renders / f"{content_version_id}.png"

    # Claim the row: review -> producing, so the dashboard shows work in flight and the
    # dispatch gate refuses to schedule a row that is being rendered.
    updated = _patch_content(
        content_version_id,
        "producing",
        {"render_status": "rendering", "render_error": None},
    )
    if not updated:
        log.warning(
            "render: content_version %s changed while being claimed; continuing",
            content_version_id,
        )

    try:
        audio_path, seconds = _speak(script, content_version_id, renders)
        argv = build_ffmpeg_argv([path for _, path in images], audio_path, video_path, seconds)
        try:
            _run(argv, what="ffmpeg render", timeout=VIDEO_TIMEOUT)
        except RenderError:
            _cleanup(video_path)
            raise
        thumbnail = _write_thumbnail(video_path, thumbnail_path, seconds)
    except RenderError as error:
        _cleanup(video_path)
        _restore_after_failure(content_version_id, _safe_error(error))
        raise
    except Exception as error:  # noqa: BLE001 - restore the row before surfacing anything
        _restore_after_failure(content_version_id, _safe_error(error))
        raise RenderError(
            f"render failed ({type(error).__name__})", retryable=False
        ) from error

    if not video_path.is_file():
        message = "ffmpeg reported success but wrote no MP4"
        _restore_after_failure(content_version_id, message)
        raise RenderError(f"render: {message}", retryable=False)

    video_rel = _rel_from_media(video_path) or video_path.name
    audio_rel = _rel_from_media(audio_path)
    thumbnail_rel = _rel_from_media(thumbnail) if thumbnail is not None else None
    patch = {
        "render": video_rel,
        "render_status": "ready",
        "render_error": None,
        "render_meta": {
            "path": video_rel,
            "audio": audio_rel,
            "thumbnail": thumbnail_rel,
            "audio_seconds": round(float(seconds), 3),
            "slides": len(images),
            "width": WIDTH,
            "height": HEIGHT,
            "model": RENDER_MODEL,
            "rendered_at": _now_iso(),
        },
    }
    patch_json = json.dumps(patch, separators=(",", ":"), sort_keys=True)
    label = _asset_label(content_version_id, content.get("title"))
    quantity = max(1, int(round(float(seconds))))

    # One transaction for every write: the asset row, its provenance columns, the ledger line
    # and the content row land together or not at all (no half-recorded render). If that write
    # fails, the row is restored to review and the error re-raised, so jobs.py retries.
    try:
        with tx(WS) as cur:
            cur.execute(INSERT_ASSET_SQL, (label, video_rel, WIDTH, HEIGHT))
            inserted = cur.fetchone()
            asset_id = int(_row_value(inserted, 0, "id", 0))
            if asset_id <= 0:
                raise RenderError("render: asset insert returned no id", retryable=False)
            provenance.record_asset(
                cur,
                asset_id,
                model=RENDER_MODEL,
                licence=RENDER_LICENCE,
                source_url=None,
                prompt=script,
            )
            cur.execute(
                INSERT_USAGE_SQL,
                (WS, content_version_id, job_id, USAGE_KIND, USAGE_UNIT, quantity,
                 USAGE_PROVIDER, USAGE_MODEL),
            )
            cur.execute(UPDATE_CONTENT_SQL, ("review", patch_json, WS, content_version_id))
    except RenderError as error:
        _restore_after_failure(content_version_id, _safe_error(error))
        raise
    except Exception as error:  # noqa: BLE001 - restore the row, then surface the failure
        _restore_after_failure(content_version_id, _safe_error(error))
        raise RenderError(
            f"render: could not record the result ({type(error).__name__})", retryable=True
        ) from error

    log.info(
        "render: content_version %s rendered %s (%s slides, %.1fs audio)",
        content_version_id, video_rel, len(images), float(seconds),
    )
    return {
        "content_version_id": content_version_id,
        "video": video_rel,
        "thumbnail": thumbnail_rel,
        "audio": audio_rel,
        "audio_seconds": round(float(seconds), 3),
        "slides": len(images),
        "asset_id": asset_id,
        "usage_quantity": quantity,
        "reused": False,
        "render_meta": patch["render_meta"],
    }


def _asset_label(content_version_id: str, title: Any) -> str:
    """Short human label for the asset row -- never the script body."""
    text = " ".join(str(title or "").split())[:180]
    label = f"render of content_version {content_version_id}"
    return f"{label}: {text}" if text else label


def _cleanup(path: pathlib.Path) -> None:
    """Remove a partial artefact so a failed render is never mistaken for a good one."""
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def _write_thumbnail(video_path: pathlib.Path, thumbnail_path: pathlib.Path,
                     seconds: float) -> pathlib.Path | None:
    """Best-effort preview frame. The MP4 is the deliverable; a failed PNG is only a warning."""
    argv = build_thumbnail_argv(video_path, thumbnail_path, seconds)
    try:
        _run(argv, what="ffmpeg thumbnail", timeout=THUMBNAIL_TIMEOUT)
    except RenderError as error:
        log.warning("render: thumbnail failed (%s); keeping the MP4", _safe_error(error, 200))
        return None
    return thumbnail_path if thumbnail_path.is_file() else None


# --------------------------------------------------------------------------- helpers for callers
def enqueue_render(content_version_id: str, force: bool = False) -> str:
    """Queue one render job and return its job id (payload ``{content_version_id}``).

    ``force=True`` re-renders a content version whose MP4 already exists. Validates only the
    uuid: the job itself re-checks the row (status, assets, script) when it runs, so queueing
    against a stale id fails visibly instead of silently.
    """
    content_id = _uuid_text(content_version_id, "content_version_id")
    payload: dict[str, Any] = {"content_version_id": content_id}
    if _truthy(force):
        payload["force"] = True
    job_id = jobs.enqueue(RENDER_JOB_KIND, payload)
    log.info("render: queued job %s for content_version %s (force=%s)",
             job_id, content_id, payload.get("force", False))
    return str(job_id)


def render_status(content_version_id: str) -> dict:
    """Report what has been rendered for one content version (workspace-scoped read).

    ``rendered`` is honest about the filesystem: it is true only when ``meta.render`` is set
    *and* that file still exists under MEDIA. Never raises: a malformed id or a row outside
    this workspace answers ``found: False`` (a status probe fails closed, like
    ``approval.is_valid``), so an unknown id is a 200 with an honest answer, not a 500.
    """
    text = "" if content_version_id is None else str(content_version_id).strip()
    missing = {
        "content_version_id": text,
        "found": False,
        "title": None,
        "status": "",
        "render": None,
        "render_status": None,
        "render_error": None,
        "render_meta": {},
        "rendered": False,
        "path": None,
        "url": None,
    }
    try:
        content_id = _uuid_text(text, "content_version_id")
    except ValueError:
        return missing
    rows = query(WS, SELECT_CONTENT_SQL, (WS, content_id))
    if not rows:
        return missing
    row = dict(rows[0])
    meta = _meta(row.get("meta"))
    relative = _render_rel(meta)
    path = _resolve_media(relative) if relative else None
    exists = bool(path is not None and path.is_file())
    render_meta = _meta(meta.get("render_meta"))
    return {
        "content_version_id": content_id,
        "found": True,
        "title": row.get("title"),
        "status": str(row.get("status") or ""),
        "render": relative,
        "render_status": meta.get("render_status"),
        "render_error": meta.get("render_error"),
        "render_meta": render_meta,
        "rendered": bool(relative and exists),
        "path": str(path) if exists else None,
        "url": f"/media/{relative}" if relative else None,
    }


# Registering on import replaces the placeholder jobs.py installs for kind "render".
jobs.register(RENDER_JOB_KIND, render)

__all__ = [
    "RenderError",
    "render",
    "enqueue_render",
    "render_status",
    "build_ffmpeg_argv",
    "build_thumbnail_argv",
    "media_dir",
    "tts_url",
    "RENDER_JOB_KIND",
    "RENDER_MODEL",
    "RENDER_LICENCE",
    "RENDERABLE_STATUSES",
    "USAGE_KIND",
    "USAGE_UNIT",
    "USAGE_PROVIDER",
    "USAGE_MODEL",
    "WIDTH",
    "HEIGHT",
    "FPS",
    "MIN_SLIDE_SECONDS",
    "TTS_TIMEOUT",
    "VIDEO_TIMEOUT",
    "THUMBNAIL_TIMEOUT",
    "ERROR_CHARS",
    "DEFAULT_TTS_URL",
    "DEFAULT_TTS_VOICE",
    "DEFAULT_TTS_MODEL",
    "SELECT_CONTENT_SQL",
    "SELECT_ASSETS_SQL",
    "UPDATE_CONTENT_SQL",
    "INSERT_ASSET_SQL",
    "INSERT_USAGE_SQL",
]
