"""Image upscaling for CreatorOS Lite through the existing ComfyUI GPU lane.

There is no new service: one content-factory asset is pushed into ComfyUI's input dir with
ComfyUI's own ``POST /upload/image`` API, the committed 4x graph
(``compose/heavy/workflows/upscale-4x.json``, inlined here as :data:`COMFY_WORKFLOW`) runs on
the shared GTX 1060 (``--lowvram``), and the result is copied out of the read-only
``/comfy-output`` mount into ``MEDIA``. A failure never invents an asset row.

Flow of :func:`upscale_asset`::

    asset row --(legacy table, id)--> MEDIA/<flat or safe relative path>
        --sniff the magic bytes--> valid PNG/JPEG/WebP/BMP/TIFF only
        --POST /upload/image (multipart field "image", overwrite=true)--> ComfyUI input name
        --POST /prompt {load_image -> upscale_model -> upscale -> save_image}--> prompt_id
        --GET /history/<prompt_id> until finished (300 s)--> outputs["save_image"]["images"][0]
        --copy /comfy-output/<subfolder>/<file>--> MEDIA/upscale_<asset_id>_4x.png
        --one transaction--> new asset row + provenance (model=<checkpoint>, licence=lab-owned,
          prompt="upscale of asset <id>")

Details that matter on this host:

* ComfyUI's input dir is NOT mounted into content-factory, so the source image is uploaded;
  the upload name is deterministic (``cf_upscale_<asset_id>.<ext>``) and ``overwrite=true``
  keeps one file per source asset instead of littering ComfyUI's input dir;
* the graph is seed-free: only ``load_image.image``, ``upscale_model.model_name`` and
  ``save_image.filename_prefix`` vary per call;
* **``save_image.filename_prefix`` is unique per request** (``upscale/upscale_<asset_id>_<10
  hex>``, see :func:`output_prefix`). ComfyUI caches every node by its input signature: with a
  fixed prefix, a repeat run is served entirely from cache, history reports ``status: success``
  plus the *old* filename, yet ``SaveImage`` never executes and writes nothing. If that old file
  has been deleted (or the cache outlived it), the lane used to surface a phantom success and a
  missing file. The fresh prefix makes ``SaveImage`` execute and write a real file on every
  submitted job; the copy step still trusts only the filename ``/history`` actually reports, and
  a reported output that is absent raises an actionable retry error instead of a fake success;
* one module-wide :data:`COMFY_LOCK` serialises **submit + poll** (the same convention as
  ``music.py``): ComfyUI runs one GPU job at a time and the card is shared with SDXL/Z-Image.
  ``main.py`` may point it at its own GPU slot (``creator_upscale.COMFY_LOCK = _GPU_LOCK``);
* the upload and the ``/object_info`` model probe happen *outside* the lock - they do not
  touch the GPU;
* the job is never blindly interrupted on timeout: ``POST /interrupt`` could kill a
  *different* queued job (e.g. an SDXL render), so a slow job times out and its output is left
  under the ComfyUI output mount for a later manual reuse;
* ComfyUI writes PNG (``SaveImage``), so the destination is ``.png``; the module still reads
  the real extension from the history entry and verifies the output file before copying.

Idempotency: a second call for the same source asset + model is a no-op when the file and the
asset row already exist (and ``force`` is false) - no upload, no GPU job. It keys on the
deterministic provenance prompt + model, never on the per-request ComfyUI prefix. ``force=True``
runs the job again and inserts a new asset row pointing at the same deterministic file name.

Tenancy: ``asset`` is the legacy table created by ``main.py`` and has no ``workspace_id``
column (see ``provenance.py``), so its rows cannot be tenant-filtered; every statement is still
parameterized and ``query``/``tx`` are called with the single workspace id only because
``db.py`` pins the session with it. Nothing here is an f-string SQL, argv or subprocess call.
The lane carries no credential: ``COMFY_URL`` is the only required env var and it is never
printed (errors reduce URLs to ``scheme://host[:port]/path``).

Integration (``main.py`` - import + route, no change needed inside the module)::

    import upscale as creator_upscale
    creator_upscale.COMFY_LOCK = _GPU_LOCK          # share the one GPU slot with music

    @app.post("/creator/upscale/{asset_id}")
    def creator_upscale_image(asset_id: int, force: bool = False):
        try:
            return creator_upscale.upscale_asset(asset_id, force=force)
        except creator_upscale.UpscaleUnavailable as exc:
            raise HTTPException(503, f"upscale lane not configured: "
                                     f"{', '.join(exc.env_names) or 'COMFY_URL'}")
        except creator_upscale.UpscaleAssetError as exc:
            raise HTTPException(400, str(exc))
        except creator_upscale.UpscaleRequestError as exc:
            raise HTTPException(502, str(exc))

The Dockerfile must also copy this file into the image (``COPY ... upscale.py ./``).

Tests replace ``urllib.request.urlopen``, the clock/sleep hooks and the DB helpers; no
network, no ComfyUI, no Postgres.
"""
from __future__ import annotations

import copy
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
import uuid
from collections.abc import Mapping
from typing import Any

import provenance
from db import WS, query, tx

# --------------------------------------------------------------------------- constants
#: ComfyUI base URL (compose sets http://comfyui:18188). The only required setting.
COMFY_URL_ENV = "COMFY_URL"
#: Override for the ComfyUI output mount (tests/ops only; default /comfy-output).
COMFY_OUTPUT_DIR_ENV = "COMFY_OUTPUT_DIR"
#: Optional model override; the installed list from ComfyUI wins when this file is absent.
MODEL_ENV = "UPSCALE_MODEL"

