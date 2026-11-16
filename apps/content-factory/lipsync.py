"""Lipsync / talking-head adapter for CreatorOS Lite -- Hedra-class API, PROVISIONAL.

One image asset plus one audio asset become one MP4 talking-head video. Unlike every
other lane in this app, this one has **never made a live call on this host**: there is
no ``HEDRA_API_KEY`` in the lab, so the HTTP shape below is transcribed from Hedra's
public documentation and exercised only against faked responses. Treat it as wiring
plus an honest label, not a verified integration -- the first real call must be checked
before any output is trusted (see ``docs/APP-LIPSYNC.md``).

Flow of :func:`generate`::

    image asset --(legacy table, id)--> MEDIA/<safe relative path> --sniff PNG/JPEG/WebP
    audio asset ----------------------> MEDIA/<safe relative path> --sniff WAV/MP3/FLAC
        --POST {HEDRA_API_URL}/assets (multipart "file") x2--> image asset id, audio asset id
        --POST {HEDRA_API_URL}/generations
               {type:"video", ai_model, start_keyframe_id, audio_id}--> generation id
        --GET  {HEDRA_API_URL}/generations/<id> every 5 s until status complete|error
               (900 s deadline; no blind retry, the job is not resubmitted)
        --GET  the completed generation's video URL--> MEDIA/lipsync_<image>_<audio>.<ext>
        --one transaction--> asset row + provenance (model, licence=lab-owned, prompt)
               + usage_entry (kind=other, unit=second, quantity=audio seconds, provider=hedra)

Rules kept on purpose:

* fail closed: no ``HEDRA_API_KEY`` means :class:`LipsyncUnavailable` before any DB or
  network call. The key only ever travels in the ``x-api-key`` header to the configured
  API host -- never to the download URL's host, never in a message or a log line;
* no import-time work: nothing here connects, resolves or reads a file until ``generate``;
* bounded timeouts and no blind retry: one upload per asset, one create, one download per
  call; the poll loop is bounded by :data:`POLL_DEADLINE` and sleeps :data:`POLL_INTERVAL`
  between reads;
* no redirect may leave the host a request was sent to: a foreign redirect is refused
  before the body is read, both on the API requests and on the download;
* idempotent on the deterministic provenance prompt + model. The destination name
  ``lipsync_<image>_<audio>.<ext>`` is deterministic too, so an existing row + file is
  returned without touching the network unless ``force=True``;
* every URL must be http(s), every SQL statement is parameterized, there is no DDL, and
  no secret is ever printed; the type of both source files is decided by their magic
  bytes, never by the file name stored on the row.

Tenancy: the legacy ``asset`` table has no ``workspace_id`` column (see ``provenance.py``),
so assets cannot be tenant-filtered; the ``usage_entry`` write and every ``query``/``tx``
call still pass the single workspace id because ``db.py`` pins the session with it.

Not a job handler: one call may legitimately poll for up to 900 s, which is longer than
``jobs.py``'s 300 s watchdog, so this lane is meant to be called from a route (or a chat
job with its own budget), not registered as a ``jobs`` kind.

Integration (``main.py`` -- route only, no change needed inside this module)::

    import lipsync as creator_lipsync


    @app.post("/creator/lipsync/{asset_id}")
    async def creator_lipsync_generate(asset_id: int, request: Request):
        \"\"\"Talking-head video from one image asset + one audio asset (Hedra, provisional).\"\"\"
        is_json = "application/json" in request.headers.get("content-type", "")
        raw = await request.json() if is_json else dict(await request.form())
        payload = raw if isinstance(raw, dict) else {}
        try:
            audio_asset_id = int(str(payload.get("audio_asset_id") or "").strip())
        except (TypeError, ValueError):
            raise HTTPException(400, "audio_asset_id is required (an integer asset id)")
        force = str(payload.get("force") or "").lower() in ("1", "true", "yes", "on")
        try:
            return creator_lipsync.generate(asset_id, audio_asset_id, force=force)
        except creator_lipsync.LipsyncUnavailable as exc:
            raise HTTPException(
                503, f"lipsync lane not configured: "
                     f"{', '.join(exc.env_names) or 'HEDRA_API_KEY'}"
            )
        except creator_lipsync.LipsyncAssetError as exc:
            raise HTTPException(400, str(exc))
        except creator_lipsync.LipsyncRequestError as exc:
            raise HTTPException(502, str(exc))

``/creator/providers`` gains ``"lipsync": creator_lipsync.describe()`` and the image build
needs this file in its ``COPY`` list (``COPY ... lipsync.py ./``).

Tests replace ``urllib.request.urlopen``, the clock/sleep hooks and the DB helpers; no
network, no Hedra account, no Postgres.
"""
from __future__ import annotations

import http.client
import json
import logging
import os
import pathlib
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Mapping
from typing import Any

import provenance
from db import WS, query, tx

# --------------------------------------------------------------------------- constants
#: API key env var. The only required setting; missing means the lane is unavailable.
API_KEY_ENV = "HEDRA_API_KEY"
#: Base URL env var. Unset/blank uses :data:`DEFAULT_API_URL`; a non-http(s) value is refused.
API_URL_ENV = "HEDRA_API_URL"
#: Hedra's documented public API root (the docs' ``$HEDRA_API_URL`` example value).
DEFAULT_API_URL = "https://api.hedra.com/web-app/public"

#: Documented API paths, appended to the base URL.
ASSETS_PATH = "/assets"
GENERATIONS_PATH = "/generations"

