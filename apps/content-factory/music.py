"""ACE-Step music for CreatorOS Lite -- two backends, fail closed.

Backend selection is automatic and env-gated (names only, never values):

* ``MUSIC_URL`` set -> the original **REST lane**: ``POST ${MUSIC_URL}/generate`` with
  ``{"prompt", "duration"}`` answering either JSON ``{"url"}`` or raw audio bytes.
* else ``COMFY_URL`` set -> the **ComfyUI lane**: submit the committed ACE-Step v1 workflow
  (``compose/heavy/workflows/ace-step-music.json``, inlined here as :data:`COMFY_WORKFLOW`)
  to ``${COMFY_URL}/prompt`` and poll ``/history/<prompt_id>``.
* neither -> :class:`MusicUnavailable` (typed; no default service, no cloud fallback).

ComfyUI lane details (verified on this lab's GTX 1060, ``--lowvram``; see docs/APP-MUSIC.md):

* ``checkpoint`` loads the all-in-one ``ace_step_v1_3.5b.safetensors`` (MODEL+CLIP+VAE);
  ``text_encode.tags`` = the brief, ``lyrics`` = ``[inst]`` (instrumental), ``empty_latent.seconds``
  = duration, ``sampler.seed`` (42) and ``sampler.steps`` (30) - all overridable per call;
* ``POST /prompt`` ``{"prompt": <workflow>, "client_id": "factory"}`` then
  ``GET /history/<prompt_id>`` until the entry appears; the total wait is bounded by
  :data:`COMFY_POLL_DEADLINE` (600 s - a cold 10 s track took 106 s on this card, and the
  300 s image-path deadline was too tight);
* the output is ``outputs["save_audio"]["audio"][0]`` (key ``audio``, not ``images``) with
  ``{"filename", "subfolder": "music"}`` under the read-only ``/comfy-output`` mount; it is
  copied to ``MEDIA/music_<hash12>.flac``;
* one module-wide :data:`COMFY_LOCK` serialises submit+poll, so two music jobs cannot stack on
  the shared GPU (the ``--lowvram`` card also serves SDXL/Z-Image);
* the ComfyUI job is never blindly interrupted on timeout: ``POST /interrupt`` could kill a
  *different* queued job (e.g. an image render), so the adapter times out and leaves the
  output for a later manual reuse.

What every successful call records, in this order:

1. the audio is written to ``MEDIA/music_<hash>.<ext>`` via a ``.part`` sibling and
   ``os.replace`` (no partial file can be mistaken for a track);
2. **one transaction** inserts the ``asset`` row, its provenance (``licence='lab-owned'``,
   ``prompt_sha256`` of the brief, model ``ace-step`` for REST / ``ace-step-v1-3.5b`` for
   ComfyUI) and the ``usage_entry`` ledger line. ``usage_entry`` only allows
   ``llm/image/embedding/render/storage/other``, so a music generation is recorded as
   ``kind='other'`` with ``unit='second'``, ``quantity=<seconds>``, ``provider='local'``,
   ``model='ace-step'`` and 0 settled minor units;
3. nothing else: this adapter never mutates ``content_version``.

Idempotency: an identical request is a no-op when its file and asset row already exist (and
``force`` is false) - REST keys on ``sha256(brief|seconds)``, ComfyUI on the first 12 hex of
``sha256(tags+lyrics+seconds+steps+seed)`` so a retry cannot enqueue a duplicate generation.
``force=True`` generates again and adds a new asset row pointing at the same deterministic
file name.

Tenancy: ``asset`` is the legacy table created by ``main.py`` and has no ``workspace_id``
column (see ``provenance.py``), so its rows cannot be tenant-filtered; the ``usage_entry`` row
is written with ``workspace_id`` and every statement is parameterized. URLs, keys and the
brief are never logged: error text is scrubbed and URLs are reduced to
``scheme://host[:port]/path``.

Integration (``main.py`` -- no change needed once the module is imported)::

    import music as creator_music
    result = creator_music.generate("driving synthwave bed, 90 bpm", seconds=30)

Tests replace ``urllib.request.urlopen``, the clock/sleep hooks and the DB helpers; no network,
no ComfyUI, no Postgres.
"""
from __future__ import annotations

import copy
import hashlib
import http.client
import json
import logging
import os
import pathlib
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any, Callable

import provenance
from db import WS, query, tx

# --------------------------------------------------------------------------- constants
#: REST lane base URL (task-17 lane). Wins over COMFY_URL when both are set.
MUSIC_URL_ENV = "MUSIC_URL"
#: Optional bearer key for the REST lane.
MUSIC_API_KEY_ENV = "MUSIC_API_KEY"
#: ComfyUI base URL (the existing GPU lane; compose sets http://comfyui:18188).
COMFY_URL_ENV = "COMFY_URL"
#: Override for the ComfyUI output mount (tests/ops only; default /comfy-output).
COMFY_OUTPUT_DIR_ENV = "COMFY_OUTPUT_DIR"

GENERATE_PATH = "/generate"
PROMPT_PATH = "/prompt"

BACKEND_REST = "rest"
BACKEND_COMFYUI = "comfyui"

#: Provenance/licence for local generation.
MODEL = "ace-step"
COMFY_MODEL = "ace-step-v1-3.5b"
LICENCE = "lab-owned"

#: The all-in-one ACE-Step v1 checkpoint the workflow loads through CheckpointLoaderSimple.
COMFY_CHECKPOINT = "ace_step_v1_3.5b.safetensors"
#: ComfyUI's queue client id (same value /generate-image uses).
COMFY_CLIENT_ID = "factory"
#: Where ComfyUI's output dir is mounted read-only in this container.
DEFAULT_COMFY_OUTPUT_DIR = "/comfy-output"