#: ComfyUI HTTP paths (the prompt is always posted to the root API, no sub-prefix).
UPLOAD_PATH = "/upload/image"
PROMPT_PATH = "/prompt"
HISTORY_PATH = "/history"
OBJECT_INFO_PATH = "/object_info/UpscaleModelLoader"

#: Real-ESRGAN 4x, the checkpoint deployed under D:\lab-data\models\comfyui\upscale_models.
DEFAULT_MODEL = "RealESRGAN_x4plus.pth"
#: The fixed ratio of the deployed checkpoints (both candidates are x4).
SCALE = 4
#: Every upscale is lab-owned output, exactly like a locally generated image.
LICENCE = "lab-owned"
#: The provenance prompt recorded for a derived asset (also the idempotency key with model).
PROMPT_PREFIX = "upscale of asset "
#: ComfyUI output subfolder + file prefix the workflow writes.
OUTPUT_SUBFOLDER = "upscale"
OUTPUT_PREFIX = "upscale/upscale"
#: Where ComfyUI's output dir is mounted read-only in this container.
DEFAULT_COMFY_OUTPUT_DIR = "/comfy-output"
#: ComfyUI's queue client id (the same value /generate-image and music.py use).
COMFY_CLIENT_ID = "factory"

#: One HTTP request to ComfyUI (upload/history/object_info): short, the poll loop owns the wait.
COMFY_REQUEST_TIMEOUT = 120.0
#: Total submit -> finished deadline. A 4x pass on a 768 px PNG takes seconds; 300 s is slack.
COMFY_POLL_DEADLINE = 300.0
#: Poll interval while ComfyUI works.
COMFY_POLL_INTERVAL = 3.0
#: Metadata bodies are small; refuse anything absurd.
COMFY_BODY_LIMIT = 2 * 1024 * 1024
#: Source image cap (a 25 MB PNG is already far beyond what this lane should chew on).
MAX_IMAGE_BYTES = 25 * 1024 * 1024
#: Output cap (a 4x 1536 px PNG stays well under this; it stops a runaway write).
MAX_OUTPUT_BYTES = 64 * 1024 * 1024
#: Size of one ``read()``/copy chunk.
READ_CHUNK = 64 * 1024
#: Extensions ComfyUI accepts in ``UpscaleModelLoader`` (pth/safetensors are the deployed ones).
MODEL_EXTENSIONS = (".pth", ".safetensors", ".pt", ".ckpt", ".bin")
#: Extensions ComfyUI's ``LoadImage`` can decode (the sniffed type is what decides, not the name).
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif")
#: Source-with-output extension for the copied file; SaveImage always writes PNG.
OUTPUT_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")

USER_AGENT = "creatoros-lite/1.0"

#: Status shown by :func:`describe`.
NOTE = (
    f"Real-ESRGAN 4x through ComfyUI ({DEFAULT_MODEL}); source images are uploaded to ComfyUI, "
    f"one GPU job at a time, {int(COMFY_POLL_DEADLINE)} s poll deadline."
)

#: One upscale at a time: the 6 GB card is shared with music and SDXL/Z-Image (--lowvram).
#: A module-level Lock is what stops two upscale jobs stacking on the GPU.
COMFY_LOCK = threading.Lock()

#: Injectable clock/sleep so tests never wait on a real poll interval.
_clock = time.monotonic
_sleep = time.sleep

#: The committed workflow (compose/heavy/workflows/upscale-4x.json) inlined as a template: the
#: image build context does not include the compose tree, so there is deliberately no runtime
#: file dependency. Node ids/values mirror the artifact exactly; the per-request overrides are
#: applied by :func:`build_workflow` on a deep copy.
COMFY_WORKFLOW: dict[str, dict] = {
    "load_image": {
        "class_type": "LoadImage",
        "inputs": {"image": "example.png"},
    },
    "upscale_model": {
        "class_type": "UpscaleModelLoader",
        "inputs": {"model_name": DEFAULT_MODEL},
    },
    "upscale": {
        "class_type": "ImageUpscaleWithModel",
        "inputs": {"upscale_model": ["upscale_model", 0], "image": ["load_image", 0]},
    },
    "save_image": {
        "class_type": "SaveImage",
        "inputs": {"images": ["upscale", 0], "filename_prefix": OUTPUT_PREFIX},
    },
}

# Self-contained logger (uvicorn configures uvicorn.* only).
log = logging.getLogger("upscale")
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s upscale: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False


# --------------------------------------------------------------------------- errors
class UpscaleError(Exception):
    """Base class for every upscale failure (typed, safe to catch at a route)."""


class UpscaleUnavailable(UpscaleError):
    """The ComfyUI lane is not configured in this process.

    ``env_names`` holds the environment variable names that would enable the lane (never a
    value).
    """

    def __init__(self, env_names: list[str] | tuple[str, ...] = ()):
        self.env_names = (env_names,) if isinstance(env_names, str) else tuple(env_names)
        configured = ", ".join(self.env_names)
        names = configured or COMFY_URL_ENV
        super().__init__(f"image upscaling is not configured; set {names}")


class UpscaleRequestError(UpscaleError):
    """The ComfyUI request failed (network, HTTP, shape, size, unsafe output path)."""