#: The documented Character-3 talking-head model id.
DEFAULT_MODEL = "character-3"
#: Every lipsync output is lab-owned (the provider's terms govern commercial use).
LICENCE = "lab-owned"
#: Deterministic provenance prompt for the generated asset; also part of the idempotency key.
PROMPT_TEMPLATE = "lipsync of asset {image} with audio {audio}"
#: Destination file prefix (``lipsync_<image>_<audio>.<ext>``) in MEDIA.
OUTPUT_PREFIX = "lipsync"

#: HTTP timeouts: short metadata calls, a large-download budget, and the poll deadline.
REQUEST_TIMEOUT = 120.0
DOWNLOAD_TIMEOUT = 300.0
POLL_DEADLINE = 900.0
POLL_INTERVAL = 5.0
#: Metadata bodies are small; refuse anything absurd (never trusts Content-Length).
BODY_LIMIT = 2 * 1024 * 1024
#: Source caps: a 25 MiB still and a 100 MiB audio track are already generous.
MAX_IMAGE_BYTES = 25 * 1024 * 1024
MAX_AUDIO_BYTES = 100 * 1024 * 1024
#: Output cap for the downloaded video (a 1080p short is far below this).
MAX_OUTPUT_BYTES = 256 * 1024 * 1024
#: Size of one read/copy chunk.
READ_CHUNK = 64 * 1024

#: Sniffed source types. The row's file name is not trusted; the magic bytes decide.
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
AUDIO_EXTENSIONS = (".wav", ".mp3", ".flac")
#: Video extensions accepted for the downloaded result (content type first, URL suffix second).
VIDEO_EXTENSIONS = (".mp4", ".webm", ".mov", ".mkv")

USER_AGENT = "creatoros-lite/1.0"

#: Generation states. Hedra documents ``queued → processing → complete`` and ``error``.
_COMPLETE_STATUSES = frozenset({"complete", "completed", "success", "succeeded", "ready"})
_ERROR_STATUSES = frozenset({"error", "failed", "failure", "cancelled", "canceled"})
_PENDING_STATUSES = frozenset(
    {"queued", "pending", "processing", "running", "created", "submitted", "in_progress"}
)

#: ``usage_entry`` vocabulary (see ``creator_schema.py``): a video second is ``second``.
USAGE_KIND = "other"
USAGE_UNIT = "second"
USAGE_PROVIDER = "hedra"

#: The honest label every surface repeats: this integration is not verified.
PROVISIONAL = True
NOTE = "Hedra API shape documented from public docs; first live call must be verified before trusting"

# Self-contained logger (uvicorn configures uvicorn.* only), same as upscale/music.
log = logging.getLogger("lipsync")
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s lipsync: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False

#: Injectable clock/sleep so tests never wait on a real poll interval.
_clock = time.monotonic
_sleep = time.sleep


# --------------------------------------------------------------------------- errors
class LipsyncError(Exception):
    """Base class for every lipsync-lane failure (typed, safe to catch at a route)."""


class LipsyncUnavailable(LipsyncError):
    """The Hedra lane is not configured in this process.

    ``env_names`` holds the environment variable names that would enable the lane (never a
    value).
    """

    def __init__(self, env_names: list[str] | tuple[str, ...] = ()):
        self.env_names = (env_names,) if isinstance(env_names, str) else tuple(env_names)
        names = ", ".join(self.env_names) or API_KEY_ENV
        super().__init__(f"lipsync generation is not configured; set {names}")


class LipsyncRequestError(LipsyncError):
    """The provider request failed (network, HTTP, shape, redirect, size, bad URL)."""


class LipsyncAssetError(LipsyncError, ValueError):
    """A requested source asset cannot be used (a caller/state problem).

    Also a ``ValueError`` so a route can map it to 400 without a special case, while a typed
    catch (``except LipsyncAssetError``) stays available for callers that want the reason.
    """


# --------------------------------------------------------------------------- env / media
def _env(name: str) -> str:
    """Value of an env var, stripped; blank/missing is the empty string (never logged)."""
    return (os.environ.get(name) or "").strip()


def media_dir() -> pathlib.Path:
    """MEDIA root: ``MEDIA_DIR`` (what main.py/compose set), then ``MEDIA``, then /media."""
    raw = os.environ.get("MEDIA_DIR") or os.environ.get("MEDIA") or "/media"
    return pathlib.Path(str(raw).strip() or "/media")


def api_key() -> str:
    """The Hedra API key (for the ``x-api-key`` header only); fails closed when unset."""
    key = _env(API_KEY_ENV)
    if not key:
        raise LipsyncUnavailable([API_KEY_ENV])
    return key


def available() -> bool:
    """True when the lane is configured in this process (``HEDRA_API_KEY`` non-blank)."""
    return bool(_env(API_KEY_ENV))


def api_url() -> str:
    """Base URL of the Hedra API (no trailing slash).

    ``HEDRA_API_URL`` unset/blank falls back to :data:`DEFAULT_API_URL`; a value that is not
    an http(s) URL without embedded credentials is refused (the value itself is not shown).
    """
    raw = _env(API_URL_ENV) or DEFAULT_API_URL
    base = raw.rstrip("/")
    if not _is_http_url(base):
        raise LipsyncRequestError(f"{API_URL_ENV} must be an http(s) URL (value not shown)")
    return base


# --------------------------------------------------------------------------- text safety
_URL_RE = re.compile(r"https?://[^\s'\"<>]+")