#: ``usage_entry`` cannot say "music" (its CHECK allows llm/image/embedding/render/storage/
#: other), so the ledger line is honest about the unit instead: seconds of generated audio.
USAGE_KIND = "other"
USAGE_UNIT = "second"
USAGE_PROVIDER = "local"
USAGE_MODEL = "ace-step"

#: REST lane request timeout (one cold generation on a local service).
MUSIC_TIMEOUT = 300.0
#: ComfyUI individual HTTP requests (submit / one history poll): short, the loop owns the wait.
COMFY_REQUEST_TIMEOUT = 60.0
#: Total submit -> finished deadline for the ComfyUI lane. Cold 10 s = 106 s on this card.
COMFY_POLL_DEADLINE = 600.0
#: Poll interval while ComfyUI works (~1.5-2 min cold before the first step).
COMFY_POLL_INTERVAL = 3.0

#: Hard cap for one response/download/output file.
MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
#: Size of one ``read()`` while streaming.
READ_CHUNK = 64 * 1024
#: Metadata bodies are small; refuse anything absurd.
COMFY_BODY_LIMIT = 2 * 1024 * 1024
#: Brief/lyrics budgets.
MAX_BRIEF_CHARS = 2000
MAX_LYRICS_CHARS = 8000
#: Requested duration bounds.
MIN_SECONDS = 1
MAX_SECONDS = 300
DEFAULT_SECONDS = 30
#: ComfyUI lane generation knobs.
DEFAULT_SEED = 42
DEFAULT_STEPS = 30
MIN_STEPS = 1
MAX_STEPS = 150
MAX_SEED = 2**63 - 1
DEFAULT_LYRICS = "[inst]"

#: Status shown by :func:`describe` when no backend is configured.
NOTE = "ACE-Step not deployed yet; the adapter is ready"
REST_NOTE = "ACE-Step REST lane configured; the ComfyUI lane is used when MUSIC_URL is empty."
COMFY_NOTE = (
    f"ACE-Step v1 through ComfyUI ({COMFY_CHECKPOINT}); one job at a time on the shared GPU, "
    f"{int(COMFY_POLL_DEADLINE)} s poll deadline."
)

USER_AGENT = "creatoros-lite/1.0"

#: One ACE-Step job at a time: the 6 GB card is shared with SDXL/Z-Image (--lowvram).
#: A module-level Lock (not just a per-call flag) is what stops two music jobs stacking up.
COMFY_LOCK = threading.Lock()

#: Injectable clock/sleep so tests never wait on a real 3 s poll interval.
_clock = time.monotonic
_sleep = time.sleep

#: The committed workflow (compose/heavy/workflows/ace-step-music.json) inlined as a
#: deep-copied template: the image build context does not include the compose tree, so there
#: is deliberately no runtime file dependency. Node ids/values mirror the artifact exactly.
COMFY_WORKFLOW: dict[str, dict] = {
    "checkpoint": {
        "class_type": "CheckpointLoaderSimple",
        "inputs": {"ckpt_name": COMFY_CHECKPOINT},
    },
    "model_sampling": {
        "class_type": "ModelSamplingSD3",
        "inputs": {"model": ["checkpoint", 0], "shift": 5.0},
    },
    "tonemap": {
        "class_type": "LatentOperationTonemapReinhard",
        "inputs": {"multiplier": 1.0},
    },
    "latent_cfg": {
        "class_type": "LatentApplyOperationCFG",
        "inputs": {"model": ["model_sampling", 0], "operation": ["tonemap", 0]},
    },
    "text_encode": {
        "class_type": "TextEncodeAceStepAudio",
        "inputs": {
            "clip": ["checkpoint", 1],
            "tags": "epic cinematic hip hop, 90 bpm, deep 808 bass, warm grand piano, "
                    "vinyl crackle, thoughtful, instrumental",
            "lyrics": DEFAULT_LYRICS,
            "lyrics_strength": 0.99,
        },
    },
    "negative_zero_out": {
        "class_type": "ConditioningZeroOut",
        "inputs": {"conditioning": ["text_encode", 0]},
    },
    "empty_latent": {
        "class_type": "EmptyAceStepLatentAudio",
        "inputs": {"seconds": 10.0, "batch_size": 1},
    },
    "sampler": {
        "class_type": "KSampler",
        "inputs": {
            "model": ["latent_cfg", 0],
            "seed": DEFAULT_SEED,
            "steps": DEFAULT_STEPS,
            "cfg": 5.0,
            "sampler_name": "euler",
            "scheduler": "simple",
            "positive": ["text_encode", 0],
            "negative": ["negative_zero_out", 0],
            "latent_image": ["empty_latent", 0],
            "denoise": 1.0,
        },
    },
    "vae_decode": {
        "class_type": "VAEDecodeAudio",
        "inputs": {"samples": ["sampler", 0], "vae": ["checkpoint", 2]},
    },
    "save_audio": {
        "class_type": "SaveAudio",
        "inputs": {"audio": ["vae_decode", 0], "filename_prefix": "music/ace-step"},
    },
}

# Self-contained logger (uvicorn configures uvicorn.* only).
log = logging.getLogger("music")
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s music: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False


# --------------------------------------------------------------------------- errors
class MusicError(Exception):
    """Base class for every music-adapter failure (typed, safe to catch at a route)."""


class MusicUnavailable(MusicError):
    """No music backend is configured in this process.

    ``env_names`` holds the environment variable names that would enable a backend (never a
    value). It is empty for the "neither lane is set" case, and the message names both
    alternatives.
    """

    def __init__(self, env_names: list[str] | tuple[str, ...] = ()):
        self.env_names = (env_names,) if isinstance(env_names, str) else tuple(env_names)
        configured = ", ".join(self.env_names)
        names = configured or f"{MUSIC_URL_ENV} (REST lane) or {COMFY_URL_ENV} (ComfyUI lane)"
        super().__init__(f"music generation is not configured; set {names}")