class UpscaleAssetError(UpscaleError, ValueError):
    """The requested source asset/model cannot be upscaled (a caller/state problem).

    Also a ``ValueError`` so a route can map it to 400 without a special case, while a typed
    catch (``except UpscaleAssetError``) stays available for callers that want the reason.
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


def available() -> bool:
    """True when the ComfyUI lane is configured (``COMFY_URL`` non-blank)."""
    return bool(_env(COMFY_URL_ENV))


def comfy_url() -> str:
    """Base URL of the ComfyUI lane (no trailing slash); fails closed when unset."""
    raw = _env(COMFY_URL_ENV)
    if not raw:
        raise UpscaleUnavailable([COMFY_URL_ENV])
    base = raw.rstrip("/")
    if not _is_http_url(base, allow_userinfo=True):
        raise UpscaleRequestError(f"{COMFY_URL_ENV} must be an http(s) URL (value not shown)")
    return base


def configured_model() -> str:
    """The model this process would use when the caller passes none (env, else the default)."""
    return _env(MODEL_ENV) or DEFAULT_MODEL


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
    """Collapse to one line and remove every URL query string."""
    scrubbed = _URL_RE.sub(lambda match: _safe_url(match.group(0)), str(text or ""))
    return " ".join(scrubbed.split())


def _failure_text(what: str, error: BaseException) -> str:
    """The only place a request failure becomes text (single line, URL-safe)."""
    if isinstance(error, urllib.error.HTTPError):
        code = int(getattr(error, "code", 0) or 0)
        detail = _scrub(str(getattr(error, "reason", "") or ""))
        suffix = f" ({detail})" if detail else ""
        return f"upscale comfyui {what} failed with HTTP {code}{suffix}"
    if isinstance(error, urllib.error.URLError):
        reason = getattr(error, "reason", None)
        kind = type(reason).__name__ if reason is not None else "URLError"
        detail = _scrub(str(reason or ""))[:160]
        suffix = f": {detail}" if detail else ""
        return f"upscale comfyui {what} failed ({kind}){suffix}"
    detail = _scrub(str(error))[:160]
    suffix = f": {detail}" if detail else ""
    return f"upscale comfyui {what} failed ({type(error).__name__}){suffix}"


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


_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}")


def _model_value(model_name: Any) -> str:
    """Validate an ``UpscaleModelLoader`` file name: one plain file, known suffix."""
    if not isinstance(model_name, str) or not model_name.strip():
        raise ValueError("model_name must be a non-empty file name")
    value = model_name.strip()
    if not _MODEL_RE.fullmatch(value):
        raise ValueError("model_name must be one plain file name (letters, digits, . _ -)")
    if not value.lower().endswith(MODEL_EXTENSIONS):
        allowed = ", ".join(MODEL_EXTENSIONS)
        raise ValueError(f"model_name must end with one of: {allowed}")
    return value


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


# --------------------------------------------------------------------------- image sniffing
#: Magic bytes -> (extension, content type). The file name a row carries is not trusted: what
#: ComfyUI can decode is decided by the bytes that would be uploaded.
_IMAGE_MAGIC: tuple[tuple[bytes, str, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", ".png", "image/png"),
    (b"\xff\xd8\xff", ".jpg", "image/jpeg"),
    (b"GIF87a", ".gif", "image/gif"),
    (b"GIF89a", ".gif", "image/gif"),
    (b"BM", ".bmp", "image/bmp"),
    (b"II*\x00", ".tiff", "image/tiff"),
    (b"MM\x00*", ".tiff", "image/tiff"),
)


def _image_type(head: bytes) -> tuple[str, str] | None:
    """``(extension, mime)`` for the magic bytes, or None when this is not a known image."""
    for magic, extension, mime in _IMAGE_MAGIC:
        if head.startswith(magic):
            return extension, mime
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp", "image/webp"
    return None


def _sniff_image(path: pathlib.Path, asset_id: int) -> tuple[str, str]:
    """Read the header of ``path`` and return ``(extension, mime)``; refuse non-images."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(16)
        size = path.stat().st_size
    except OSError as error:
        raise UpscaleAssetError(
            f"asset {asset_id} file cannot be read ({type(error).__name__})"
        ) from None
    if size <= 0:
        raise UpscaleAssetError(f"asset {asset_id} file is empty")
    if size > MAX_IMAGE_BYTES:
        raise UpscaleAssetError(
            f"asset {asset_id} file is {size} bytes; the cap is {MAX_IMAGE_BYTES}"
        )
    kind = _image_type(head)
    if kind is None:
        allowed = "/".join(extension.lstrip(".") for extension in IMAGE_EXTENSIONS[:5])
        raise UpscaleAssetError(
            f"asset {asset_id} file is not a supported image ({allowed})"
        )
    return kind