def _is_http_url(value: Any) -> bool:
    """True for a plain http(s) URL (no userinfo, no scheme smuggling)."""
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parts = urllib.parse.urlsplit(value.strip())
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return False
    if parts.username or parts.password:
        return False
    return True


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
    return f"{parts.scheme.lower()}://{netloc}{parts.path or '/'}"


def _host_url(base: str) -> str:
    """``scheme://host[:port]`` only -- what ``describe()`` may report (no path, no query)."""
    parts = urllib.parse.urlsplit(str(base or ""))
    try:
        port = parts.port
    except ValueError:
        port = None
    default = 443 if parts.scheme.lower() == "https" else 80
    netloc = f"{parts.hostname.lower()}:{port}" if port and port != default else parts.hostname.lower()
    return f"{parts.scheme.lower()}://{netloc}"


def _scrub(text: str) -> str:
    """Collapse to one line, strip the key if echoed, and remove every URL query string."""
    value = str(text or "")
    key = _env(API_KEY_ENV)
    if key:
        value = value.replace(key, "***")
    scrubbed = _URL_RE.sub(lambda match: _safe_url(match.group(0)), value)
    return " ".join(scrubbed.split())


def _failure_text(what: str, error: BaseException) -> str:
    """The only place a transport failure becomes text (single line, URL- and key-safe)."""
    if isinstance(error, urllib.error.HTTPError):
        code = int(getattr(error, "code", 0) or 0)
        detail = _scrub(str(getattr(error, "reason", "") or ""))
        suffix = f" ({detail})" if detail else ""
        return f"lipsync hedra {what} failed with HTTP {code}{suffix}"
    if isinstance(error, urllib.error.URLError):
        reason = getattr(error, "reason", None)
        kind = type(reason).__name__ if reason is not None else "URLError"
        detail = _scrub(str(reason or ""))[:160]
        suffix = f": {detail}" if detail else ""
        return f"lipsync hedra {what} failed ({kind}){suffix}"
    detail = _scrub(str(error))[:160]
    suffix = f": {detail}" if detail else ""
    return f"lipsync hedra {what} failed ({type(error).__name__}){suffix}"


# --------------------------------------------------------------------------- validation
def _asset_id_value(asset_id: Any) -> int:
    """Accept a real int (not bool) or a digits-only string; refuse the rest."""
    if isinstance(asset_id, bool):
        raise ValueError("asset_id must be a positive integer")
    if isinstance(asset_id, int):
        value = asset_id
    elif isinstance(asset_id, str) and asset_id.strip().isdigit():
        value = int(asset_id.strip())
    else:
        raise ValueError("asset_id must be a positive integer")
    if value <= 0:
        raise ValueError("asset_id must be a positive integer")
    return value


_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")


def _model_value(model: Any) -> str:
    """Validate a Hedra model id (a plain slug such as ``character-3``)."""
    if not isinstance(model, str) or not model.strip():
        raise ValueError("model must be a non-empty model id")
    value = model.strip()
    if not _MODEL_RE.fullmatch(value) or ".." in value:
        raise ValueError("model must be one plain model id (letters, digits, . _ -)")
    return value


def _provider_id_value(value: Any) -> bool:
    """True when ``value`` is a usable provider id string (bounded, no separators)."""
    return (
        isinstance(value, str)
        and 0 < len(value.strip()) <= 200
        and re.fullmatch(r"[A-Za-z0-9._:-]+", value.strip()) is not None
    )


# --------------------------------------------------------------------------- media paths
def _resolve_media(name: str) -> pathlib.Path | None:
    """Resolve a safe MEDIA-relative path; None when it is unsafe or missing."""
    text = str(name or "").strip().replace("\\", "/")
    if not text:
        return None
    pure = pathlib.PurePosixPath(text)
    if pure.is_absolute() or any(part == ".." for part in pure.parts):
        return None
    root = media_dir().resolve()
    candidate = root.joinpath(*pure.parts).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    return candidate


def _unlink(path: pathlib.Path) -> None:
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


