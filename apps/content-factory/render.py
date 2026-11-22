"""Render job for CreatorOS Lite: approved content_version -> real vertical MP4.

The job is a plain ``jobs.py`` handler registered on import::

    import render as creator_render  # noqa: F401 - import registers the real "render" job handler

    job_id = creator_render.enqueue_render(content_version_id, force=False)
    state  = creator_render.render_status(content_version_id)

Pipeline (all local, no paid API)::

    content_version (status review)
        -> [optional] music bed: an attached asset, or music.generate(brief, seconds) [GPU lane]
        -> POST script to Kokoro TTS  (TTS_URL, OpenAI-compatible /v1/audio/speech)
        -> write the audio to MEDIA/renders/<id>.wav
        -> [default] whisper.cpp ASR: MEDIA/renders/<id>.wav -> cleaned MEDIA/renders/<id>.srt
        -> ffmpeg: N images -> 1080x1920 slideshow + voice (+ bed) (+ burned-in subtitles)
                   -> MEDIA/renders/<id>.mp4
        -> ffmpeg: one frame -> MEDIA/renders/<id>.png
        -> asset row + provenance + usage_entry + content_version.meta.render (one transaction)
        -> content_version (status review again)

Background music bed
--------------------
The voice stays the master. The bed is optional and never changes the video geometry::

    enqueue_render(cid, force=False, music_asset_id=None, music_brief=None, music_seconds=30)

Resolution order (implemented in ``_music_options``):

1. explicit ``music_asset_id`` -- the ``asset`` row is loaded and its ``file`` must exist under
   MEDIA, otherwise the job fails with a **non-retryable** ``RenderError``;
2. else ``music_brief`` -> ``music.generate(brief, seconds=music_seconds)``. The ACE-Step
   adapter records its own asset row, provenance and ``usage_entry`` (kind ``other``) line, so
   this module never duplicates them -- it only uses the returned ``{asset_id, file, ...}``;
3. else ``content_version.meta->>'music_asset_id'`` as a fallback.

No music option means exactly the pre-music behaviour (payload ``{content_version_id}``, the
same argv, no extra DB read). The bed is recorded in ``meta.render_meta.music`` (asset id,
file, brief, seconds, model, licence, volume); ``meta.render`` stays the plain MP4 path string
and the render's own provenance/ledger rows are unchanged (``kind='render'``, local, 0 minor
units).

ffmpeg with a bed: the images are inputs ``0..N-1``, the voice is input ``N`` and the bed is
input ``N+1`` -- the indices are computed from the image count, never hard-coded::

    [N+1:a]volume=0.15[m];[N:a][m]amix=inputs=2:duration=first:dropout_transition=0[a]

``-map "[a]"`` replaces ``-map "N:a"``; ``-shortest``, libx264/yuv420p 1080x1920 and aac are
unchanged, and the argv is still a list (never a shell string).

Idempotency with music: the no-op check includes the music identity. A second job carrying the
*same* bed is a no-op (no second TTS, no ffmpeg, no GPU generation). A job that would *add or
change* the bed on a content_version that already has a render is refused with a non-retryable
error until the caller passes ``force=True`` -- deliberately: adding a bed must not silently
spend a TTS call, an ffmpeg run and possibly a GPU music generation, and a re-enqueue must
never silently keep an artefact that differs from the request. (``jobs.py`` retries every
handler exception up to ``MAX_ATTEMPTS``, so a refused job also needs the operator to correct
the call instead of relying on the queue.) A plain re-enqueue *without* music options keeps the
old behaviour: the existing MP4 is reused even if it was rendered with a bed.

Burned-in subtitles
-------------------
Subtitles are **on by default** (:data:`SUBTITLES_DEFAULT`) and they never fail the job: they
are a presentation upgrade, not a deliverable. The voiceover WAV that ``_speak`` just wrote is
the ASR input (no second TTS call), the cleaned SRT is written beside it as
``MEDIA/renders/<id>.srt`` by ``subtitles.write_srt``, and the libass filter fragment is
appended to the ``[outv]`` chain::

    [v0][v1]concat=n=2:v=1:a=0,subtitles='<abs srt>':force_style='...'[outv]

so the ``-map``s, ``-shortest``, libx264/yuv420p 1080x1920 and aac are unchanged. Turn it off
with ``enqueue_render(..., subtitles=False)``, a payload ``{"subtitles": false}`` or
``content_version.meta.subtitles = false``. The default is ON because the lab owns the local
whisper.cpp container, the call is local, and the SRT is itself useful evidence.

Degrade, never fail: if ``subtitles.py`` is missing from the image, whisper is unreachable or
returns no usable cues, the SRT cannot be written, or the ffmpeg run *with* the filter fails,
the render is retried once without the filter, the unsubtitled MP4 is kept and
``meta.render_meta.subtitles`` records ``{"error": "<safe text>"}``. On success it records
``{"file", "segments", "chars", "language"}``; it is ``None`` when subtitles were explicitly
disabled.

Idempotency: the effective subtitles flag is part of the no-op check. The same flag reuses the
MP4 (no second ASR/ffmpeg run); *changing* it (adding subtitles to a render without them, or
removing them from a subtitled render) is refused with a non-retryable error until the payload
carries ``{"force": true}``. A legacy render whose ``render_meta`` has no ``subtitles`` key is
treated as matching any request (no evidence of a mismatch -- same leniency a plain re-enqueue
with a bed already gets).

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
* a subtitles failure never yields a failed render: it degrades to the unsubtitled MP4 with the
  reason in ``meta.render_meta.subtitles.error`` (see "Burned-in subtitles");
* idempotent: when ``meta.render`` already points at an existing file the job is a no-op
  unless the payload says ``{"force": true}`` -- except that a job which would add or change
  the music bed is refused (non-retryable) until it is forced, see "Background music bed";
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
from collections.abc import Collection, Mapping
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

import jobs
import provenance
from db import WS, execute, query, tx

try:  # the ACE-Step adapter ships in the same image; keep this module importable without it
    import music
except ImportError:  # pragma: no cover - only a deployment that lost music.py
    music = None  # type: ignore[assignment]

try:  # the whisper.cpp subtitles lane; a deployment without it renders unsubtitled
    import subtitles
except ImportError:  # pragma: no cover - only a deployment that lost subtitles.py
    subtitles = None  # type: ignore[assignment]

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

# Music bed (optional). The bed sits at 0.15 (~-16.5 dB) under a full-scale voice: audible as
# a bed, never competing with the narration. Provenance for a generated bed is the adapter's
# job (music.py writes its own asset/provenance/usage rows).
MUSIC_VOLUME = 0.15
#: ``music_seconds`` default; mirrors ``music.DEFAULT_SECONDS`` (30).
MUSIC_DEFAULT_SECONDS = 30
MUSIC_MIN_SECONDS = 1
MUSIC_MAX_SECONDS = 300
MUSIC_MAX_BRIEF_CHARS = 2000

# Burned-in subtitles (default ON; graceful fallback -- see "Burned-in subtitles"). The style
# and the SRT cleaning live in subtitles.py; only the flag is owned here.
SUBTITLES_DEFAULT = True
#: Suffixes that can never be slideshow stills (audio/video). Attached assets and the bed must
#: never receive the image ``-loop 1 -t <per>`` options: ffmpeg exits 8 ("Option loop not
#: found") for an audio input opened that way -- a real failure seen in the lab.
NON_IMAGE_SUFFIXES = frozenset({
    ".flac", ".wav", ".mp3", ".ogg", ".oga", ".opus", ".m4a", ".aac", ".wma", ".aiff",
    ".aif", ".alac", ".amr", ".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi", ".wmv",
    ".flv", ".mpeg", ".mpg", ".ts",
})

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
    content row is not). ``jobs.py`` honours it: a non-retryable error marks the job
    ``failed`` immediately instead of burning the retry budget.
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
    """Validate a uuid argument before it reaches Postgres; raise ValueError.

    Returns the canonical hyphenated form: ``UUID()`` accepts ``urn:uuid:…`` and
    brace forms, and binding the raw text to a uuid column would raise a psycopg
    InvalidTextRepresentation instead of the intended not-found result.
    """
    text = "" if value is None else str(value).strip()
    if not text:
        raise ValueError(f"{field} is required")
    try:
        return str(UUID(text))
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"{field} must be a valid UUID") from None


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


def _same_media_path(first: Any, second: Any) -> bool:
    """Do two paths point at the same file? Portable (case-insensitive on Windows)."""
    try:
        left = os.path.normcase(os.path.normpath(str(pathlib.Path(first))))
        right = os.path.normcase(os.path.normpath(str(pathlib.Path(second))))
    except (TypeError, ValueError):
        return False
    return left == right


def _is_non_image(file_name: Any) -> bool:
    """True when the name's suffix is a known audio/video type -- such a file is never a slide.

    ``asset_ids`` may legitimately contain the music bed (the dashboard can attach a music
    asset to a content version). Sliding such a file would open it with the still-image
    ``-loop 1 -t <per>`` options, which ffmpeg rejects for an audio demuxer with exit code 8
    ("Option loop not found"); the bed must only ever be a plain audio ``-i``.
    """
    if not isinstance(file_name, str) or not file_name.strip():
        return False
    suffix = pathlib.PurePosixPath(file_name.strip().replace("\\", "/")).suffix.lower()
    return suffix in NON_IMAGE_SUFFIXES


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


# --------------------------------------------------------------------------- music bed
# The bed is optional. Parsing is separated from resolution so the idempotency check can
# compare the *requested* identity with the rendered one without generating anything (a brief
# can cost a GPU run). Everything here is argv-free, network-free and never logs a brief body.
def _parse_music_seconds(value: Any, default: int = MUSIC_DEFAULT_SECONDS) -> int:
    """Coerce ``music_seconds`` to an int inside the adapter's bounds; raise ``ValueError``."""
    if value is None or (isinstance(value, str) and not value.strip()):
        number = int(default)
    elif isinstance(value, bool):
        raise ValueError("music_seconds must be an integer")
    elif isinstance(value, int):
        number = value
    else:
        text = str(value).strip()
        if not text.isdigit():
            raise ValueError("music_seconds must be an integer")
        number = int(text)
    minimum = int(getattr(music, "MIN_SECONDS", MUSIC_MIN_SECONDS) or MUSIC_MIN_SECONDS)
    maximum = int(getattr(music, "MAX_SECONDS", MUSIC_MAX_SECONDS) or MUSIC_MAX_SECONDS)
    if not minimum <= number <= maximum:
        raise ValueError(f"music_seconds must be between {minimum} and {maximum}")
    return number