def _image_size(path: pathlib.Path) -> tuple[int | None, int | None]:
    """Best-effort ``(width, height)`` for a PNG/JPEG/WebP/BMP file; ``(None, None)`` otherwise."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(64)
            if head.startswith(b"\x89PNG\r\n\x1a\n"):
                if len(head) >= 24 and head[12:16] == b"IHDR":
                    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
                return None, None
            if head.startswith(b"BM") and len(head) >= 26:
                return int.from_bytes(head[18:22], "little"), int.from_bytes(head[22:26], "little")
            if len(head) >= 30 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                if head[12:16] == b"VP8X":
                    width = int.from_bytes(head[24:27], "little") + 1
                    height = int.from_bytes(head[27:30], "little") + 1
                    return width, height
                return None, None
            if head.startswith(b"\xff\xd8"):
                handle.seek(2)
                while True:
                    marker = handle.read(2)
                    if len(marker) != 2 or marker[0] != 0xFF:
                        return None, None
                    code = marker[1]
                    if code in (0xD8, 0xD9):  # SOI/EOI: no dimensions
                        return None, None
                    length_raw = handle.read(2)
                    if len(length_raw) != 2:
                        return None, None
                    length = int.from_bytes(length_raw, "big")
                    if length < 2:
                        return None, None
                    if code in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                                0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                        body = handle.read(5)
                        if len(body) != 5:
                            return None, None
                        return int.from_bytes(body[3:5], "big"), int.from_bytes(body[1:3], "big")
                    handle.seek(length - 2, os.SEEK_CUR)
    except (OSError, OverflowError, ValueError):
        return None, None
    return None, None


# --------------------------------------------------------------------------- output paths
def _safe_relative_parts(value: str, what: str) -> list[str]:
    """Split an untrusted relative path into safe segments (no absolute/.. escaping)."""
    text = str(value or "").strip().replace("\\", "/")
    if not text:
        return []
    if text.startswith("/"):
        raise UpscaleRequestError(f"upscale comfyui {what} is an absolute path")
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise UpscaleRequestError(f"upscale comfyui {what} is not a safe relative path")
    return parts


def _resolve_media(name: str) -> pathlib.Path | None:
    """Resolve a safe MEDIA-relative path; None when it is unsafe or missing."""
    text = str(name or "").strip().replace("\\", "/")
    if not text:
        return None
    pure = pathlib.PurePosixPath(text)
    if pure.is_absolute() or any(part == ".." for part in pure.parts):
        return None
    if ".." in text.split("/"):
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


def _copy_atomic(source: pathlib.Path, destination: pathlib.Path) -> int:
    """Copy one local file to ``<destination>.part`` then rename it; returns bytes copied."""
    temp = destination.with_name(destination.name + ".part")
    copied = 0
    try:
        try:
            size = source.stat().st_size
        except OSError as error:
            raise UpscaleRequestError(
                f"upscale comfyui output cannot be read ({type(error).__name__})"
            ) from None
        if size <= 0:
            raise UpscaleRequestError("upscale comfyui output is empty")
        if size > MAX_OUTPUT_BYTES:
            raise UpscaleRequestError(
                f"upscale comfyui output is {size} bytes; the cap is {MAX_OUTPUT_BYTES}"
            )
        with open(source, "rb") as reader, open(temp, "wb") as writer:
            while True:
                chunk = reader.read(READ_CHUNK)
                if not chunk:
                    break
                copied += len(chunk)
                if copied > MAX_OUTPUT_BYTES:
                    raise UpscaleRequestError(
                        f"upscale comfyui output exceeds the {MAX_OUTPUT_BYTES} byte cap"
                    )
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())
        if copied <= 0:
            raise UpscaleRequestError("upscale comfyui output is empty")
        os.replace(temp, destination)
    except UpscaleRequestError:
        _unlink(temp)
        raise
    except OSError as error:
        _unlink(temp)
        raise UpscaleRequestError(
            f"upscale comfyui output copy failed ({type(error).__name__})"
        ) from None
    return copied


# --------------------------------------------------------------------------- HTTP plumbing
def _urlopen(request: urllib.request.Request, *, timeout: float, what: str) -> Any:
    """One request; every transport failure becomes :class:`UpscaleRequestError`."""
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        raise UpscaleRequestError(_failure_text(what, error)) from None
    except urllib.error.URLError as error:
        raise UpscaleRequestError(_failure_text(what, error)) from None
    except TimeoutError:
        raise UpscaleRequestError(f"upscale comfyui {what} timed out after {timeout:g}s") from None
    except (OSError, ValueError) as error:
        raise UpscaleRequestError(_failure_text(what, error)) from None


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


def _read_bounded(response: Any, limit: int, what: str) -> bytes:
    """Read a body, refusing anything over ``limit`` bytes (never trusts Content-Length)."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = response.read(READ_CHUNK)
        if not chunk:
            break
        if not isinstance(chunk, (bytes, bytearray)):
            raise UpscaleRequestError(f"upscale comfyui {what} returned a non-binary body")
        total += len(chunk)
        if total > limit:
            raise UpscaleRequestError(f"upscale comfyui {what} exceeds the {limit} byte cap")
        chunks.append(bytes(chunk))
    return b"".join(chunks)


def _json_body(raw: bytes, what: str) -> Any:
    """Decode a JSON response body or raise a typed error (never a bare JSON traceback)."""
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise UpscaleRequestError(f"upscale comfyui {what} returned a non-JSON response") from None


def _comfy_request(url: str, *, data: bytes | None, what: str, method: str,
                   content_type: str | None = None) -> Any:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = content_type or "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    return _urlopen(request, timeout=COMFY_REQUEST_TIMEOUT, what=what)


# --------------------------------------------------------------------------- ComfyUI lane
def _model_options(entry: Any) -> list[str]:
    """The ``model_name`` choices out of ComfyUI's object_info shape(s).

    ComfyUI 0.3.77 answers ``["COMBO", {"options": [...]}]``; older builds answer
    ``[[names], {...}]``. Anything else is treated as "no list" (the lane then trusts the
    configured name and lets ComfyUI validate it at submit time).
    """
    if not isinstance(entry, (list, tuple)) or not entry:
        return []
    metadata = entry[1] if len(entry) > 1 else None
    if isinstance(metadata, Mapping):
        options = metadata.get("options")
        if isinstance(options, (list, tuple)):
            return [name for name in options if isinstance(name, str) and name.strip()]
    first = entry[0]
    if isinstance(first, (list, tuple)):
        return [name for name in first if isinstance(name, str) and name.strip()]
    return []