# --------------------------------------------------------------------------- source sniffing
def _image_type(head: bytes) -> tuple[str, str] | None:
    """``(extension, mime)`` for PNG/JPEG/WebP magic bytes, else None."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png", "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg", "image/jpeg"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp", "image/webp"
    return None


def _looks_like_mp3(head: bytes) -> bool:
    """An ID3 tag or a plausible MPEG audio frame header (version/layer bits checked)."""
    if head[:3] == b"ID3":
        return True
    if len(head) < 3 or head[0] != 0xFF:
        return False
    if (head[1] & 0xE0) != 0xE0:  # 11-bit frame sync
        return False
    if ((head[1] >> 3) & 0x03) == 0x01:  # reserved MPEG version
        return False
    if ((head[1] >> 1) & 0x03) == 0x00:  # reserved layer
        return False
    return True


def _audio_type(head: bytes) -> tuple[str, str] | None:
    """``(extension, mime)`` for WAV/MP3/FLAC magic bytes, else None."""
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return ".wav", "audio/wav"
    if head.startswith(b"fLaC"):
        return ".flac", "audio/flac"
    if _looks_like_mp3(head):
        return ".mp3", "audio/mpeg"
    return None


def _source_kind(kind: str) -> tuple[str, int, str]:
    """``(label, size cap, allowed types)`` for ``image`` / ``audio``."""
    if kind == "image":
        return "image", MAX_IMAGE_BYTES, "PNG/JPEG/WebP"
    if kind == "audio":
        return "audio", MAX_AUDIO_BYTES, "WAV/MP3/FLAC"
    raise ValueError(f"unknown source kind {kind!r}")  # pragma: no cover - internal only


def _sniff_source(path: pathlib.Path, asset_id: int, kind: str) -> tuple[str, str]:
    """Read the header of ``path`` and return ``(extension, mime)``; refuse the wrong type."""
    label, cap, allowed = _source_kind(kind)
    try:
        with open(path, "rb") as handle:
            head = handle.read(16)
        size = path.stat().st_size
    except OSError as error:
        raise LipsyncAssetError(
            f"{label} asset {asset_id} file cannot be read ({type(error).__name__})"
        ) from None
    if size <= 0:
        raise LipsyncAssetError(f"{label} asset {asset_id} file is empty")
    if size > cap:
        raise LipsyncAssetError(
            f"{label} asset {asset_id} file is {size} bytes; the cap is {cap}"
        )
    detected = _image_type(head) if kind == "image" else _audio_type(head)
    if detected is None:
        raise LipsyncAssetError(
            f"{label} asset {asset_id} file is not a supported {label} ({allowed})"
        )
    return detected


def _wav_seconds(path: pathlib.Path) -> float | None:
    """Exact duration of a PCM WAV from its ``fmt `` byte rate and ``data`` size, if parseable."""
    try:
        with open(path, "rb") as handle:
            header = handle.read(12)
            if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
                return None
            byte_rate: int | None = None
            data_size: int | None = None
            while byte_rate is None or data_size is None:
                chunk = handle.read(8)
                if len(chunk) < 8:
                    break
                chunk_id = chunk[:4]
                size = int.from_bytes(chunk[4:8], "little")
                if chunk_id == b"fmt ":
                    body = handle.read(16)
                    if len(body) >= 12:
                        byte_rate = int.from_bytes(body[8:12], "little") or None
                    remaining = size - len(body)
                    if remaining > 0:
                        handle.seek(remaining, os.SEEK_CUR)
                elif chunk_id == b"data":
                    data_size = size
                    handle.seek(size, os.SEEK_CUR)
                else:
                    handle.seek(size, os.SEEK_CUR)
                if size & 1:  # RIFF chunks are word-aligned
                    handle.seek(1, os.SEEK_CUR)
    except (OSError, ValueError, OverflowError):
        return None
    if byte_rate and data_size is not None:
        return round(data_size / byte_rate, 3)
    return None


def _flac_seconds(path: pathlib.Path) -> float | None:
    """Duration from a FLAC ``STREAMINFO`` block (sample rate + total samples), if parseable."""
    try:
        with open(path, "rb") as handle:
            header = handle.read(8)
            if len(header) < 8 or header[:4] != b"fLaC":
                return None
            block_type = header[4] & 0x7F
            length = int.from_bytes(header[5:8], "big")
            if block_type != 0 or length < 34:
                return None
            body = handle.read(34)
            if len(body) < 34:
                return None
            packed = int.from_bytes(body[10:18], "big")
            rate = (packed >> 44) & 0xFFFFF
            total = packed & ((1 << 36) - 1)
            if rate <= 0 or total <= 0:
                return None
            return round(total / rate, 3)
    except (OSError, ValueError, OverflowError):
        return None


def _audio_seconds(path: pathlib.Path) -> float | None:
    """Best-effort source-audio duration in seconds (WAV/FLAC exact; MP3 -> None).

    ``usage_entry.quantity`` must state the audio seconds only when they are actually known;
    MP3 frame-accurate duration would need a full scan (or a new dependency), so it is left
    unknown and the ledger records 0 rather than inventing a number.
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(16)
    except OSError:
        return None
    detected = _audio_type(head)
    if detected is None:
        return None
    if detected[0] == ".wav":
        return _wav_seconds(path)
    if detected[0] == ".flac":
        return _flac_seconds(path)
    return None


# --------------------------------------------------------------------------- HTTP plumbing
def _response_url(response: Any, fallback: str) -> str:
    """The URL a response actually came from (``response.geturl()``), fallback the request URL."""
    geturl = getattr(response, "geturl", None)
    if callable(geturl):
        try:
            value = geturl()
        except Exception:  # noqa: BLE001 - an unreadable URL is just the fallback
            value = None
        if isinstance(value, str) and value.strip():
            return value.strip()
    return fallback


def _check_redirect(request_url: str, what: str) -> str:
    """Return a validator for ``response.geturl()`` that refuses a foreign-host redirect."""
    expected = urllib.parse.urlsplit(request_url).hostname

    def check(response: Any) -> None:
        final = _response_url(response, request_url)
        actual = urllib.parse.urlsplit(final).hostname
        if expected and actual and actual.lower() != expected.lower():
            raise LipsyncRequestError(
                f"lipsync hedra {what} redirected off the provider host "
                f"({_safe_url(request_url)} -> {_safe_url(final)})"
            )

    return check


def _urlopen(request: urllib.request.Request, *, timeout: float, what: str) -> Any:
    """One request; every transport failure and foreign redirect becomes a typed error."""
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        raise LipsyncRequestError(_failure_text(what, error)) from None
    except urllib.error.URLError as error:
        raise LipsyncRequestError(_failure_text(what, error)) from None
    except TimeoutError:
        raise LipsyncRequestError(
            f"lipsync hedra {what} timed out after {timeout:g}s"
        ) from None
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise LipsyncRequestError(_failure_text(what, error)) from None
    _check_redirect(getattr(request, "full_url", ""), what)(response)
    return response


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