class MusicRequestError(MusicError):
    """A generation/download failed (network, HTTP, shape, size, bad URL)."""


# --------------------------------------------------------------------------- SQL
# The legacy ``asset`` table has no workspace_id (it predates tenancy), so these statements
# are executed through db.tx(WS) (tenant pinned on the session) but cannot filter by tenant --
# exactly like provenance.py. Every value is bound.
SELECT_EXISTING_SQL = """
SELECT id, file
FROM asset
WHERE prompt_sha256 = %s AND model = %s
ORDER BY id DESC
LIMIT 1
"""

INSERT_ASSET_SQL = "INSERT INTO asset (prompt, file) VALUES (%s, %s) RETURNING id"

INSERT_USAGE_SQL = """
INSERT INTO usage_entry
    (workspace_id, kind, unit, quantity, reserved_minor, settled_minor, provider, model)
VALUES (%s::uuid, %s, %s, %s, 0, 0, %s, %s)
"""


# --------------------------------------------------------------------------- env / media
def media_dir() -> pathlib.Path:
    """MEDIA root: ``MEDIA_DIR`` (what main.py/compose set), then ``MEDIA``, then /media."""
    raw = os.environ.get("MEDIA_DIR") or os.environ.get("MEDIA") or "/media"
    return pathlib.Path(str(raw).strip() or "/media")


def comfy_output_dir() -> pathlib.Path:
    """ComfyUI's read-only output mount (``COMFY_OUTPUT_DIR`` override, default /comfy-output)."""
    raw = os.environ.get(COMFY_OUTPUT_DIR_ENV) or DEFAULT_COMFY_OUTPUT_DIR
    return pathlib.Path(str(raw).strip() or DEFAULT_COMFY_OUTPUT_DIR)


def _env(name: str) -> str:
    """Value of an env var, stripped; blank/missing is the empty string (never logged)."""
    return (os.environ.get(name) or "").strip()


def backend() -> str | None:
    """Which music lane this process can use: ``rest``, ``comfyui`` or ``None``."""
    if _env(MUSIC_URL_ENV):
        return BACKEND_REST
    if _env(COMFY_URL_ENV):
        return BACKEND_COMFYUI
    return None


def available() -> bool:
    """True when at least one music backend (REST or ComfyUI) is configured."""
    return backend() is not None


def music_url() -> str:
    """Base URL of the REST lane (no trailing slash); fails closed when MUSIC_URL is unset."""
    raw = _env(MUSIC_URL_ENV)
    if not raw:
        raise MusicUnavailable([MUSIC_URL_ENV])
    base = raw.rstrip("/")
    if not _is_http_url(base, allow_userinfo=True):
        raise MusicRequestError(f"{MUSIC_URL_ENV} must be an http(s) URL (value not shown)")
    return base


def comfy_url() -> str:
    """Base URL of the ComfyUI lane (no trailing slash); fails closed when unset."""
    raw = _env(COMFY_URL_ENV)
    if not raw:
        raise MusicUnavailable([])
    base = raw.rstrip("/")
    if not _is_http_url(base, allow_userinfo=True):
        raise MusicRequestError(f"{COMFY_URL_ENV} must be an http(s) URL (value not shown)")
    return base


def _api_key() -> str:
    """Optional REST bearer key; returned for the header only, never included in messages."""
    return _env(MUSIC_API_KEY_ENV)


# --------------------------------------------------------------------------- text safety
_URL_RE = re.compile(r"https?://[^\s'\"<>]+")


def _safe_url(url: str) -> str:
    """``scheme://host[:port]/path``: no userinfo, no query string, no fragment."""
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
    except ValueError:
        return "<invalid-url>"
    if not parts.scheme or not parts.hostname:
        return "<invalid-url>"
    try:
        port = parts.port
    except ValueError:
        port = None
    default = 443 if parts.scheme.lower() == "https" else 80
    netloc = f"{parts.hostname.lower()}:{port}" if port and port != default else parts.hostname.lower()
    path = parts.path or "/"
    return f"{parts.scheme.lower()}://{netloc}{path}"


def _scrub(text: str) -> str:
    """Collapse to one line and remove the configured API key and every URL query string."""
    scrubbed = _URL_RE.sub(lambda match: _safe_url(match.group(0)), str(text or ""))
    key = _api_key()
    if key:
        scrubbed = scrubbed.replace(key, "***")
    return " ".join(scrubbed.split())


def _failure_text(what: str, error: BaseException) -> str:
    """The only place a request failure becomes text (single line, token-safe)."""
    if isinstance(error, urllib.error.HTTPError):
        code = int(getattr(error, "code", 0) or 0)
        detail = _scrub(str(getattr(error, "reason", "") or ""))
        suffix = f" ({detail})" if detail else ""
        return f"ace-step {what} failed with HTTP {code}{suffix}"
    if isinstance(error, urllib.error.URLError):
        reason = getattr(error, "reason", None)
        kind = type(reason).__name__ if reason is not None else "URLError"
        detail = _scrub(str(reason or ""))[:160]
        suffix = f": {detail}" if detail else ""
        return f"ace-step {what} failed ({kind}){suffix}"
    detail = _scrub(str(error))[:160]
    suffix = f": {detail}" if detail else ""
    return f"ace-step {what} failed ({type(error).__name__}){suffix}"


# --------------------------------------------------------------------------- HTTP plumbing
def _urlopen(request: urllib.request.Request, *, timeout: float, what: str) -> Any:
    """One request; every transport failure becomes :class:`MusicRequestError`."""
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        raise MusicRequestError(_failure_text(what, error)) from None
    except urllib.error.URLError as error:
        raise MusicRequestError(_failure_text(what, error)) from None
    except TimeoutError:
        raise MusicRequestError(f"ace-step {what} timed out after {timeout:g}s") from None
    except (OSError, ValueError) as error:
        raise MusicRequestError(_failure_text(what, error)) from None