def _installed_models(base: str) -> list[str]:
    """Ask ComfyUI which upscale checkpoints it can see; [] when the answer has no list."""
    try:
        with _comfy_request(
            f"{base}{OBJECT_INFO_PATH}", data=None, what="object_info", method="GET"
        ) as response:
            status = _status(response)
            if status is not None and not 200 <= status < 300:
                raise UpscaleRequestError(
                    f"upscale comfyui object_info failed with HTTP {status}"
                )
            payload = _json_body(
                _read_bounded(response, COMFY_BODY_LIMIT, "object_info"), "object_info"
            )
    except UpscaleRequestError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise UpscaleRequestError(_failure_text("object_info", error)) from None
    if not isinstance(payload, Mapping):
        return []
    node = payload.get("UpscaleModelLoader")
    if not isinstance(node, Mapping):
        return []
    inputs = node.get("input")
    required = inputs.get("required") if isinstance(inputs, Mapping) else None
    if not isinstance(required, Mapping):
        return []
    return _model_options(required.get("model_name"))


def _select_model(requested: str | None, installed: list[str]) -> str:
    """Pick the checkpoint: an explicit request must exist; a default falls back to what is here."""
    candidate = requested or configured_model()
    if not installed:
        return candidate
    if candidate in installed:
        return candidate
    if requested is not None:
        available = ", ".join(sorted(installed)) or "none"
        raise UpscaleAssetError(
            f"upscale model {candidate!r} is not installed in ComfyUI; available: {available}"
        )
    fallback = sorted(installed)[0]
    log.info("upscale: %s is not installed; using %s", candidate, fallback)
    return fallback


def output_prefix(asset_id: int) -> str:
    """A ComfyUI ``SaveImage`` prefix that is unique per request.

    ComfyUI caches **every** node by its input signature and can answer a repeated prompt
    entirely from cache: with a constant ``filename_prefix`` the cached ``SaveImage`` reports
    the previous filename without executing, so no file is written and a later copy hits
    "output not present". The 10 random hex characters make ``SaveImage``'s signature differ
    on every submitted job, forcing it to execute and write a real file; the asset id keeps
    the file traceable in ComfyUI's output dir (``upscale/upscale_<asset_id>_<10 hex>``).
    """
    value = _asset_id_value(asset_id)
    return f"{OUTPUT_PREFIX}_{value}_{uuid.uuid4().hex[:10]}"


def build_workflow(image_name: str, model_name: str, filename_prefix: str) -> dict:
    """Deep-copy the committed 4x graph and apply the three per-request overrides.

    Pure function (no network, no files): the template is never mutated, so concurrent calls
    cannot leak one job's input name into another. The graph has no seed - an upscale of the
    same source with the same model is deterministic, which is what idempotency relies on.
    Callers pass :func:`output_prefix` for ``filename_prefix`` so the SaveImage node cannot be
    served from ComfyUI's execution cache (see that helper).
    """
    workflow = copy.deepcopy(COMFY_WORKFLOW)
    workflow["load_image"]["inputs"]["image"] = image_name
    workflow["upscale_model"]["inputs"]["model_name"] = model_name
    workflow["save_image"]["inputs"]["filename_prefix"] = filename_prefix
    return workflow


def _multipart_body(file_field: str, filename: str, mime: str, data: bytes,
                    fields: Mapping[str, str]) -> tuple[bytes, str]:
    """Build a multipart/form-data body without any HTTP library (urllib takes raw bytes)."""
    boundary = f"----creatoros{uuid.uuid4().hex}"
    marker = f"--{boundary}".encode("ascii")
    lines: list[bytes] = []
    for name, value in fields.items():
        lines.extend(
            [
                marker,
                f'Content-Disposition: form-data; name="{name}"'.encode("ascii"),
                b"",
                str(value).encode("utf-8"),
            ]
        )
    lines.extend(
        [
            marker,
            f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"'.encode(
                "ascii"
            ),
            f"Content-Type: {mime}".encode("ascii"),
            b"",
            data,
            marker + b"--",
            b"",
        ]
    )
    return b"\r\n".join(lines), f"multipart/form-data; boundary={boundary}"


def _upload_image(base: str, source: pathlib.Path, asset_id: int,
                  extension: str, mime: str) -> str:
    """Upload the source image to ComfyUI's input dir; return the name LoadImage must use."""
    try:
        data = source.read_bytes()
    except OSError as error:
        raise UpscaleAssetError(
            f"asset {asset_id} file cannot be read ({type(error).__name__})"
        ) from None
    filename = f"cf_upscale_{asset_id}{extension}"
    body, content_type = _multipart_body(
        "image", filename, mime, data, {"type": "input", "overwrite": "true"}
    )
    try:
        with _comfy_request(
            f"{base}{UPLOAD_PATH}", data=body, what="upload", method="POST",
            content_type=content_type,
        ) as response:
            status = _status(response)
            if status is not None and not 200 <= status < 300:
                raise UpscaleRequestError(f"upscale comfyui upload failed with HTTP {status}")
            payload = _json_body(
                _read_bounded(response, COMFY_BODY_LIMIT, "upload"), "upload"
            )
    except UpscaleRequestError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise UpscaleRequestError(_failure_text("upload", error)) from None
    if not isinstance(payload, Mapping):
        raise UpscaleRequestError("upscale comfyui upload returned an unexpected response")
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise UpscaleRequestError("upscale comfyui upload returned no image name")
    name_parts = _safe_relative_parts(name, "upload name")
    if len(name_parts) != 1:
        raise UpscaleRequestError("upscale comfyui upload name must be a single file name")
    subfolder = payload.get("subfolder")
    sub_parts = _safe_relative_parts(subfolder if isinstance(subfolder, str) else "",
                                     "upload subfolder")
    return "/".join(sub_parts + name_parts)