def _require_success(response: Any, what: str) -> None:
    status = _status(response)
    if status is not None and not 200 <= status < 300:
        raise LipsyncRequestError(f"lipsync hedra {what} failed with HTTP {status}")


def _read_bounded(response: Any, limit: int, what: str) -> bytes:
    """Read a body, refusing anything over ``limit`` bytes (never trusts Content-Length)."""
    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            chunk = response.read(READ_CHUNK)
            if not chunk:
                break
            if not isinstance(chunk, (bytes, bytearray)):
                raise LipsyncRequestError(f"lipsync hedra {what} returned a non-binary body")
            total += len(chunk)
            if total > limit:
                raise LipsyncRequestError(f"lipsync hedra {what} exceeds the {limit} byte cap")
            chunks.append(bytes(chunk))
    except LipsyncRequestError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise LipsyncRequestError(_failure_text(what, error)) from None
    return b"".join(chunks)


def _json_body(raw: bytes, what: str) -> Any:
    """Decode a JSON response body or raise a typed error (never a bare JSON traceback)."""
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise LipsyncRequestError(
            f"lipsync hedra {what} returned a non-JSON response"
        ) from None


def _content_type(response: Any) -> str | None:
    """Case-insensitive ``Content-Type`` of a response, header params stripped."""
    headers = getattr(response, "headers", None)
    value = None
    if headers is not None:
        getter = getattr(headers, "get", None)
        if callable(getter):
            for name in ("Content-Type", "content-type"):
                try:
                    candidate = getter(name)
                except Exception:  # noqa: BLE001 - a broken header map is "no type"
                    candidate = None
                if candidate:
                    value = candidate
                    break
    if not isinstance(value, str) or not value.strip():
        return None
    return value.split(";")[0].strip().lower() or None


def _api_request(base: str, path_or_url: str, *, data: bytes | None, method: str,
                 what: str, content_type: str | None = None,
                 timeout: float = REQUEST_TIMEOUT) -> Any:
    """One request to the Hedra API: the key travels only in the header, to the API host only."""
    url = path_or_url if path_or_url.startswith(("http://", "https://")) else f"{base}{path_or_url}"
    headers = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        "x-api-key": api_key(),
    }
    if content_type:
        headers["Content-Type"] = content_type
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    return _urlopen(request, timeout=timeout, what=what)


def _post_json(base: str, path: str, payload: Mapping[str, Any], what: str) -> Any:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with _api_request(
        base, path, data=body, method="POST", what=what, content_type="application/json"
    ) as response:
        _require_success(response, what)
        return _json_body(_read_bounded(response, BODY_LIMIT, what), what)


def _get_json(base: str, path: str, what: str) -> Any:
    with _api_request(base, path, data=None, method="GET", what=what) as response:
        _require_success(response, what)
        return _json_body(_read_bounded(response, BODY_LIMIT, what), what)


def _multipart_body(filename: str, mime: str, data: bytes) -> tuple[bytes, str]:
    """Build a one-file ``multipart/form-data`` body (urllib takes raw bytes)."""
    boundary = f"----creatoros{uuid.uuid4().hex}"
    marker = f"--{boundary}".encode("ascii")
    body = b"\r\n".join(
        [
            marker,
            f'Content-Disposition: form-data; name="file"; filename="{filename}"'.encode("ascii"),
            f"Content-Type: {mime}".encode("ascii"),
            b"",
            data,
            marker + b"--",
            b"",
        ]
    )
    return body, f"multipart/form-data; boundary={boundary}"


def _read_source(path: pathlib.Path, asset_id: int, kind: str) -> bytes:
    """Read one already-validated source file, keeping the size cap as a hard guard."""
    label, cap, _allowed = _source_kind(kind)
    try:
        data = path.read_bytes()
    except OSError as error:
        raise LipsyncAssetError(
            f"{label} asset {asset_id} file cannot be read ({type(error).__name__})"
        ) from None
    if len(data) > cap:
        raise LipsyncAssetError(
            f"{label} asset {asset_id} file is {len(data)} bytes; the cap is {cap}"
        )
    return data


def _provider_id(payload: Any, what: str, keys: tuple[str, ...]) -> str:
    """Extract a usable provider id from a JSON object (documented key names, bounded)."""
    if not isinstance(payload, Mapping):
        raise LipsyncRequestError(f"lipsync hedra {what} returned an unexpected response")
    for key in keys:
        value = payload.get(key)
        if _provider_id_value(value):
            return str(value).strip()
    raise LipsyncRequestError(f"lipsync hedra {what} returned no usable id")


def _upload_asset(base: str, path: pathlib.Path, asset_id: int, kind: str,
                  extension: str, mime: str) -> str:
    """Upload one source file to ``POST {base}/assets``; return the provider asset id."""
    data = _read_source(path, asset_id, kind)
    filename = f"cf_lipsync_{kind}_{asset_id}{extension}"
    body, content_type = _multipart_body(filename, mime, data)
    with _api_request(
        base, ASSETS_PATH, data=body, method="POST", what=f"upload {kind}",
        content_type=content_type,
    ) as response:
        _require_success(response, f"upload {kind}")
        payload = _json_body(
            _read_bounded(response, BODY_LIMIT, f"upload {kind}"), f"upload {kind}"
        )
    return _provider_id(payload, f"upload {kind}", ("id", "asset_id"))