def _status(response: Any) -> int | None:
    value = getattr(response, "status", None)
    if value is None:
        getcode = getattr(response, "getcode", None)
        if callable(getcode):
            try:
                value = getcode()
            except Exception:  # noqa: BLE001 - an unreadable status is "unknown"
                value = None
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _header(response: Any, name: str) -> str | None:
    """Read one response header from the shapes ``urlopen`` and test doubles expose."""
    container = getattr(response, "headers", None)
    if container is not None:
        getter = getattr(container, "get", None)
        if callable(getter):
            try:
                value = getter(name)
            except Exception:  # noqa: BLE001 - a broken header object is "missing"
                value = None
            if value:
                return str(value)
    getter = getattr(response, "getheader", None)
    if callable(getter):
        try:
            value = getter(name)
        except Exception:  # noqa: BLE001
            value = None
        if value:
            return str(value)
    return None


def _content_type(response: Any) -> str:
    """Lower-case media type without parameters; empty string when absent."""
    raw = _header(response, "Content-Type") or ""
    return raw.split(";")[0].strip().lower()


def _check_declared_size(response: Any, what: str) -> None:
    declared = (_header(response, "Content-Length") or "").strip()
    if declared.isdigit() and int(declared) > MAX_DOWNLOAD_BYTES:
        raise MusicRequestError(
            f"ace-step {what} is {int(declared)} bytes; the cap is {MAX_DOWNLOAD_BYTES}"
        )