def _submit(base: str, workflow: dict) -> str:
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
                raise UpscaleRequestError(f"upscale comfyui prompt failed with HTTP {status}")
            payload = _json_body(
                _read_bounded(response, COMFY_BODY_LIMIT, "prompt"), "prompt"
            )
    except UpscaleRequestError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise UpscaleRequestError(_failure_text("prompt", error)) from None
    if not isinstance(payload, Mapping):
        raise UpscaleRequestError("upscale comfyui prompt returned an unexpected response")
    node_errors = payload.get("node_errors")
    if node_errors:
        detail = _scrub(json.dumps(node_errors, ensure_ascii=False))[:300]
        raise UpscaleRequestError(f"upscale comfyui rejected the workflow: {detail}")
    prompt_id = payload.get("prompt_id")
    if not isinstance(prompt_id, str) or not prompt_id.strip():
        raise UpscaleRequestError("upscale comfyui prompt returned no prompt_id")
    prompt_id = prompt_id.strip()
    if len(prompt_id) > 100 or not re.fullmatch(r"[A-Za-z0-9_-]+", prompt_id):
        raise UpscaleRequestError("upscale comfyui prompt returned an unusable prompt_id")
    return prompt_id


def _history(base: str, prompt_id: str) -> dict | None:
    """One history poll: the finished entry, None while still running, typed error on failure."""
    url = f"{base}{HISTORY_PATH}/{urllib.parse.quote(prompt_id, safe='')}"
    try:
        with _comfy_request(url, data=None, what="history", method="GET") as response:
            status = _status(response)
            if status is not None and not 200 <= status < 300:
                raise UpscaleRequestError(f"upscale comfyui history failed with HTTP {status}")
            payload = _json_body(
                _read_bounded(response, COMFY_BODY_LIMIT, "history"), "history"
            )
    except UpscaleRequestError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise UpscaleRequestError(_failure_text("history", error)) from None
    if not isinstance(payload, Mapping):
        raise UpscaleRequestError("upscale comfyui history returned an unexpected response")
    entry = payload.get(prompt_id)
    if entry is None:
        return None
    if not isinstance(entry, Mapping):
        raise UpscaleRequestError("upscale comfyui history returned an unexpected entry")
    status = entry.get("status")
    status_str = ""
    completed = None
    if isinstance(status, Mapping):
        status_str = str(status.get("status_str") or "").strip().lower()
        completed = status.get("completed")
    if status_str == "error":
        detail = _comfy_error_detail(status)
        suffix = f": {detail}" if detail else "; see the comfyui logs"
        raise UpscaleRequestError(f"upscale comfyui job failed (status error){suffix}")
    if completed is False and status_str != "success":
        return None
    return dict(entry)


def _comfy_error_detail(status: Any) -> str:
    """One-line reason from ComfyUI's execution_error message, scrubbed and capped."""
    if not isinstance(status, Mapping):
        return ""
    messages = status.get("messages")
    if not isinstance(messages, (list, tuple)):
        return ""
    for message in messages:
        if not isinstance(message, (list, tuple)) or len(message) < 2:
            continue
        if str(message[0]) != "execution_error" or not isinstance(message[1], Mapping):
            continue
        detail = message[1].get("exception_message") or message[1].get("exception_type")
        if detail:
            return _scrub(str(detail))[:200]
    return ""


def _wait(base: str, prompt_id: str, deadline: float | None = None) -> dict:
    """Poll history until the job finishes or the total deadline passes."""
    limit = COMFY_POLL_DEADLINE if deadline is None else float(deadline)
    started = _clock()
    while True:
        if _clock() - started > limit:
            raise UpscaleRequestError(
                f"upscale comfyui job did not finish within {int(limit)} s; the GPU job may "
                "still be running (its output is left under the comfyui output mount)"
            )
        entry = _history(base, prompt_id)
        if entry is not None:
            return entry
        _sleep(COMFY_POLL_INTERVAL)


def _comfy_image_output(entry: Mapping[str, Any]) -> tuple[str, str]:
    """Extract ``(filename, subfolder)`` from ``outputs['save_image']['images'][0]``."""
    outputs = entry.get("outputs")
    if not isinstance(outputs, Mapping):
        raise UpscaleRequestError("upscale comfyui history carried no outputs")
    node = outputs.get("save_image")
    if not isinstance(node, Mapping):
        raise UpscaleRequestError("upscale comfyui history carried no save_image output")
    items = node.get("images")
    if not isinstance(items, list) or not items:
        raise UpscaleRequestError(
            "upscale comfyui save_image returned no image "
            "(expected outputs['save_image']['images'][0])"
        )
    first = items[0]
    if not isinstance(first, Mapping):
        raise UpscaleRequestError("upscale comfyui image output is not an object")
    filename = first.get("filename")
    if not isinstance(filename, str) or not filename.strip():
        raise UpscaleRequestError("upscale comfyui image output carried no filename")
    name_parts = _safe_relative_parts(filename, "image filename")
    if len(name_parts) != 1:
        raise UpscaleRequestError("upscale comfyui image filename must be a single file name")
    subfolder = first.get("subfolder")
    sub_parts = _safe_relative_parts(subfolder if isinstance(subfolder, str) else "",
                                     "image subfolder")
    return name_parts[0], "/".join(sub_parts)