def _create_generation(base: str, model: str, keyframe_id: str, audio_id: str) -> str:
    """Create the video generation (the documented Character-3 shape); return its id."""
    payload = {
        "type": "video",
        "ai_model": model,
        "start_keyframe_id": keyframe_id,
        "audio_id": audio_id,
    }
    response = _post_json(base, GENERATIONS_PATH, payload, "generations")
    return _provider_id(response, "generations", ("id", "generation_id"))


def _generation(base: str, generation_id: str) -> dict[str, Any]:
    """One poll of ``GET {base}/generations/<id>``."""
    quoted = urllib.parse.quote(generation_id, safe="")
    payload = _get_json(base, f"{GENERATIONS_PATH}/{quoted}", "generation")
    if not isinstance(payload, Mapping):
        raise LipsyncRequestError("lipsync hedra generation returned an unexpected response")
    return dict(payload)


def _generation_status(payload: Mapping[str, Any]) -> str:
    """The status string of a generation payload (a missing/blank one is a shape error)."""
    value = payload.get("status")
    if not isinstance(value, str) or not value.strip():
        raise LipsyncRequestError("lipsync hedra generation returned no usable status")
    return value.strip()


def _generation_error(payload: Mapping[str, Any]) -> str:
    """One-line, scrubbed, capped failure reason from a generation payload (may be empty)."""
    for key in ("error", "error_message", "failure_reason", "message", "detail"):
        value = payload.get(key)
        if isinstance(value, Mapping):
            value = value.get("message") or value.get("detail")
        if isinstance(value, str) and value.strip():
            return _scrub(value)[:200]
    return ""


def _wait(base: str, generation_id: str, deadline: float | None = None) -> dict[str, Any]:
    """Poll the generation until complete/error or the total deadline passes.

    A status outside the documented vocabulary fails fast instead of hanging for the full
    deadline: a wrong shape must be visible on the first call, not mistaken for slowness.
    """
    limit = POLL_DEADLINE if deadline is None else float(deadline)
    started = _clock()
    while True:
        if _clock() - started > limit:
            raise LipsyncRequestError(
                f"lipsync hedra generation did not finish within {int(limit)} s; "
                "the remote job may still be running (it is not resubmitted)"
            )
        payload = _generation(base, generation_id)
        status = _generation_status(payload)
        state = status.lower()
        if state in _COMPLETE_STATUSES:
            return payload
        if state in _ERROR_STATUSES:
            reason = _generation_error(payload)
            suffix = f": {reason}" if reason else "; see the Hedra dashboard"
            raise LipsyncRequestError(
                f"lipsync hedra generation failed (status {_scrub(status)[:60]!r}){suffix}"
            )
        if state in _PENDING_STATUSES:
            _sleep(POLL_INTERVAL)
            continue
        raise LipsyncRequestError(
            f"lipsync hedra generation returned an unexpected status "
            f"({_scrub(status)[:60]!r})"
        )


def _download_url(payload: Mapping[str, Any]) -> str:
    """The completed generation's video URL (documented flat keys, then a nested object)."""
    candidates: list[Any] = [
        payload.get(key)
        for key in ("url", "video_url", "download_url", "output_url")
    ]
    for key in ("result", "output", "asset", "video"):
        nested = payload.get(key)
        if isinstance(nested, Mapping):
            candidates.extend(
                nested.get(inner)
                for inner in ("url", "video_url", "download_url", "file_url")
            )
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            url = candidate.strip()
            if not _is_http_url(url):
                raise LipsyncRequestError(
                    "lipsync hedra generation returned a video URL that is not http(s) "
                    "(value not shown)"
                )
            return url
    raise LipsyncRequestError("lipsync hedra generation completed without a video URL")


def _video_extension(content_type: str | None, url: str) -> str:
    """Destination extension: the response content type first, then the URL suffix."""
    mapping = {
        "video/mp4": ".mp4",
        "video/webm": ".webm",
        "video/quicktime": ".mov",
        "video/x-matroska": ".mkv",
    }
    if content_type in mapping:
        return mapping[content_type]
    suffix = pathlib.PurePosixPath(urllib.parse.urlsplit(url).path).suffix.lower()
    return suffix if suffix in VIDEO_EXTENSIONS else ".mp4"


def _download_video(url: str) -> tuple[bytes, str]:
    """Download the finished video (no API key is sent to the download host)."""
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "video/mp4,video/webm;q=0.9,application/octet-stream;q=0.5",
            "User-Agent": USER_AGENT,
        },
        method="GET",
    )
    with _urlopen(request, timeout=DOWNLOAD_TIMEOUT, what="download") as response:
        _require_success(response, "download")
        content_type = _content_type(response)
        data = _read_bounded(response, MAX_OUTPUT_BYTES, "download")
    if not data:
        raise LipsyncRequestError("lipsync hedra download returned an empty body")
    return data, _video_extension(content_type, url)


def _write_atomic(destination: pathlib.Path, data: bytes) -> None:
    """Write ``<destination>.part`` then rename it, so a crash never leaves a half video."""
    temp = destination.with_name(destination.name + ".part")
    try:
        with open(temp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, destination)
    except OSError as error:
        _unlink(temp)
        raise LipsyncRequestError(
            f"lipsync: cannot write the video file ({type(error).__name__})"
        ) from None