def _parse_music_brief(value: Any) -> str | None:
    """Normalised brief (whitespace collapsed) or None when blank; raise ``ValueError``."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    if not isinstance(value, str):
        raise ValueError("music_brief must be a string")
    text = " ".join(value.split())
    if not text:
        return None
    limit = int(getattr(music, "MAX_BRIEF_CHARS", MUSIC_MAX_BRIEF_CHARS)
                or MUSIC_MAX_BRIEF_CHARS)
    if len(text) > limit:
        raise ValueError(f"music_brief is too long (max {limit} characters)")
    return text


def _parse_music_asset_id(value: Any) -> int | None:
    """Positive integer asset id, or None when unset; raise ``ValueError`` on garbage."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise ValueError("music_asset_id must be a positive integer")
    if isinstance(value, int):
        number = value
    else:
        text = str(value).strip()
        if not text.isdigit():
            raise ValueError("music_asset_id must be a positive integer")
        number = int(text)
    if number <= 0:
        raise ValueError("music_asset_id must be a positive integer")
    return number


def _normalised(value: Any) -> str:
    """Whitespace-collapsed text for identity comparisons (never raises)."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    return "" if value is None else " ".join(str(value).split())


def _music_identity(entry: Any) -> dict[str, Any]:
    """The comparable part of a bed record (stored/requested/payload); never raises.

    Accepts both shapes this module uses: the stored/rendered record (``asset_id``, ``file``,
    ``brief``, ``seconds``) and the enqueue payload (``music_asset_id``, ``music_brief``,
    ``music_seconds``) -- the latter only for log labels.
    """
    if not isinstance(entry, Mapping):
        return {}
    identity: dict[str, Any] = {}
    try:
        asset_id = int(entry.get("asset_id", entry.get("music_asset_id")))
    except (TypeError, ValueError):
        asset_id = 0
    if asset_id > 0:
        identity["asset_id"] = asset_id
    name = _normalised(entry.get("file"))
    if name:
        identity["file"] = name
    brief = _normalised(entry.get("brief", entry.get("music_brief")))
    if brief:
        identity["brief"] = brief
    try:
        seconds = int(entry.get("seconds", entry.get("music_seconds")))
    except (TypeError, ValueError):
        seconds = 0
    if seconds > 0:
        identity["seconds"] = seconds
    return identity


def _same_music(stored: Any, requested: Any) -> bool:
    """Is the requested bed provably the one already rendered?

    Identity is matched strongest-first: asset id, then file name, then (brief + seconds).
    A brief-generated bed records all three, so a later explicit asset id or the same brief
    still matches; a bed attached purely by asset id cannot be proven equal to a brief, which
    is exactly what the force=True rule is for.
    """
    stored_identity = _music_identity(stored)
    requested_identity = _music_identity(requested)
    if not stored_identity or not requested_identity:
        return False
    if "asset_id" in stored_identity and "asset_id" in requested_identity:
        return stored_identity["asset_id"] == requested_identity["asset_id"]
    if "file" in stored_identity and "file" in requested_identity:
        return stored_identity["file"] == requested_identity["file"]
    if "brief" in stored_identity and "brief" in requested_identity:
        stored_seconds = stored_identity.get("seconds")
        requested_seconds = requested_identity.get("seconds")
        return stored_identity["brief"] == requested_identity["brief"] and (
            stored_seconds is None
            or requested_seconds is None
            or stored_seconds == requested_seconds
        )
    return False


def _music_label(entry: Any) -> str:
    """Short, safe description of a bed for logs/errors (never a full brief body)."""
    identity = _music_identity(entry)
    if not identity:
        return "no music bed"
    if "asset_id" in identity:
        file_name = identity.get("file")
        return f"asset {identity['asset_id']}" + (f" ({file_name})" if file_name else "")
    if "brief" in identity:
        seconds = identity.get("seconds")
        return f"brief {identity['brief']!r}" + (f" ({seconds}s)" if seconds else "")
    return f"file {identity.get('file')}"


def _stored_music(meta: Mapping[str, Any]) -> dict[str, Any]:
    """The bed recorded on a previous render (``meta.render_meta.music``), or ``{}``."""
    render_meta = _meta(meta.get("render_meta"))
    stored = render_meta.get("music")
    return dict(stored) if isinstance(stored, Mapping) else {}


def _load_music_asset(asset_id: int) -> dict[str, Any]:
    """Load an explicitly attached bed; a missing row or file is a non-retryable error."""
    rows = query(WS, SELECT_ASSETS_SQL, ([asset_id],))
    row = dict(rows[0]) if rows else {}
    if not row:
        raise RenderError(
            f"music_asset_id {asset_id} is not in the asset table", retryable=False
        )
    name = row.get("file")
    path = _resolve_media(name)
    if path is None:
        raise RenderError(
            f"music_asset_id {asset_id} has an unusable file name", retryable=False
        )
    if not path.is_file():
        raise RenderError(
            f"music_asset_id {asset_id} file is not present under MEDIA "
            f"({str(name)[:120]!r})",
            retryable=False,
        )
    return {
        "asset_id": asset_id,
        "file": str(name),
        "path": path,
        "brief": None,
        "seconds": None,
        "model": row.get("model"),
        "licence": row.get("licence"),
        "source": "asset",
    }


def _music_options(body: Mapping[str, Any], meta: Mapping[str, Any]) -> dict[str, Any] | None:
    """Parse the requested bed from the payload (+ the content-meta fallback).

    Returns None when no music is requested, in which case the handler behaves exactly as it
    did before music support. An explicit asset id is resolved here (one DB read + one file
    check, no network): that is cheap, and it surfaces a configuration error before any work
    is claimed. A brief is *not* generated here -- see ``_resolve_music_bed``.
    """
    try:
        asset_id = _parse_music_asset_id(body.get("music_asset_id"))
        if asset_id is not None:
            return _load_music_asset(asset_id)
        brief = _parse_music_brief(body.get("music_brief"))
        if brief is not None:
            return {
                "asset_id": None,
                "file": None,
                "path": None,
                "brief": brief,
                "seconds": _parse_music_seconds(body.get("music_seconds")),
                "model": None,
                "licence": None,
                "source": "brief",
            }
        fallback = _parse_music_asset_id(meta.get("music_asset_id"))
    except ValueError as error:
        raise RenderError(_safe_error(error), retryable=False) from None
    if fallback is None:
        return None
    return _load_music_asset(fallback)


def _resolve_music_bed(choice: dict[str, Any] | None) -> dict[str, Any] | None:
    """Turn a parsed choice into a usable bed: load it (done) or generate it from the brief.

    ``music.generate`` is idempotent and records its own asset/provenance/usage rows -- this
    function only consumes its result, so no ledger or provenance row is duplicated here. A
    music-lane outage is retryable; missing configuration / a bad brief is not.
    """
    if choice is None:
        return None
    if choice.get("source") != "brief":
        return choice

    module = music
    if module is None or not callable(getattr(module, "generate", None)):
        raise RenderError(
            "music bed: the music module is not installed; cannot generate a bed",
            retryable=False,
        )
    request_error = getattr(module, "MusicRequestError", ())
    try:
        result = module.generate(choice["brief"], seconds=choice["seconds"])
    except Exception as error:  # noqa: BLE001 - the adapter's typed errors are classified below
        raise RenderError(
            f"music bed: {_safe_error(error)}",
            retryable=isinstance(error, request_error),
        ) from None
    if not isinstance(result, Mapping):
        raise RenderError("music bed: the adapter returned no asset", retryable=False)
    try:
        asset_id = _parse_music_asset_id(result.get("asset_id"))
    except ValueError:
        asset_id = None
    if asset_id is None:
        raise RenderError("music bed: the adapter returned no usable asset id", retryable=False)
    name = result.get("file")
    path = _resolve_media(name)
    if path is None or not path.is_file():
        raise RenderError(
            f"music bed: asset {asset_id} file is not present under MEDIA", retryable=False
        )
    try:
        seconds = int(result.get("seconds") or choice["seconds"])
    except (TypeError, ValueError):
        seconds = choice["seconds"]
    return {
        "asset_id": asset_id,
        "file": str(name),
        "path": path,
        "brief": choice["brief"],
        "seconds": seconds,
        "model": result.get("model"),
        "licence": result.get("licence"),
        "source": "brief",
    }


# --------------------------------------------------------------------------- subtitles
# Burned-in subtitles are a presentation upgrade, never a deliverable: every failure here
# degrades to the unsubtitled MP4 and records the reason in meta.render_meta.subtitles. The
# flag is parsed before any work is claimed (cheap, no network); the ASR call + SRT write
# happen after the TTS (the voice WAV is the ASR input -- no second TTS call).
def _subtitles_requested(body: Mapping[str, Any], meta: Mapping[str, Any]) -> bool:
    """Effective subtitles flag: payload, then ``content_version.meta``, then default ON.

    An explicit ``None``/falsey value disables subtitles; an absent key keeps
    :data:`SUBTITLES_DEFAULT`. Truthiness uses the same parser as ``force`` so a form post
    can send ``"true"``/``"0"``.
    """
    for source in (body, meta):
        if not isinstance(source, Mapping) or "subtitles" not in source:
            continue
        value = source.get("subtitles")
        return False if value is None else _truthy(value)
    return SUBTITLES_DEFAULT


#: Render styles. "slideshow" is the historical argv (hard cuts, letterboxed). "story" fills the
#: frame and gives each still a camera move (push-in / pan / pull-out, cycling), crossfades
#: between stills, a vignette, music ducked under the voice and loudness normalised for social.
STYLES = ("slideshow", "story")
STYLE_DEFAULT = "slideshow"
STORY_XFADE = 0.5
STORY_LUFS = -14


def _parse_style(value: Any) -> str:
    text = str(value or "").strip().lower() or STYLE_DEFAULT
    if text not in STYLES:
        raise ValueError(f"style must be one of {', '.join(STYLES)}")
    return text


def _style_requested(body: Mapping[str, Any], meta: Mapping[str, Any]) -> str:
    """Effective style: payload, then ``content_version.meta``, then the default; unknown -> default."""
    for source in (body, meta):
        if isinstance(source, Mapping) and source.get("style"):
            try:
                return _parse_style(source.get("style"))
            except ValueError:
                return STYLE_DEFAULT
    return STYLE_DEFAULT


def _story_move(index: int, frames: int) -> str:
    """zoompan expression for slide ``index``: push-in, pan right, pull-out (cycling)."""
    centre = "y='ih/2-(ih/zoom/2)'"
    kind = index % 3
    if kind == 0:
        return f"zoompan=z='min(1+0.15*on/{frames},1.15)':x='iw/2-(iw/zoom/2)':{centre}"
    if kind == 1:
        return f"zoompan=z=1.12:x='(iw-iw/zoom)*on/{frames}':{centre}"
    return f"zoompan=z='max(1.18-0.18*on/{frames},1.0)':x='iw/2-(iw/zoom/2)':{centre}"


def _stored_subtitles(meta: Mapping[str, Any]) -> dict[str, Any]:
    """The subtitles record of a previous render as a state: burned / none / error / unknown."""
    render_meta = _meta(meta.get("render_meta"))
    if "subtitles" not in render_meta:
        return {"state": "unknown"}  # legacy render, predates the feature
    value = render_meta.get("subtitles")
    if value is None:
        return {"state": "none"}
    if isinstance(value, Mapping):
        if value.get("file"):
            return {"state": "burned", "file": str(value.get("file"))}
        if value.get("error"):
            return {"state": "error"}
    return {"state": "unknown"}


def _same_subtitles(stored: Mapping[str, Any], requested: bool) -> bool:
    """Is the requested subtitles flag provably the one already rendered?

    A burned render matches a subtitled request; a render without subtitles matches an
    unsubtitled request; a recorded error matches the request that produced it (the same call
    again would not change the artefact -- ``force=True`` is how an ASR retry is asked for). An
    unknown (legacy) record matches anything, exactly like the plain music re-enqueue rule.
    """
    state = stored.get("state")
    if state == "burned":
        return requested is True
    if state == "none":
        return requested is False
    return True  # "error" and "unknown": no provable mismatch


def _subtitles_label(record: Any) -> str:
    """Short, safe description of the subtitles state for logs (never the transcript body)."""
    if not isinstance(record, Mapping):
        return "no subtitles"
    if record.get("file"):
        return f"subtitles {record.get('file')} ({record.get('segments')} cues)"
    return "no subtitles (ASR failed)"


def _prepare_subtitles(
    content_version_id: str,
    audio_path: pathlib.Path,
    requested: bool,
) -> tuple[str | None, dict[str, Any] | None]:
    """Transcribe the voice track and return ``(filter_fragment, meta)``; never raises.

    ``(None, None)`` when subtitles are disabled; ``(None, {"error": ...})`` on any failure.
    On success the fragment is appended to the ``[outv]`` chain and the meta is the evidence
    record ``{"file", "segments", "chars", "language"}``.
    """
    if not requested:
        return None, None
    renders = media_dir() / RENDERS_SUBDIR

    def fail(message: str) -> tuple[None, dict[str, Any]]:
        """Record a fallback reason and leave no SRT behind that the meta does not claim."""
        _unlink_srt(renders, content_version_id)
        return None, {"error": message}

    module = subtitles
    if module is None or not callable(getattr(module, "transcribe", None)):
        return fail("the subtitles module is not installed in this image")

    try:
        info = module.transcribe(audio_path)
    except Exception as error:  # noqa: BLE001 - any ASR failure degrades, never fails the job
        message = _safe_error(error)
        log.warning(
            "render: ASR for content_version %s failed (%s); rendering unsubtitled",
            content_version_id, message,
        )
        return fail(message)
    if not isinstance(info, Mapping):
        return fail("the ASR returned no transcript")
    srt = info.get("srt")
    try:
        segments = int(info.get("segments") or 0)
        chars = int(info.get("chars") or 0)
    except (TypeError, ValueError):
        segments = chars = 0
    if not isinstance(srt, str) or not srt.strip() or segments <= 0:
        return fail("the ASR returned no usable cues")

    try:
        srt_path = module.write_srt(content_version_id, srt)
        fragment = module.subtitles_filter(str(srt_path))
    except Exception as error:  # noqa: BLE001 - an unusable SRT degrades like an ASR failure
        message = _safe_error(error)
        log.warning(
            "render: subtitles for content_version %s could not be prepared (%s)",
            content_version_id, message,
        )
        return fail(message)

    relative = _rel_from_media(srt_path)
    if relative is None:
        return fail("the SRT was written outside MEDIA")
    language = info.get("language")
    log.info(
        "render: content_version %s transcript %s (%s cues, %s chars)",
        content_version_id, relative, segments, chars,
    )
    return fragment, {
        "file": relative,
        "segments": segments,
        "chars": chars,
        "language": language if isinstance(language, str) else None,
    }


def _unlink_srt(renders: pathlib.Path, content_version_id: str) -> None:
    """Remove a stale SRT so the files on disk always match ``meta.render_meta.subtitles``."""
    try:
        path = renders / f"{content_version_id}.srt"
        if path.is_file():
            path.unlink()
    except OSError:
        pass


# --------------------------------------------------------------------------- ffmpeg commands
def build_ffmpeg_argv(
    images: list[pathlib.Path] | tuple[pathlib.Path, ...],
    audio_path: pathlib.Path,
    output_path: pathlib.Path,
    seconds: float,
    music_path: pathlib.Path | None = None,
    *,
    music_volume: float = MUSIC_VOLUME,
    subtitles_filter: str | None = None,
    style: str = STYLE_DEFAULT,
) -> list[str]:
    """Build the render argv (``style="story"`` -> :func:`_build_story_argv`); else the slideshow argv: N stills + voiceover (+ optional bed) -> 1080x1920 MP4.

    Every image is looped for ``max(MIN_SLIDE_SECONDS, seconds / n)`` seconds, scaled to fit
    inside 1080x1920, padded (letterboxed, black) to exactly 1080x1920, normalised to yuv420p
    at 30 fps, then concatenated. Only images get ``-loop 1 -t <per>``; the voice and the bed
    are plain ``-i <path>`` inputs (an audio file must never receive the image options). Inputs
    are appended in this order: the images (one ``-i`` each), the voice, then -- only with
    ``music_path`` -- the bed; an image entry that points at the bed file is dropped, so the bed
    is never opened twice. The stream labels are therefore computed from the image count, never
    hard-coded: voice is ``[N:a]``, music is ``[N+1:a]``. With a bed, the voice stays the master
    of the mix (``amix=inputs=2:duration=first`` means the mix ends with the voice) and the bed
    is scaled by ``music_volume`` (0.15 ~ -16.5 dB); ``-shortest`` still trims the video to the
    voice.

    ``subtitles_filter`` is the already-escaped libass fragment from
    ``subtitles.subtitles_filter``; when given it is appended to the ``[outv]`` chain
    (``concat=...,subtitles='<abs srt>':force_style='...'[outv]``), so the maps, ``-shortest``
    and the audio graph are untouched. Passing ``None`` produces exactly the historical argv.

    Pure function: no process is started, which is what the tests assert on. The argv is a
    list -- it is never joined into a shell string.
    """
    if not images:
        raise ValueError("build_ffmpeg_argv: at least one image is required")
    slide_paths = [pathlib.Path(image) for image in images]
    if music_path is not None:
        # The bed is an audio input, never a slide: drop any image entry that points at the bed
        # (the content's asset_ids can contain the bed asset) so no file is opened twice and an
        # audio file can never receive the still-image "-loop 1 -t <per>" triplet.
        bed = pathlib.Path(music_path)
        slide_paths = [path for path in slide_paths if not _same_media_path(path, bed)]
        if not slide_paths:
            raise ValueError("build_ffmpeg_argv: the music bed cannot also be the only image")
    if _parse_style(style) == "story":
        return _build_story_argv(slide_paths, audio_path, output_path, seconds, music_path,
                                 music_volume=music_volume, subtitles_filter=subtitles_filter)
    count = len(slide_paths)
    per_slide = max(MIN_SLIDE_SECONDS, float(seconds) / count)
    voice_index = count  # audio inputs follow the video inputs
    music_index = count + 1

    argv: list[str] = [_ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error"]
    for image in slide_paths:
        argv += ["-loop", "1", "-t", f"{per_slide:.3f}", "-i", str(image)]
    argv += ["-i", str(audio_path)]
    if music_path is not None:
        argv += ["-i", str(music_path)]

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
    if subtitles_filter:
        # Burn the subtitles into the concatenated video (the same [outv] output label), so
        # -map "[outv]", -shortest and the audio graph below are exactly unchanged.
        chain = chains[-1][: -len("[outv]")] + "," + subtitles_filter + "[outv]"
        chains[-1] = chain
    if music_path is not None:
        volume = f"{float(music_volume):g}"
        chains.append(f"[{music_index}:a]volume={volume}[m]")
        chains.append(
            f"[{voice_index}:a][m]amix=inputs=2:duration=first:dropout_transition=0[a]"
        )

    argv += [
        "-filter_complex", ";".join(chains),
        "-map", "[outv]",
        "-map", "[a]" if music_path is not None else f"{voice_index}:a",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-profile:v", "high",
        "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2",
        "-movflags", "+faststart",
        "-shortest",
        str(output_path),
    ]
    return argv


def _build_story_argv(
    slide_paths: list[pathlib.Path],
    audio_path: pathlib.Path,
    output_path: pathlib.Path,
    seconds: float,
    music_path: pathlib.Path | None,
    *,
    music_volume: float,
    subtitles_filter: str | None,
) -> list[str]:
    """Story style: filled frame, a camera move per still, crossfades, ducked bed, loudnorm.

    Same input order and labels as the slideshow (images, voice, optional bed). Slides overlap
    by :data:`STORY_XFADE`, so each one is lengthened to keep the cut as long as the voice.
    """
    count = len(slide_paths)
    xf = STORY_XFADE if count > 1 else 0.0
    per_slide = max(MIN_SLIDE_SECONDS, (float(seconds) + xf * (count - 1)) / count)
    frames = max(1, int(round(per_slide * FPS)))
    voice_index, music_index = count, count + 1

    argv: list[str] = [_ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error"]
    for image in slide_paths:
        argv += ["-loop", "1", "-framerate", str(FPS), "-t", f"{per_slide:.3f}", "-i", str(image)]
    argv += ["-i", str(audio_path)]
    if music_path is not None:
        argv += ["-i", str(music_path)]

    chains: list[str] = []
    for index in range(count):
        chains.append(
            f"[{index}:v]"
            f"scale={WIDTH * 2}:{HEIGHT * 2}:force_original_aspect_ratio=increase,"
            f"crop={WIDTH * 2}:{HEIGHT * 2},"
            f"{_story_move(index, frames)}:d=1:s={WIDTH}x{HEIGHT}:fps={FPS},"
            # trailing fps: in ffmpeg 7.x setpts marks the rate unknown (1/0) and xfade refuses it
            f"setsar=1,format=yuv420p,trim=duration={per_slide:.3f},setpts=PTS-STARTPTS,fps={FPS}"
            f"[v{index}]"
        )
    last = "v0"
    for index in range(1, count):
        offset = index * (per_slide - xf)
        out = f"x{index}"
        transition = "fadewhite" if index == count - 1 and count > 2 else "smoothleft"
        chains.append(f"[{last}][v{index}]xfade=transition={transition}:duration={xf:g}"
                      f":offset={offset:.3f},fps={FPS}[{out}]")
        last = out
    tail = "vignette=PI/5,fade=t=in:d=0.3"
    if subtitles_filter:
        tail += "," + subtitles_filter
    chains.append(f"[{last}]{tail}[outv]")

    loud = f"loudnorm=I={STORY_LUFS}:TP=-1.5"
    if music_path is not None:
        volume = f"{max(float(music_volume), 0.35):g}"   # ducking pulls it down under the voice
        chains.append(f"[{voice_index}:a]asplit[vs][vm]")
        chains.append(f"[{music_index}:a]volume={volume}[m]")
        chains.append("[m][vs]sidechaincompress=threshold=0.05:ratio=6:attack=20:release=300[d]")
        chains.append(f"[vm][d]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,{loud}[a]")
    else:
        chains.append(f"[{voice_index}:a]{loud}[a]")

    argv += [
        "-filter_complex", ";".join(chains),
        "-map", "[outv]", "-map", "[a]",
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


def _repair_status(content_version_id: str, status: str, render_status: str = "ready") -> None:
    """Repair a stale non-``review`` row after a no-op/refusal (e.g. a crash mid-render).

    The artefact on disk is the deliverable, so the row is returned to ``review`` (the state
    the approval/schedule gate expects). Best effort: a failed repair must not change the
    outcome of the call.
    """
    if status == "review":
        return
    try:
        _patch_content(content_version_id, "review", {"render_status": render_status})
    except Exception:  # noqa: BLE001 - the file is the deliverable
        pass


def _resolve_images(
    asset_ids: list[int],
    *,
    exclude_ids: Collection[int] = (),
    exclude_path: pathlib.Path | None = None,
) -> list[tuple[int, pathlib.Path]]:
    """Load the attached assets and keep the ones usable as stills under MEDIA, in chosen order.

    A music/video file must never become a slide: the slideshow opens stills with
    ``-loop 1 -t <per>``, and ffmpeg exits 8 ("Option loop not found") when that triplet hits
    an audio input. So, besides the missing/unusable-file checks this always did, an asset is
    skipped when it is the music bed (by id or by resolved path) and when its suffix is a known
    audio/video type -- the content's ``asset_ids`` can legitimately contain the bed asset.
    """
    reserved = {int(value) for value in exclude_ids}
    rows = query(WS, SELECT_ASSETS_SQL, (asset_ids,))
    by_id: dict[int, dict] = {}
    for row in rows:
        try:
            by_id[int(row.get("id"))] = dict(row)
        except (TypeError, ValueError):
            continue

    images: list[tuple[int, pathlib.Path]] = []
    for asset_id in asset_ids:
        if asset_id in reserved:
            log.info("render: asset %s is the music bed; not using it as a slide", asset_id)
            continue
        row = by_id.get(asset_id)
        if row is None:
            log.warning("render: asset %s is referenced but missing from the asset table", asset_id)
            continue
        name = row.get("file")
        if _is_non_image(name):
            log.warning(
                "render: asset %s is an audio/video file; skipping it as a slide", asset_id,
            )
            continue
        path = _resolve_media(name)
        if path is None:
            log.warning("render: asset %s has an unusable file name; skipping", asset_id)
            continue
        if not path.is_file():
            log.warning("render: asset %s file is not present under MEDIA; skipping", asset_id)
            continue
        if exclude_path is not None and _same_media_path(path, exclude_path):
            log.info("render: asset %s is the music bed file; not using it as a slide", asset_id)
            continue
        images.append((asset_id, path))
    return images


# --------------------------------------------------------------------------- handler
def render(payload: dict) -> dict:
    """Job handler: content_version -> MP4 (+ thumbnail, provenance, ledger).

    Idempotent: a second run is a no-op while ``meta.render`` points at an existing file,
    unless the payload carries ``{"force": true}``. With a music bed the identity of the bed is
    part of that check: the same bed is a no-op, adding/replacing a bed on an existing render
    is refused (non-retryable) until the payload says ``{"force": true}``. The effective
    subtitles flag is part of that check too (see "Burned-in subtitles"): changing it needs
    ``force=True``. Raises RenderError on failure after the content row has been restored to
    ``review`` with ``meta.render_error`` set.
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
    # Cheap pre-flight: parse the requested bed (an explicit asset is also loaded/checked here;
    # a brief is only generated once we know the job will actually render) and the subtitles
    # flag (no network, no ASR yet).
    music_choice = _music_options(body, meta)
    subtitles_requested = _subtitles_requested(body, meta)
    style = _style_requested(body, meta)
    previous = _render_rel(meta)
    if not force and previous:
        existing = _resolve_media(previous)
        if existing is not None and existing.is_file():
            stored_music = _stored_music(meta)
            stored_subtitles = _stored_subtitles(meta)
            if music_choice is not None and not _same_music(stored_music, music_choice):
                # Never silently re-render (that could spend TTS, ffmpeg and a GPU generation)
                # and never silently keep an artefact that differs from the request.
                _repair_status(content_version_id, status)
                raise RenderError(
                    f"content_version {content_version_id} is already rendered and the "
                    f"requested music bed ({_music_label(music_choice)}) differs from the "
                    f"rendered one ({_music_label(stored_music)}); pass force=True to "
                    "re-render with that bed",
                    retryable=False,
                )
            if not _same_subtitles(stored_subtitles, subtitles_requested):
                # Subtitles are burned in (or deliberately absent): switching the setting
                # needs a re-render, and a re-render must not happen silently.
                _repair_status(content_version_id, status)
                rendered_with = "with" if stored_subtitles.get("state") == "burned" else "without"
                raise RenderError(
                    f"content_version {content_version_id} is already rendered "
                    f"{rendered_with} subtitles; pass force=True to re-render "
                    f"{'with' if subtitles_requested else 'without'} subtitles",
                    retryable=False,
                )
            log.info(
                "render: content_version %s already rendered (%s); no-op",
                content_version_id, previous,
            )
            _repair_status(content_version_id, status)
            render_meta = _meta(meta.get("render_meta"))
            return {
                "content_version_id": content_version_id,
                "video": previous,
                "reused": True,
                "render_meta": render_meta,
                "music": render_meta.get("music"),
                "subtitles": render_meta.get("subtitles"),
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
    # The bed is an audio input, never a slide. The content's asset_ids can contain the bed
    # asset (the dashboard attaches assets to the item), so exclude it by id and by file; any
    # other audio/video file is skipped inside _resolve_images as well.
    bed_asset_id = music_choice.get("asset_id") if music_choice else None
    bed_path = music_choice.get("path") if music_choice else None
    images = _resolve_images(
        asset_ids,
        exclude_ids=(bed_asset_id,) if bed_asset_id else (),
        exclude_path=bed_path,
    )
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
        # The bed is resolved first: a music-lane outage is visible before the TTS call, and a
        # generated bed stays usable (idempotent) if the TTS/ffmpeg step fails afterwards.
        music_bed = _resolve_music_bed(music_choice)
        audio_path, seconds = _speak(script, content_version_id, renders)
        # Subtitles: the voice WAV just written is the ASR input (no second TTS call). Any
        # failure returns an error record and no filter, so the render continues unsubtitled.
        subtitles_fragment, subtitles_meta = _prepare_subtitles(
            content_version_id, audio_path, subtitles_requested
        )
        if not subtitles_requested:
            _unlink_srt(renders, content_version_id)  # stale SRT from an earlier forced render
        slide_paths = [path for _, path in images]
        music_arg = music_bed["path"] if music_bed is not None else None
        argv = build_ffmpeg_argv(
            slide_paths,
            audio_path,
            video_path,
            seconds,
            music_path=music_arg,
            subtitles_filter=subtitles_fragment,
            style=style,
        )
        try:
            _run(argv, what="ffmpeg render", timeout=VIDEO_TIMEOUT)
        except RenderError as error:
            _cleanup(video_path)
            if subtitles_fragment is None:
                raise
            # Graceful fallback: a missing libass/font or an unusable SRT must not fail the job.
            # Re-render the same slideshow without the filter and keep the unsubtitled MP4.
            message = _safe_error(error)
            log.warning(
                "render: subtitles filter failed for content_version %s (%s); retrying "
                "unsubtitled", content_version_id, message,
            )
            subtitles_meta = {"error": f"subtitles filter failed: {message}"[:ERROR_CHARS]}
            _unlink_srt(renders, content_version_id)
            fallback_argv = build_ffmpeg_argv(
                slide_paths, audio_path, video_path, seconds, music_path=music_arg, style=style,
            )
            _run(
                fallback_argv,
                what="ffmpeg render (unsubtitled fallback)",
                timeout=VIDEO_TIMEOUT,
            )
        thumbnail = _write_thumbnail(video_path, thumbnail_path, seconds)
        # The voice file is transient: Whisper and ffmpeg have consumed it. Leaving it in
        # MEDIA leaks one unmanaged wav per render (it is not referenced by meta.render) and
        # the retention sweep would report it as an orphan later.
        _cleanup(audio_path)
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
    # The bed is recorded beside the render (meta.render stays the plain MP4 path scalar), so
    # the idempotency check and the dashboard can see exactly which bed is in the artefact.
    music_meta = None
    if music_bed is not None:
        music_meta = {
            "asset_id": music_bed["asset_id"],
            "file": music_bed["file"],
            "brief": music_bed.get("brief"),
            "seconds": music_bed.get("seconds"),
            "model": music_bed.get("model"),
            "licence": music_bed.get("licence"),
            "volume": MUSIC_VOLUME,
            "source": music_bed.get("source"),
        }
    patch = {
        "render": video_rel,
        "render_status": "ready",
        "render_error": None,
        "render_meta": {
            "path": video_rel,
            "audio": audio_rel,
            "audio_removed": True,
            "thumbnail": thumbnail_rel,
            "audio_seconds": round(float(seconds), 3),
            "slides": len(images),
            "width": WIDTH,
            "height": HEIGHT,
            "model": RENDER_MODEL,
            "music": music_meta,
            "subtitles": subtitles_meta,
            "style": style,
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
        "render: content_version %s rendered %s (%s slides, %.1fs audio, %s, %s)",
        content_version_id, video_rel, len(images), float(seconds),
        _music_label(music_meta), _subtitles_label(subtitles_meta),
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
        "music": music_meta,
        "subtitles": subtitles_meta,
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
def enqueue_render(
    content_version_id: str,
    force: bool = False,
    music_asset_id: int | str | None = None,
    music_brief: str | None = None,
    music_seconds: int | str | None = MUSIC_DEFAULT_SECONDS,
    subtitles: bool | None = None,
    style: str | None = None,
) -> str:
    """Queue one render job and return its job id. ``style`` ("slideshow" | "story") is carried
    only when given, so the default payload is unchanged.

    ``force=True`` re-renders a content version whose MP4 already exists (and is the only way
    to add/replace a music bed, or to change the subtitles setting, on an existing render --
    see the module docstring).

    Music bed (optional, keyword-only by convention; calling with just ``content_version_id``
    produces exactly the historical payload ``{"content_version_id": ...}``):

    * ``music_asset_id`` -- attach an existing ``asset`` row; its ``asset.file`` must exist
      under MEDIA. Wins over ``music_brief`` when both are given.
    * ``music_brief`` -- ask the ACE-Step adapter for a bed
      (``music.generate(brief, seconds=music_seconds)``); the adapter records its own asset,
      provenance and ledger rows.
    * ``music_seconds`` -- requested bed length (default 30, adapter bounds 1..300).

    ``subtitles`` is the burned-in subtitles flag: ``None`` (default) omits it from the payload
    and the job uses :data:`SUBTITLES_DEFAULT` (ON); ``True``/``False`` is carried explicitly so
    an operator can turn it off per render.

    Validates ids/values here (``ValueError``), but the job re-validates the row, the assets
    and the bed file when it runs: queueing against a stale id or a deleted file fails
    visibly in the job instead of silently.
    """
    content_id = _uuid_text(content_version_id, "content_version_id")
    asset_id = _parse_music_asset_id(music_asset_id)
    brief = None if asset_id is not None else _parse_music_brief(music_brief)
    payload: dict[str, Any] = {"content_version_id": content_id}
    if _truthy(force):
        payload["force"] = True
    if asset_id is not None:
        payload["music_asset_id"] = asset_id
    if brief is not None:
        payload["music_brief"] = brief
        payload["music_seconds"] = _parse_music_seconds(music_seconds)
    if subtitles is not None:
        payload["subtitles"] = _truthy(subtitles)
    if style is not None:
        payload["style"] = _parse_style(style)
    job_id = jobs.enqueue(RENDER_JOB_KIND, payload)
    log.info(
        "render: queued job %s for content_version %s (force=%s, music=%s, subtitles=%s)",
        job_id, content_id, payload.get("force", False), _music_label(payload),
        payload.get("subtitles", SUBTITLES_DEFAULT),
    )
    return str(job_id)


def render_status(content_version_id: str) -> dict:
    """Report what has been rendered for one content version (workspace-scoped read).

    ``rendered`` is honest about the filesystem: it is true only when ``meta.render`` is set
    *and* that file still exists under MEDIA. ``music`` mirrors ``meta.render_meta.music`` (the
    bed inside the artefact), ``None`` when the render has no bed; ``subtitles`` mirrors
    ``meta.render_meta.subtitles`` (the transcript record, ``{"error": ...}`` after a graceful
    fallback, ``None`` when disabled or never rendered). Never raises: a malformed id or a row
    outside this workspace answers ``found: False`` (a status probe fails closed, like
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
        "music": None,
        "subtitles": None,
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
    music_meta = render_meta.get("music")
    subtitles_meta = render_meta.get("subtitles")
    return {
        "content_version_id": content_id,
        "found": True,
        "title": row.get("title"),
        "status": str(row.get("status") or ""),
        "render": relative,
        "render_status": meta.get("render_status"),
        "render_error": meta.get("render_error"),
        "render_meta": render_meta,
        "music": dict(music_meta) if isinstance(music_meta, Mapping) else None,
        "subtitles": dict(subtitles_meta) if isinstance(subtitles_meta, Mapping) else None,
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
    "MUSIC_VOLUME",
    "MUSIC_DEFAULT_SECONDS",
    "MUSIC_MIN_SECONDS",
    "MUSIC_MAX_SECONDS",
    "SUBTITLES_DEFAULT",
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