def _comfy_source_path(filename: str, subfolder: str) -> pathlib.Path:
    """Resolve the read-only mount path for one output; reject escapes and missing files."""
    root = comfy_output_dir()
    parts = [part for part in subfolder.split("/") if part] + [filename]
    candidate = root.joinpath(*parts).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        raise UpscaleRequestError(
            "upscale comfyui output path escapes the /comfy-output mount"
        ) from None
    if not candidate.is_file():
        reported = f"{subfolder}/{filename}" if subfolder else filename
        raise UpscaleRequestError(
            f"upscale comfyui reported output {reported!r} under /comfy-output but it is not "
            "present (stale comfyui execution cache, a deleted output, or a missing read-only "
            "mount); retry the job - the next request submits a fresh filename prefix"
        )
    return candidate


def _output_extension(filename: str) -> str:
    """The copied file's extension: ComfyUI's SaveImage writes PNG; keep other real images."""
    suffix = pathlib.PurePosixPath(str(filename or "")).suffix.lower()
    return suffix if suffix in OUTPUT_EXTENSIONS else ".png"


# --------------------------------------------------------------------------- persistence
_SELECT_ASSET_SQL = """
select id, file, brand_id, prompt, width, height
  from asset
 where id = %s
"""

#: Idempotency key: the deterministic provenance prompt + the checkpoint that produced it.
_SELECT_EXISTING_SQL = """
select id, file, width, height
  from asset
 where prompt = %s and model = %s
 order by id desc
"""

#: The legacy table's columns (brand_id/width/height/steps are nullable); provenance fills the
#: rights metadata in the same transaction.
_INSERT_ASSET_SQL = """
insert into asset(brand_id, prompt, file, width, height, steps)
values (%s, %s, %s, %s, %s, %s)
returning id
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
        raise UpscaleRequestError("upscale asset insert returned no id")
    value = row.get("id") if isinstance(row, Mapping) else row[0]
    try:
        asset_id = int(value)
    except (TypeError, ValueError):
        raise UpscaleRequestError("upscale asset insert returned no usable id") from None
    if asset_id <= 0:
        raise UpscaleRequestError("upscale asset insert returned no usable id")
    return asset_id


def _source_asset(asset_id: int) -> dict:
    """Load the legacy asset row this upscale derives from (no workspace column exists)."""
    rows = query(WS, _SELECT_ASSET_SQL, (asset_id,))
    if not rows:
        raise UpscaleAssetError(f"asset {asset_id} not found")
    row = rows[0]
    file_name = _row_value(row, "file")
    if not isinstance(file_name, str) or not file_name.strip():
        raise UpscaleAssetError(f"asset {asset_id} has no file")
    return dict(row)


def _source_image(asset_id: int, row: Mapping[str, Any]) -> tuple[pathlib.Path, str, str]:
    """Resolve, sniff and size-check the source image; returns (path, extension, mime)."""
    file_name = _row_value(row, "file")
    path = _resolve_media(file_name)
    if path is None:
        raise UpscaleAssetError(
            f"asset {asset_id} file {file_name!r} is missing from the media directory"
        )
    extension, mime = _sniff_image(path, asset_id)
    return path, extension, mime


def _reused_asset(prompt: str, model: str, asset_id: int,
                  source_file: Any = None) -> dict | None:
    """An existing (file, asset row) pair for this source+model, or None (no network).

    The key is the deterministic provenance prompt (source asset) + model. The local destination
    name is deterministic too (``upscale_<asset_id>_4x.<ext>``); the per-request ComfyUI prefix
    plays no part here, so it may change freely without breaking idempotency.
    """
    rows = query(WS, _SELECT_EXISTING_SQL, (prompt, model))
    destination_prefix = f"upscale_{asset_id}_4x."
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
        width = _row_value(row, "width")
        height = _row_value(row, "height")
        if width is None or height is None:
            parsed_width, parsed_height = _image_size(path)
            width = width if width is not None else parsed_width
            height = height if height is not None else parsed_height
        log.info("upscale: reused %s for asset %s", name, asset_id)
        return {
            "asset_id": reused_id,
            "file": name,
            "width": width,
            "height": height,
            "seconds": 0.0,
            "model": model,
            "licence": LICENCE,
            "source_asset_id": asset_id,
            "source_file": source_file,
            "reused": True,
            "scale": SCALE,
            "url": f"/media/{name}",
        }
    return None


def _record_asset_row(source_row: Mapping[str, Any], filename: str,
                      width: int | None, height: int | None, model: str,
                      prompt: str) -> int:
    """Insert the derived asset row + its provenance in ONE transaction; return the asset id."""
    brand_id = _row_value(source_row, "brand_id")
    with tx(WS) as cur:
        cur.execute(_INSERT_ASSET_SQL, (brand_id, prompt, filename, width, height, None))
        new_id = _row_id(cur.fetchone())
        provenance.record_asset(
            cur,
            new_id,
            model=model,
            licence=LICENCE,
            source_url=None,
            prompt=prompt,
        )
    return new_id


# --------------------------------------------------------------------------- public API
def upscale_asset(asset_id: int, model_name: str | None = None,
                  force: bool = False) -> dict:
    """Upscale one existing image asset 4x through ComfyUI; return the new asset.

    ``asset_id`` names a row in the legacy ``asset`` table; its file must exist under MEDIA and
    be a real PNG/JPEG/WebP/BMP/TIFF/GIF. ``model_name`` defaults to ``UPSCALE_MODEL`` or
    :data:`DEFAULT_MODEL`, falling back to the first checkpoint ComfyUI reports when that file
    is not installed. ``force=True`` re-runs the GPU job even when an upscale already exists.

    Returned keys: ``{asset_id, file, width, height, seconds, model, licence,
    source_asset_id, source_file, reused, scale, url}``; ``seconds`` is the wall time of the
    GPU pass (0.0 on an idempotent reuse). Raises :class:`UpscaleUnavailable` when
    ``COMFY_URL`` is unset, :class:`UpscaleAssetError` (a ``ValueError``) when the source/model
    cannot be used, and :class:`UpscaleRequestError` when ComfyUI fails.
    """
    asset_value = _asset_id_value(asset_id)
    base = comfy_url()
    requested = _model_value(model_name) if model_name is not None else None
    source_row = _source_asset(asset_value)
    source_path, extension, mime = _source_image(asset_value, source_row)
    source_file = _row_value(source_row, "file")
    prompt = f"{PROMPT_PREFIX}{asset_value}"
    started = _clock()

    if not force:
        reused = _reused_asset(
            prompt, requested or configured_model(), asset_value, source_file
        )
        if reused is not None:
            return reused

    model = _select_model(requested, _installed_models(base))
    if not force and model != (requested or configured_model()):
        reused = _reused_asset(prompt, model, asset_value, source_file)
        if reused is not None:
            return reused

    upload_name = _upload_image(base, source_path, asset_value, extension, mime)
    workflow = build_workflow(upload_name, model, output_prefix(asset_value))
    with COMFY_LOCK:  # one GPU job at a time: submit + poll as a unit
        prompt_id = _submit(base, workflow)
        entry = _wait(base, prompt_id)
    output_name, output_subfolder = _comfy_image_output(entry)
    output_path = _comfy_source_path(output_name, output_subfolder)

    media = media_dir()
    try:
        media.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise UpscaleRequestError(
            f"upscale: cannot create the media directory ({type(error).__name__})"
        ) from None

    out_extension = _output_extension(output_name)
    filename = f"upscale_{asset_value}_4x{out_extension}"
    destination = media / filename
    existed = destination.exists()
    width: int | None = None
    height: int | None = None
    new_id = 0
    try:
        _copy_atomic(output_path, destination)
        width, height = _image_size(destination)
        new_id = _record_asset_row(
            source_row, filename, width, height, model, prompt
        )
    except BaseException:
        if not existed:
            _unlink(destination)
        raise

    seconds = round(_clock() - started, 1)
    log.info(
        "upscale: asset %s -> %s (%sx%s, 4x, %s s, model %s, new asset row %s)",
        asset_value, filename, width, height, seconds, model, new_id,
    )
    return {
        "asset_id": new_id,
        "file": filename,
        "width": width,
        "height": height,
        "seconds": seconds,
        "model": model,
        "licence": LICENCE,
        "source_asset_id": asset_value,
        "source_file": source_file,
        "reused": False,
        "scale": SCALE,
        "url": f"/media/{filename}",
    }


def describe() -> dict[str, Any]:
    """Configuration snapshot: a boolean, env *names* (never values) and the lane's limits."""
    configured = available()
    endpoint = None
    upload_endpoint = None
    output_dir = None
    notes = NOTE
    if configured:
        raw = _env(COMFY_URL_ENV).rstrip("/")
        if _is_http_url(raw, allow_userinfo=True):
            base = _safe_url(raw).rstrip("/")
            endpoint = f"{base}{PROMPT_PATH}"
            upload_endpoint = f"{base}{UPLOAD_PATH}"
        output_dir = str(comfy_output_dir())
    else:
        notes = f"ComfyUI lane not configured; set {COMFY_URL_ENV} to the ComfyUI base URL"
    return {
        "provider": "real-esrgan",
        "job": "upscale",
        "configured": configured,
        "env_required": [COMFY_URL_ENV],
        "optional_env": [MODEL_ENV, COMFY_OUTPUT_DIR_ENV, "MEDIA_DIR"],
        "licence": LICENCE,
        "model": configured_model(),
        "default_model": DEFAULT_MODEL,
        "scale": SCALE,
        "output_prefix": OUTPUT_PREFIX,
        "poll_deadline": COMFY_POLL_DEADLINE,
        "request_timeout": COMFY_REQUEST_TIMEOUT,
        "max_image_bytes": MAX_IMAGE_BYTES,
        "max_output_bytes": MAX_OUTPUT_BYTES,
        "endpoint": endpoint,
        "upload_endpoint": upload_endpoint,
        "output_dir": output_dir,
        "notes": notes,
    }