# --------------------------------------------------------------------------- persistence
_SELECT_ASSET_SQL = """
select id, file, brand_id, prompt, width, height
  from asset
 where id = %s
"""

#: Idempotency key: the deterministic provenance prompt + the model that produced it.
_SELECT_EXISTING_SQL = """
select id, file
  from asset
 where prompt = %s and model = %s
 order by id desc
"""

#: The legacy table's columns (brand_id/width/height are nullable); provenance fills the
#: rights metadata in the same transaction.
_INSERT_ASSET_SQL = """
insert into asset(brand_id, prompt, file)
values (%s, %s, %s)
returning id
"""

#: The cost ledger line: a video second is ``unit='second'``; ``kind='other'`` is the only
#: allowed ``usage_entry`` kind that fits an external media API (see creator_schema.py).
_INSERT_USAGE_SQL = """
insert into usage_entry
    (workspace_id, kind, unit, quantity, reserved_minor, settled_minor, provider, model)
values (%s::uuid, %s, %s, %s, 0, 0, %s, %s)
"""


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
        raise LipsyncRequestError("lipsync asset insert returned no id")
    value = row.get("id") if isinstance(row, Mapping) else row[0]
    try:
        asset_id = int(value)
    except (TypeError, ValueError):
        raise LipsyncRequestError("lipsync asset insert returned no usable id") from None
    if asset_id <= 0:
        raise LipsyncRequestError("lipsync asset insert returned no usable id")
    return asset_id


def _source_asset(asset_id: int, kind: str) -> dict[str, Any]:
    """Load one legacy asset row (no workspace column exists on that table)."""
    rows = query(WS, _SELECT_ASSET_SQL, (asset_id,))
    if not rows:
        raise LipsyncAssetError(f"{kind} asset {asset_id} not found")
    row = dict(rows[0])
    file_name = _row_value(row, "file")
    if not isinstance(file_name, str) or not file_name.strip():
        raise LipsyncAssetError(f"{kind} asset {asset_id} has no file")
    return row


def _source_file(asset_id: int, row: Mapping[str, Any],
                 kind: str) -> tuple[pathlib.Path, str, str]:
    """Resolve, sniff and size-check one source file; returns (path, extension, mime)."""
    file_name = _row_value(row, "file")
    path = _resolve_media(file_name)
    if path is None:
        raise LipsyncAssetError(
            f"{kind} asset {asset_id} file {file_name!r} is missing from the media directory"
        )
    extension, mime = _sniff_source(path, asset_id, kind)
    return path, extension, mime


def _reused_asset(prompt: str, model: str, image_id: int, audio_id: int,
                  audio_seconds: int) -> dict[str, Any] | None:
    """An existing (file, asset row) pair for this prompt+model, or None (no network).

    The destination name is deterministic, so a row only counts when its file is under MEDIA
    and carries the expected ``lipsync_<image>_<audio>.`` prefix; a dangling row is ignored
    and the generation runs again.
    """
    rows = query(WS, _SELECT_EXISTING_SQL, (prompt, model))
    destination_prefix = f"{OUTPUT_PREFIX}_{image_id}_{audio_id}."
    for row in rows:
        name = _row_value(row, "file")
        if not isinstance(name, str) or not name.startswith(destination_prefix):
            continue
        path = _resolve_media(name)
        if path is None:
            continue
        try:
            reused_id = int(_row_value(row, "id", 0))
        except (TypeError, ValueError):
            continue
        if reused_id <= 0:
            continue
        log.info("lipsync: reused %s for asset %s + audio %s", name, image_id, audio_id)
        return {
            "asset_id": reused_id,
            "file": name,
            "seconds": audio_seconds,
            "model": model,
            "reused": True,
            "url": f"/media/{name}",
            "licence": LICENCE,
            "source_asset_id": image_id,
            "audio_asset_id": audio_id,
            "elapsed_seconds": 0.0,
            "provisional": PROVISIONAL,
        }
    return None


def _record_asset_row(source_row: Mapping[str, Any], filename: str, prompt: str,
                      model: str, audio_seconds: int) -> int:
    """Insert asset + provenance + usage_entry in ONE transaction; return the asset id."""
    brand_id = _row_value(source_row, "brand_id")
    with tx(WS) as cur:
        cur.execute(_INSERT_ASSET_SQL, (brand_id, prompt, filename))
        new_id = _row_id(cur.fetchone())
        provenance.record_asset(
            cur,
            new_id,
            model=model,
            licence=LICENCE,
            source_url=None,
            prompt=prompt,
        )
        cur.execute(
            _INSERT_USAGE_SQL,
            (WS, USAGE_KIND, USAGE_UNIT, audio_seconds, USAGE_PROVIDER, model),
        )
    return new_id