def _read_bounded(response: Any, limit: int, what: str) -> bytes:
    """Read a body, refusing anything over ``limit`` bytes (never trusts Content-Length)."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = response.read(READ_CHUNK)
        if not chunk:
            break
        if not isinstance(chunk, (bytes, bytearray)):
            raise MusicRequestError(f"ace-step {what} returned a non-binary body")
        total += len(chunk)
        if total > limit:
            raise MusicRequestError(f"ace-step {what} exceeds the {limit} byte cap")
        chunks.append(bytes(chunk))
    return b"".join(chunks)


def _json_body(raw: bytes, what: str) -> Any:
    """Decode a JSON response body or raise a typed error (never a bare JSON traceback)."""
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise MusicRequestError(f"ace-step {what} returned a non-JSON response") from None


def _unlink(path: pathlib.Path) -> None:
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def _write_atomic(destination: pathlib.Path, data: bytes) -> None:
    """Write ``data`` to ``<destination>.part`` then atomically replace the target."""
    temp = destination.with_name(destination.name + ".part")
    try:
        with open(temp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, destination)
    except BaseException:
        _unlink(temp)
        raise


def _copy_atomic(source: pathlib.Path, destination: pathlib.Path) -> int:
    """Copy one local file to ``<destination>.part`` then rename it; returns bytes copied."""
    temp = destination.with_name(destination.name + ".part")
    copied = 0
    try:
        try:
            size = source.stat().st_size
        except OSError as error:
            raise MusicRequestError(
                f"ace-step comfyui output cannot be read ({type(error).__name__})"
            ) from None
        if size <= 0:
            raise MusicRequestError("ace-step comfyui output is empty")
        if size > MAX_DOWNLOAD_BYTES:
            raise MusicRequestError(
                f"ace-step comfyui output is {size} bytes; the cap is {MAX_DOWNLOAD_BYTES}"
            )
        with open(source, "rb") as reader, open(temp, "wb") as writer:
            while True:
                chunk = reader.read(READ_CHUNK)
                if not chunk:
                    break
                copied += len(chunk)
                if copied > MAX_DOWNLOAD_BYTES:
                    raise MusicRequestError(
                        f"ace-step comfyui output exceeds the {MAX_DOWNLOAD_BYTES} byte cap"
                    )
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())
        if copied <= 0:
            raise MusicRequestError("ace-step comfyui output is empty")
        os.replace(temp, destination)
    except MusicRequestError:
        _unlink(temp)
        raise
    except OSError as error:
        _unlink(temp)
        raise MusicRequestError(
            f"ace-step comfyui output copy failed ({type(error).__name__})"
        ) from None
    return copied


def _resolve_media(name: str) -> pathlib.Path | None:
    """Resolve a flat MEDIA-relative file name, refusing traversal/absolute paths."""
    text = str(name or "").strip().replace("\\", "/")
    if not text:
        return None
    pure = pathlib.PurePosixPath(text)
    if pure.is_absolute() or len(pure.parts) != 1 or text in (".", ".."):
        return None
    root = media_dir().resolve()
    candidate = (root / text).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def _safe_relative_parts(value: str, what: str) -> list[str]:
    """Split an untrusted relative path into safe segments (no absolute/.. escaping)."""
    text = str(value or "").strip().replace("\\", "/")
    if not text:
        return []
    if text.startswith("/"):
        raise MusicRequestError(f"ace-step comfyui {what} is an absolute path")
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise MusicRequestError(f"ace-step comfyui {what} is not a safe relative path")
    return parts


# --------------------------------------------------------------------------- validation
def _brief_text(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("brief must be a string")
    text = " ".join(value.split())
    if not text:
        raise ValueError("brief must not be blank")
    if len(text) > MAX_BRIEF_CHARS:
        raise ValueError(f"brief is too long (max {MAX_BRIEF_CHARS} characters)")
    return text


def _seconds_value(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("seconds must be an integer")
    if isinstance(value, int):
        seconds = value
    elif isinstance(value, str) and value.strip().isdigit():
        seconds = int(value.strip())
    else:
        raise ValueError("seconds must be an integer")
    if not MIN_SECONDS <= seconds <= MAX_SECONDS:
        raise ValueError(f"seconds must be between {MIN_SECONDS} and {MAX_SECONDS}")
    return seconds


def _seed_value(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("seed must be an integer")
    if isinstance(value, int):
        seed = value
    elif isinstance(value, str) and value.strip().isdigit():
        seed = int(value.strip())
    else:
        raise ValueError("seed must be an integer")
    if not 0 <= seed <= MAX_SEED:
        raise ValueError(f"seed must be between 0 and {MAX_SEED}")
    return seed


def _steps_value(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("steps must be an integer")
    if isinstance(value, int):
        steps = value
    elif isinstance(value, str) and value.strip().isdigit():
        steps = int(value.strip())
    else:
        raise ValueError("steps must be an integer")
    if not MIN_STEPS <= steps <= MAX_STEPS:
        raise ValueError(f"steps must be between {MIN_STEPS} and {MAX_STEPS}")
    return steps


def _lyrics_value(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("lyrics must be a string")
    text = value.strip()
    if not text:
        raise ValueError("lyrics must not be blank (use '[inst]' for instrumental)")
    if len(text) > MAX_LYRICS_CHARS:
        raise ValueError(f"lyrics are too long (max {MAX_LYRICS_CHARS} characters)")
    return text


def _content_digest(brief: str, seconds: int) -> str:
    """REST file-name hash key: normalised brief + requested duration."""
    normalised = " ".join(brief.split())
    return hashlib.sha256(f"{normalised}|{seconds}".encode("utf-8")).hexdigest()


def _comfy_digest(brief: str, lyrics: str, seconds: int, steps: int, seed: int) -> str:
    """ComfyUI idempotency hash: sha256(tags + lyrics + seconds + steps + seed)."""
    material = "\x1f".join(
        [" ".join(brief.split()), lyrics, str(seconds), str(steps), str(seed)]
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _is_http_url(value: Any, *, allow_userinfo: bool = False) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parts = urllib.parse.urlsplit(value.strip())
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return False
    if not allow_userinfo and (parts.username or parts.password):
        return False
    return True


def _same_origin(first: str, second: str) -> bool:
    """True when both URLs share scheme/host/port (the only place the API key may travel)."""

    def origin(url: str) -> tuple[str, str, int] | None:
        try:
            parts = urllib.parse.urlsplit(url)
            port = parts.port
        except ValueError:
            return None
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower()
        if not scheme or not host:
            return None
        return (scheme, host, port or (443 if scheme == "https" else 80))

    return origin(first) == origin(second)


# --------------------------------------------------------------------------- response parsing
_EXTENSIONS: dict[str, str] = {
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/flac": ".flac",
    "audio/x-flac": ".flac",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/aac": ".aac",
}


def _extension(content_type: str, data: bytes) -> str:
    """File extension from the declared media type, else from the audio magic bytes."""
    declared = (content_type or "").split(";")[0].strip().lower()
    if declared in _EXTENSIONS:
        return _EXTENSIONS[declared]
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return ".wav"
    if data[:4] == b"OggS":
        return ".ogg"
    if data[:4] == b"fLaC":
        return ".flac"
    if len(data) >= 8 and data[4:8] == b"ftyp":
        return ".m4a"
    if data[:3] == b"ID3" or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return ".mp3"
    return ".bin"


def _looks_like_json(content_type: str, body: bytes) -> bool:
    """Decide whether the 200 body is the JSON ``{url}`` shape or the audio itself."""
    declared = (content_type or "").split(";")[0].strip().lower()
    if declared.endswith("+json") or declared in ("application/json", "text/json"):
        return True
    if declared.startswith("audio/") or declared == "application/octet-stream":
        return False
    return body.lstrip()[:1] == b"{"


def _json_audio_url(body: bytes, base: str) -> str:
    """Extract and validate the ``url`` from the REST JSON response shape."""
    decoded = _json_body(body, "generate")
    if not isinstance(decoded, Mapping):
        raise MusicRequestError("ace-step JSON response is not an object")
    raw = decoded.get("url")
    if not isinstance(raw, str) or not raw.strip():
        raise MusicRequestError("ace-step JSON response carried no 'url'")
    target = urllib.parse.urljoin(base.rstrip("/") + "/", raw.strip())
    if not _is_http_url(target):
        raise MusicRequestError("ace-step returned a URL that is not a plain http(s) URL")
    return target


# --------------------------------------------------------------------------- REST lane
def _post_generate(base: str, brief: str, seconds: int, key: str) -> Any:
    """POST the documented ``{prompt, duration}`` body; returns an open response."""
    body = json.dumps(
        {"prompt": brief, "duration": seconds}, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, audio/*",
        "User-Agent": USER_AGENT,
    }
    if key:
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(
        f"{base}{GENERATE_PATH}", data=body, headers=headers, method="POST"
    )
    return _urlopen(request, timeout=MUSIC_TIMEOUT, what="generate")


def _download_audio(url: str, base: str, key: str) -> tuple[bytes, str]:
    """GET one audio URL; the bearer key is only sent back to the configured origin."""
    headers = {"Accept": "audio/*, application/octet-stream", "User-Agent": USER_AGENT}
    if key and _same_origin(url, base):
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with _urlopen(request, timeout=MUSIC_TIMEOUT, what="download") as response:
            status = _status(response)
            if status is not None and not 200 <= status < 300:
                raise MusicRequestError(f"ace-step download failed with HTTP {status}")
            _check_declared_size(response, "download")
            data = _read_bounded(response, MAX_DOWNLOAD_BYTES, "download")
            content_type = _content_type(response)
    except MusicRequestError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise MusicRequestError(_failure_text("download", error)) from None
    if not data:
        raise MusicRequestError("ace-step download returned an empty body")
    return data, _extension(content_type, data)


# --------------------------------------------------------------------------- ComfyUI lane
def build_comfy_workflow(brief: str, lyrics: str, seconds: int, seed: int, steps: int) -> dict:
    """Deep-copy the committed workflow and apply the per-request overrides.

    Pure function (no network, no files): the template is never mutated, so concurrent calls
    cannot leak one job's tags into another.
    """
    workflow = copy.deepcopy(COMFY_WORKFLOW)
    workflow["text_encode"]["inputs"]["tags"] = brief
    workflow["text_encode"]["inputs"]["lyrics"] = lyrics
    workflow["empty_latent"]["inputs"]["seconds"] = float(seconds)
    workflow["sampler"]["inputs"]["seed"] = int(seed)
    workflow["sampler"]["inputs"]["steps"] = int(steps)
    return workflow


def _comfy_request(url: str, *, data: bytes | None, what: str, method: str) -> Any:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    return _urlopen(request, timeout=COMFY_REQUEST_TIMEOUT, what=what)


def _comfy_submit(base: str, workflow: dict) -> str:
    """POST the workflow to /prompt; return the prompt id or raise a typed error."""
    body = json.dumps(
        {"prompt": workflow, "client_id": COMFY_CLIENT_ID},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    try:
        with _comfy_request(
            f"{base}{PROMPT_PATH}", data=body, what="prompt", method="POST"
        ) as response:
            status = _status(response)
            if status is not None and not 200 <= status < 300:
                raise MusicRequestError(f"ace-step comfyui prompt failed with HTTP {status}")
            payload = _json_body(
                _read_bounded(response, COMFY_BODY_LIMIT, "prompt"), "prompt"
            )
    except MusicRequestError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise MusicRequestError(_failure_text("prompt", error)) from None
    if not isinstance(payload, Mapping):
        raise MusicRequestError("ace-step comfyui prompt returned an unexpected response")
    node_errors = payload.get("node_errors")
    if node_errors:
        detail = _scrub(json.dumps(node_errors, ensure_ascii=False))[:300]
        raise MusicRequestError(f"ace-step comfyui rejected the workflow: {detail}")
    prompt_id = payload.get("prompt_id")
    if not isinstance(prompt_id, str) or not prompt_id.strip():
        raise MusicRequestError("ace-step comfyui prompt returned no prompt_id")
    prompt_id = prompt_id.strip()
    if len(prompt_id) > 100 or not re.fullmatch(r"[A-Za-z0-9_-]+", prompt_id):
        raise MusicRequestError("ace-step comfyui prompt returned an unusable prompt_id")
    return prompt_id


def _comfy_history(base: str, prompt_id: str) -> dict | None:
    """One history poll: the finished entry, None while still running, typed error on failure."""
    url = f"{base}/history/{urllib.parse.quote(prompt_id, safe='')}"
    try:
        with _comfy_request(url, data=None, what="history", method="GET") as response:
            status = _status(response)
            if status is not None and not 200 <= status < 300:
                raise MusicRequestError(f"ace-step comfyui history failed with HTTP {status}")
            payload = _json_body(
                _read_bounded(response, COMFY_BODY_LIMIT, "history"), "history"
            )
    except MusicRequestError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise MusicRequestError(_failure_text("history", error)) from None
    if not isinstance(payload, Mapping):
        raise MusicRequestError("ace-step comfyui history returned an unexpected response")
    entry = payload.get(prompt_id)
    if entry is None:
        entry = payload.get(str(prompt_id))
    if entry is None:
        return None
    if not isinstance(entry, Mapping):
        raise MusicRequestError("ace-step comfyui history returned an unexpected entry")
    status = entry.get("status")
    status_str = ""
    completed = None
    if isinstance(status, Mapping):
        status_str = str(status.get("status_str") or "").strip().lower()
        completed = status.get("completed")
    if status_str == "error":
        raise MusicRequestError("ace-step comfyui job failed (status error); see the comfyui logs")
    if completed is False and status_str != "success":
        return None
    return dict(entry)


def _comfy_wait(base: str, prompt_id: str, deadline: float | None = None) -> dict:
    """Poll history until the job finishes or the total deadline passes."""
    limit = COMFY_POLL_DEADLINE if deadline is None else float(deadline)
    started = _clock()
    while True:
        if _clock() - started > limit:
            raise MusicRequestError(
                f"ace-step comfyui job did not finish within {int(limit)} s; the GPU job may "
                "still be running (its output is left under the comfyui output mount)"
            )
        entry = _comfy_history(base, prompt_id)
        if entry is not None:
            return entry
        _sleep(COMFY_POLL_INTERVAL)


def _comfy_audio_output(entry: Mapping[str, Any]) -> tuple[str, str]:
    """Extract ``(filename, subfolder)`` from ``outputs['save_audio']['audio'][0]``."""
    outputs = entry.get("outputs")
    if not isinstance(outputs, Mapping):
        raise MusicRequestError("ace-step comfyui history carried no outputs")
    node = outputs.get("save_audio")
    if not isinstance(node, Mapping):
        raise MusicRequestError("ace-step comfyui history carried no save_audio output")
    items = node.get("audio")
    if not isinstance(items, list) or not items:
        raise MusicRequestError(
            "ace-step comfyui save_audio returned no audio "
            "(expected outputs['save_audio']['audio'][0])"
        )
    first = items[0]
    if not isinstance(first, Mapping):
        raise MusicRequestError("ace-step comfyui audio output is not an object")
    filename = first.get("filename")
    if not isinstance(filename, str) or not filename.strip():
        raise MusicRequestError("ace-step comfyui audio output carried no filename")
    name_parts = _safe_relative_parts(filename, "audio filename")
    if len(name_parts) != 1:
        raise MusicRequestError("ace-step comfyui audio filename must be a single file name")
    subfolder = first.get("subfolder")
    sub_parts = _safe_relative_parts(subfolder if isinstance(subfolder, str) else "", "audio subfolder")
    return name_parts[0], "/".join(sub_parts)


def _comfy_source_path(filename: str, subfolder: str) -> pathlib.Path:
    """Resolve the read-only mount path for one output; reject escapes and missing files."""
    root = comfy_output_dir()
    parts = [part for part in subfolder.split("/") if part] + [filename]
    candidate = root.joinpath(*parts).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        raise MusicRequestError(
            "ace-step comfyui output path escapes the /comfy-output mount"
        ) from None
    if not candidate.is_file():
        raise MusicRequestError(
            "ace-step comfyui output file is not present under the /comfy-output mount "
            "(is the read-only mount up?)"
        )
    return candidate


# --------------------------------------------------------------------------- persistence
def _row_value(row: Any, key: str, default: Any = None) -> Any:
    """Read a column from the dict rows db.query returns (tolerating tuple rows)."""
    if isinstance(row, Mapping):
        value = row.get(key)
    else:
        try:
            value = row[0]
        except (TypeError, IndexError):
            value = default
    return default if value is None else value


def _row_id(row: Any) -> int:
    """The id from an ``INSERT ... RETURNING id`` row (dict or tuple cursor)."""
    if row is None:
        raise MusicRequestError("ace-step asset insert returned no id")
    value = row.get("id") if isinstance(row, Mapping) else row[0]
    try:
        asset_id = int(value)
    except (TypeError, ValueError):
        raise MusicRequestError("ace-step asset insert returned no usable id") from None
    if asset_id <= 0:
        raise MusicRequestError("ace-step asset insert returned no usable id")
    return asset_id


def _reused_asset(
    prompt_sha256: str, model: str, matches: Callable[[str], bool], seconds: int
) -> dict | None:
    """An existing (file, asset row) pair for this request, or None (no network)."""
    rows = query(WS, SELECT_EXISTING_SQL, (prompt_sha256, model))
    for row in rows:
        name = _row_value(row, "file")
        if not isinstance(name, str) or not matches(name):
            continue
        path = _resolve_media(name)
        if path is None or not path.is_file():
            continue
        try:
            asset_id = int(_row_value(row, "id", 0))
        except (TypeError, ValueError):
            continue
        if asset_id <= 0:
            continue
        return {
            "asset_id": asset_id,
            "file": name,
            "licence": LICENCE,
            "model": model,
            "seconds": seconds,
            "reused": True,
            "url": f"/media/{name}",
        }
    return None


def _record_asset_row(filename: str, prompt: str, seconds: int, model: str) -> int:
    """Insert asset + provenance + usage_entry in one transaction; return the asset id."""
    with tx(WS) as cur:
        cur.execute(INSERT_ASSET_SQL, (prompt, filename))
        asset_id = _row_id(cur.fetchone())
        provenance.record_asset(
            cur,
            asset_id,
            model=model,
            licence=LICENCE,
            source_url=None,
            prompt=prompt,
        )
        cur.execute(
            INSERT_USAGE_SQL,
            (WS, USAGE_KIND, USAGE_UNIT, seconds, USAGE_PROVIDER, USAGE_MODEL),
        )
    return asset_id


# --------------------------------------------------------------------------- backends
def _generate_rest(brief: str, seconds: int, force: bool) -> dict:
    """The original task-17 REST lane (unchanged behaviour)."""
    base = music_url()
    digest = _content_digest(brief, seconds)
    prompt_sha256 = provenance.prompt_sha256(brief)

    if not force:
        reused = _reused_asset(
            prompt_sha256, MODEL, lambda name: name.startswith(f"music_{digest}."), seconds
        )
        if reused is not None:
            log.info("music: reused %s for %ss", reused["file"], seconds)
            return reused

    key = _api_key()
    try:
        with _post_generate(base, brief, seconds, key) as response:
            status = _status(response)
            if status is not None and not 200 <= status < 300:
                raise MusicRequestError(f"ace-step generate failed with HTTP {status}")
            _check_declared_size(response, "generate")
            content_type = _content_type(response)
            body = _read_bounded(response, MAX_DOWNLOAD_BYTES, "generate")
    except MusicRequestError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise MusicRequestError(_failure_text("generate", error)) from None
    if not body:
        raise MusicRequestError("ace-step generate returned an empty body")

    if _looks_like_json(content_type, body):
        audio, extension = _download_audio(_json_audio_url(body, base), base, key)
    else:
        audio, extension = body, _extension(content_type, body)

    media = media_dir()
    try:
        media.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise MusicRequestError(
            f"music: cannot create the media directory ({type(error).__name__})"
        ) from None

    filename = f"music_{digest}{extension}"
    destination = media / filename
    # A pre-existing file is kept on failure: it may be a previous good track this call
    # replaced with force=True, and its asset row still points at it.
    existed = destination.exists()
    asset_id = 0
    try:
        try:
            _write_atomic(destination, audio)
        except OSError as error:
            raise MusicRequestError(
                f"music: cannot write the audio file ({type(error).__name__})"
            ) from None
        asset_id = _record_asset_row(filename, brief, seconds, MODEL)
    except BaseException:
        if not existed:
            _unlink(destination)
        raise

    log.info("music: generated %s (%s, %ss, asset row %s)", filename, extension, seconds, asset_id)
    return {
        "asset_id": asset_id,
        "file": filename,
        "licence": LICENCE,
        "model": MODEL,
        "seconds": seconds,
        "reused": False,
        "url": f"/media/{filename}",
    }


def _generate_comfy(
    brief: str, seconds: int, force: bool, seed: int, steps: int, lyrics: str
) -> dict:
    """ACE-Step v1 through the existing ComfyUI lane (submit + poll + copy)."""
    base = comfy_url()
    digest = _comfy_digest(brief, lyrics, seconds, steps, seed)
    filename = f"music_{digest[:12]}.flac"
    prompt_sha256 = provenance.prompt_sha256(brief)

    if not force:
        reused = _reused_asset(
            prompt_sha256, COMFY_MODEL, lambda name: name == filename, seconds
        )
        if reused is not None:
            log.info("music: reused %s for %ss", reused["file"], seconds)
            return reused

    workflow = build_comfy_workflow(brief, lyrics, seconds, seed, steps)
    with COMFY_LOCK:
        prompt_id = _comfy_submit(base, workflow)
        entry = _comfy_wait(base, prompt_id)
    output_name, output_subfolder = _comfy_audio_output(entry)
    source = _comfy_source_path(output_name, output_subfolder)

    media = media_dir()
    try:
        media.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise MusicRequestError(
            f"music: cannot create the media directory ({type(error).__name__})"
        ) from None

    destination = media / filename
    existed = destination.exists()
    asset_id = 0
    try:
        _copy_atomic(source, destination)
        asset_id = _record_asset_row(filename, brief, seconds, COMFY_MODEL)
    except BaseException:
        if not existed:
            _unlink(destination)
        raise

    log.info(
        "music: generated %s via comfyui (flac, %ss, %s steps, seed %s, asset row %s)",
        filename, seconds, steps, seed, asset_id,
    )
    return {
        "asset_id": asset_id,
        "file": filename,
        "licence": LICENCE,
        "model": COMFY_MODEL,
        "seconds": seconds,
        "reused": False,
        "url": f"/media/{filename}",
    }


# --------------------------------------------------------------------------- public API
def generate(
    brief: str,
    seconds: int = DEFAULT_SECONDS,
    force: bool = False,
    seed: int = DEFAULT_SEED,
    steps: int = DEFAULT_STEPS,
    lyrics: str = DEFAULT_LYRICS,
) -> dict:
    """Generate one track with the configured backend; return the recorded asset.

    ``MUSIC_URL`` selects the REST lane, else ``COMFY_URL`` selects the ComfyUI lane; neither
    raises :class:`MusicUnavailable`. ``seed``/``steps``/``lyrics`` only affect the ComfyUI
    lane (the REST lane has no equivalent and keeps its brief+seconds idempotency). Fails with
    ``ValueError`` for invalid input and :class:`MusicRequestError` when a backend fails.

    Returned keys are stable for both lanes: ``{asset_id, file, licence, model, seconds,
    reused, url}``; ``model`` is the provenance model (``ace-step`` for REST,
    ``ace-step-v1-3.5b`` for ComfyUI).
    """
    text = _brief_text(brief)
    duration = _seconds_value(seconds)
    seed_value = _seed_value(seed)
    steps_value = _steps_value(steps)
    lyrics_value = _lyrics_value(lyrics)

    kind = backend()
    if kind == BACKEND_REST:
        return _generate_rest(text, duration, force)
    if kind == BACKEND_COMFYUI:
        return _generate_comfy(text, duration, force, seed_value, steps_value, lyrics_value)
    raise MusicUnavailable([])


def describe() -> dict[str, Any]:
    """Configuration snapshot: a boolean, the selected backend, env *names* (never values)."""
    kind = backend()
    endpoint = None
    notes = NOTE
    if kind == BACKEND_REST:
        raw = _env(MUSIC_URL_ENV).rstrip("/")
        if _is_http_url(raw, allow_userinfo=True):
            endpoint = f"{_safe_url(raw).rstrip('/')}{GENERATE_PATH}"
        notes = REST_NOTE
    elif kind == BACKEND_COMFYUI:
        raw = _env(COMFY_URL_ENV).rstrip("/")
        if _is_http_url(raw, allow_userinfo=True):
            endpoint = f"{_safe_url(raw).rstrip('/')}{PROMPT_PATH}"
        notes = COMFY_NOTE
    return {
        "provider": "ace_step",
        "job": "music",
        "configured": kind is not None,
        "backend": kind,
        "env_required": [MUSIC_URL_ENV, COMFY_URL_ENV],
        "optional_env": [MUSIC_API_KEY_ENV],
        "licence": LICENCE,
        "model": MODEL,
        "timeout": MUSIC_TIMEOUT,
        "poll_deadline": COMFY_POLL_DEADLINE,
        "max_download_bytes": MAX_DOWNLOAD_BYTES,
        "endpoint": endpoint,
        "checkpoint": COMFY_CHECKPOINT if kind == BACKEND_COMFYUI else None,
        "output_dir": str(comfy_output_dir()) if kind == BACKEND_COMFYUI else None,
        "notes": notes,
    }


__all__ = [
    "MUSIC_URL_ENV",
    "MUSIC_API_KEY_ENV",
    "COMFY_URL_ENV",
    "COMFY_OUTPUT_DIR_ENV",
    "GENERATE_PATH",
    "PROMPT_PATH",
    "BACKEND_REST",
    "BACKEND_COMFYUI",
    "MODEL",
    "COMFY_MODEL",
    "LICENCE",
    "COMFY_CHECKPOINT",
    "COMFY_CLIENT_ID",
    "NOTE",
    "REST_NOTE",
    "COMFY_NOTE",
    "MUSIC_TIMEOUT",
    "COMFY_REQUEST_TIMEOUT",
    "COMFY_POLL_DEADLINE",
    "COMFY_POLL_INTERVAL",
    "COMFY_BODY_LIMIT",
    "MAX_DOWNLOAD_BYTES",
    "MAX_BRIEF_CHARS",
    "MAX_LYRICS_CHARS",
    "MIN_SECONDS",
    "MAX_SECONDS",
    "DEFAULT_SECONDS",
    "DEFAULT_SEED",
    "DEFAULT_STEPS",
    "MIN_STEPS",
    "MAX_STEPS",
    "DEFAULT_LYRICS",
    "USAGE_KIND",
    "USAGE_UNIT",
    "USAGE_PROVIDER",
    "USAGE_MODEL",
    "COMFY_LOCK",
    "COMFY_WORKFLOW",
    "MusicError",
    "MusicUnavailable",
    "MusicRequestError",
    "available",
    "backend",
    "music_url",
    "comfy_url",
    "comfy_output_dir",
    "build_comfy_workflow",
    "generate",
    "describe",
    "media_dir",
]