__all__ = [
    "COMFY_URL_ENV",
    "COMFY_OUTPUT_DIR_ENV",
    "MODEL_ENV",
    "UPLOAD_PATH",
    "PROMPT_PATH",
    "HISTORY_PATH",
    "OBJECT_INFO_PATH",
    "DEFAULT_MODEL",
    "SCALE",
    "LICENCE",
    "PROMPT_PREFIX",
    "OUTPUT_SUBFOLDER",
    "OUTPUT_PREFIX",
    "COMFY_CLIENT_ID",
    "COMFY_REQUEST_TIMEOUT",
    "COMFY_POLL_DEADLINE",
    "COMFY_POLL_INTERVAL",
    "COMFY_BODY_LIMIT",
    "MAX_IMAGE_BYTES",
    "MAX_OUTPUT_BYTES",
    "MODEL_EXTENSIONS",
    "IMAGE_EXTENSIONS",
    "COMFY_LOCK",
    "COMFY_WORKFLOW",
    "NOTE",
    "UpscaleError",
    "UpscaleUnavailable",
    "UpscaleRequestError",
    "UpscaleAssetError",
    "available",
    "comfy_url",
    "configured_model",
    "media_dir",
    "comfy_output_dir",
    "build_workflow",
    "output_prefix",
    "upscale_asset",
    "describe",
]