# --------------------------------------------------------------------------- public API
def generate(asset_id: int, audio_asset_id: int, *, model: str = DEFAULT_MODEL,
             force: bool = False) -> dict[str, Any]:
    """Turn one image asset + one audio asset into a talking-head video via Hedra.

    ``asset_id`` names the still image (PNG/JPEG/WebP) and ``audio_asset_id`` the voice track
    (WAV/MP3/FLAC) in the legacy ``asset`` table; both files must exist under MEDIA. ``model``
    defaults to ``character-3``. ``force=True`` re-runs the generation even when a lipsync
    asset for the same pair already exists.

    Returned keys: ``{asset_id, file, seconds, model, reused, url, licence, source_asset_id,
    audio_asset_id, elapsed_seconds, provisional}`` -- ``seconds`` is the source-audio length
    used for the ``usage_entry`` quantity (0 when it cannot be derived), ``elapsed_seconds``
    is the wall time of the call (0.0 on an idempotent reuse). Raises
    :class:`LipsyncUnavailable` when ``HEDRA_API_KEY`` is unset, :class:`LipsyncAssetError`
    (a ``ValueError``) when a source asset cannot be used, and :class:`LipsyncRequestError`
    when Hedra fails.

    **Provisional**: no live Hedra call has been made from this host yet.
    """
    image_value = _asset_id_value(asset_id)
    audio_value = _asset_id_value(audio_asset_id)
    model_value = _model_value(model)

    api_key()      # fail closed before touching the database or the network
    base = api_url()

    image_row = _source_asset(image_value, "image")
    audio_row = _source_asset(audio_value, "audio")
    image_path, image_extension, image_mime = _source_file(image_value, image_row, "image")
    audio_path, audio_extension, audio_mime = _source_file(audio_value, audio_row, "audio")
    audio_duration = _audio_seconds(audio_path)
    audio_seconds = int(round(audio_duration)) if audio_duration else 0
    prompt = PROMPT_TEMPLATE.format(image=image_value, audio=audio_value)

    started = _clock()
    if not force:
        reused = _reused_asset(prompt, model_value, image_value, audio_value, audio_seconds)
        if reused is not None:
            return reused

    keyframe_id = _upload_asset(base, image_path, image_value, "image",
                                image_extension, image_mime)
    uploaded_audio_id = _upload_asset(base, audio_path, audio_value, "audio",
                                      audio_extension, audio_mime)
    generation_id = _create_generation(base, model_value, keyframe_id, uploaded_audio_id)
    completed = _wait(base, generation_id)
    video, extension = _download_video(_download_url(completed))

    media = media_dir()
    try:
        media.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise LipsyncRequestError(
            f"lipsync: cannot create the media directory ({type(error).__name__})"
        ) from None

    filename = f"{OUTPUT_PREFIX}_{image_value}_{audio_value}{extension}"
    destination = media / filename
    existed = destination.exists()
    new_id = 0
    try:
        _write_atomic(destination, video)
        new_id = _record_asset_row(image_row, filename, prompt, model_value, audio_seconds)
    except BaseException:
        if not existed:
            _unlink(destination)
        raise

    elapsed = round(_clock() - started, 1)
    log.info(
        "lipsync: asset %s + audio %s -> %s (%s s audio, %s s wall, model %s, asset row %s)",
        image_value, audio_value, filename, audio_seconds, elapsed, model_value, new_id,
    )
    return {
        "asset_id": new_id,
        "file": filename,
        "seconds": audio_seconds,
        "model": model_value,
        "reused": False,
        "url": f"/media/{filename}",
        "licence": LICENCE,
        "source_asset_id": image_value,
        "audio_asset_id": audio_value,
        "elapsed_seconds": elapsed,
        "provisional": PROVISIONAL,
    }


def describe() -> dict[str, Any]:
    """Configuration snapshot: a boolean, env *names* (never values), host-only endpoint.

    ``provisional`` is always ``True``: the API shape is documented from public docs and the
    first live call must be verified before the lane is trusted (see :data:`NOTE`).
    """
    configured = available()
    endpoint = None
    if configured:
        try:
            endpoint = _host_url(api_url())
        except LipsyncError:
            endpoint = None
    return {
        "provider": "hedra",
        "job": "lipsync",
        "configured": configured,
        "endpoint": endpoint,
        "env_required": [API_KEY_ENV],
        "api_url_env": API_URL_ENV,
        "default_api_url": DEFAULT_API_URL,
        "default_model": DEFAULT_MODEL,
        "licence": LICENCE,
        "provisional": PROVISIONAL,
        "poll_deadline": POLL_DEADLINE,
        "poll_interval": POLL_INTERVAL,
        "request_timeout": REQUEST_TIMEOUT,
        "download_timeout": DOWNLOAD_TIMEOUT,
        "max_image_bytes": MAX_IMAGE_BYTES,
        "max_audio_bytes": MAX_AUDIO_BYTES,
        "max_output_bytes": MAX_OUTPUT_BYTES,
        "notes": NOTE,
    }


__all__ = [
    "API_KEY_ENV",
    "API_URL_ENV",
    "DEFAULT_API_URL",
    "ASSETS_PATH",
    "GENERATIONS_PATH",
    "DEFAULT_MODEL",
    "LICENCE",
    "PROMPT_TEMPLATE",
    "OUTPUT_PREFIX",
    "REQUEST_TIMEOUT",
    "DOWNLOAD_TIMEOUT",
    "POLL_DEADLINE",
    "POLL_INTERVAL",
    "BODY_LIMIT",
    "MAX_IMAGE_BYTES",
    "MAX_AUDIO_BYTES",
    "MAX_OUTPUT_BYTES",
    "IMAGE_EXTENSIONS",
    "AUDIO_EXTENSIONS",
    "VIDEO_EXTENSIONS",
    "USAGE_KIND",
    "USAGE_UNIT",
    "USAGE_PROVIDER",
    "PROVISIONAL",
    "NOTE",
    "LipsyncError",
    "LipsyncUnavailable",
    "LipsyncRequestError",
    "LipsyncAssetError",
    "available",
    "api_key",
    "api_url",
    "media_dir",
    "generate",
    "describe",
]
