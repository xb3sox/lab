"""Cloud motion adapter (text-to-video / image-to-video) for CreatorOS Lite -- PROVISIONAL.

Two paid API lanes are wired here, both **never called live from this host** (no
``KIE_API_KEY`` and no ``WAVESPEED_API_KEY`` exist in the lab):

* ``kling_kie`` -- kie.ai's Kling 3.0 (``model: "kling-3.0/video"``, one endpoint for both
  text-to-video and image-to-video), shape read from the public OpenAPI document;
* ``seedance_wavespeed`` -- WaveSpeedAI's Seedance 2.5 (separate
  ``bytedance/seedance-2.5/text-to-video`` and ``.../image-to-video`` prediction endpoints),
  shape read from the public model docs.

Everything below is transcribed from docs and exercised only against faked responses. It is
wiring plus an honest label, not a verified integration; see ``docs/APP-MOTION.md`` for the
documented endpoints/fields/status vocabularies and the first-call procedure.

Flow of :func:`generate`::

    text-to-video : prompt ------------------------------------+
    image-to-video: image asset (validated under MEDIA) --+    |
                    explicit public image_url ------------+    |
                                                               v
        --POST kie /api/v1/jobs/createTask  {model, input{sound,duration,mode,multi_shots,...}}
          or WaveSpeed /api/v3/bytedance/seedance-2.5/{text|image}-to-video {...}--> task id
        --GET  kie /api/v1/jobs/recordInfo?taskId=...   (or
               WaveSpeed /api/v3/predictions/<id>/result) every 5 s up to a 900 s deadline
        --GET  the completed task's result URL (no API key sent)--> bytes
        --write atomically to MEDIA/motion_<provider>_<request hash>.<ext>
        --one transaction--> asset row + provenance (licence=lab-owned) + usage_entry
               (kind=other, unit=second, quantity=requested seconds, reserved_minor=estimate,
                settled_minor=0, provider=<id>, model)

The hard constraint this lane exists to document (the lab is Tailscale-only):

* **neither provider accepts base64/data-URI input in the model call.** kie's Kling 3.0
  ``input.image_urls`` is an array of ``format: uri`` strings; WaveSpeed's Seedance 2.5
  ``image`` is a URL and its base64 option (``enable_base64_output``) applies to outputs only.
  Both platforms do have a documented file-upload API that turns local bytes into a URL, but
  wiring a second unverified surface is out of scope for this provisional round, so the API
  passes an explicit, caller-supplied public ``image_url`` and **refuses** a local-only asset
  with a clear error instead of inventing a URL or leaking a local path;
* **text-to-video works from the prompt alone** on both providers.

Rules kept on purpose (same as the sibling ``lipsync.py`` / ``upscale.py``):

* fail closed: no key means :class:`MotionUnavailable` before any database or network call;
  the key travels only in the ``Authorization`` header to the configured API host -- never to
  the result/download host, never in a message or a log line;
* no import-time work: nothing here connects, resolves or reads a file until ``generate``;
* bounded timeouts and no blind retry: one submit, one download, and a poll loop bounded by
  :data:`POLL_DEADLINE`; the remote task is never resubmitted, so one call costs at most one
  generation;
* no redirect may leave the host a request was sent to: a foreign redirect is refused before
  the body is read, on API calls and on the download alike;
* idempotent on a sha256 of the canonical request (provider + model + prompt + image input +
  seconds + resolution) unless ``force=True``; the destination name embeds the same hash, so
  an existing row + file is returned without touching the network;
* every URL must be http(s) without embedded credentials, every SQL statement is
  parameterized, there is no DDL, and no secret is ever printed. A local still is read only
  to validate magic bytes/size; its bytes are never sent anywhere;
* the provider registry (``providers.py``) is not imported; its entries are mirrored here, and
  the four ids this module knows are ``kling_kie`` / ``seedance_wavespeed`` / ``fal_video`` /
  ``replicate_video`` (the last two are text-to-video only, model id from env).

Not a job handler: one call can legitimately poll for up to 900 s, longer than ``jobs.py``'s
300 s watchdog, so this lane is a route call (FastAPI runs ``def`` routes in a worker thread),
not a ``jobs`` kind.

Tests replace ``urllib.request.urlopen``, the clock/sleep hooks and the DB helpers; no
network, no provider account, no Postgres.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import logging
import math
import os
import pathlib
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any

import provenance
from db import WS, query, tx

# --------------------------------------------------------------------------- providers
#: Default provider id (``describe()``'s default; ``generate`` takes it explicitly).
DEFAULT_PROVIDER = "kling_kie"

#: kie.ai Kling 3.0 -- documented at https://docs.kie.ai/market/kling/kling-3-0
KIE_API_KEY_ENV = "KIE_API_KEY"
KIE_API_URL_ENV = "KIE_API_URL"
KIE_DEFAULT_API_URL = "https://api.kie.ai"
KIE_SUBMIT_PATH = "/api/v1/jobs/createTask"
KIE_POLL_PATH = "/api/v1/jobs/recordInfo"
KLING_MODEL = "kling-3.0/video"
#: Kling exposes resolution through ``mode``; this is the only mapping we assume.
KLING_MODES: dict[str, str] = {"720p": "std", "1080p": "pro", "4k": "4K"}
#: Kling needs ``aspect_ratio`` for text-to-video; the interface has no knob, so 16:9.
KLING_TEXT_ASPECT_RATIO = "16:9"

#: WaveSpeedAI Seedance 2.5 -- documented at https://wavespeed.ai/docs/docs-api/bytedance/seedance-2.5/
WAVESPEED_API_KEY_ENV = "WAVESPEED_API_KEY"
WAVESPEED_API_URL_ENV = "WAVESPEED_API_URL"
WAVESPEED_DEFAULT_API_URL = "https://api.wavespeed.ai/api/v3"
WAVESPEED_T2V_PATH = "/bytedance/seedance-2.5/text-to-video"
WAVESPEED_I2V_PATH = "/bytedance/seedance-2.5/image-to-video"
WAVESPEED_RESULT_PATH = "/predictions/{task_id}/result"
SEEDANCE_MODEL = "bytedance/seedance-2.5"
SEEDANCE_T2V_MODEL = "bytedance/seedance-2.5/text-to-video"
SEEDANCE_I2V_MODEL = "bytedance/seedance-2.5/image-to-video"

#: fal.ai queue API -- documented at https://docs.fal.ai/model-apis/model-endpoints/queue
#: The model id is part of every URL, so the same id is used for submit, status and result.
FAL_API_KEY_ENV = "FAL_KEY"
FAL_API_URL_ENV = "FAL_API_URL"
FAL_DEFAULT_API_URL = "https://queue.fal.run"
FAL_MODEL_ENV = "FAL_MODEL"
FAL_DEFAULT_MODEL = "fal-ai/kling-video/v2.5-turbo/pro/text-to-video"
FAL_STATUS_SUFFIX = "/requests/{task_id}/status"
FAL_RESULT_SUFFIX = "/requests/{task_id}"

#: Replicate HTTP API -- documented at https://replicate.com/docs/reference/http
REPLICATE_API_KEY_ENV = "REPLICATE_API_TOKEN"
REPLICATE_API_URL_ENV = "REPLICATE_API_URL"
REPLICATE_DEFAULT_API_URL = "https://api.replicate.com/v1"
REPLICATE_MODEL_ENV = "REPLICATE_MODEL"
REPLICATE_DEFAULT_MODEL = "google/veo-3-fast"
#: Official models are called as ``/models/{owner}/{name}/predictions`` (no version pin needed).
REPLICATE_MODELS_PREFIX = "/models/"
REPLICATE_MODEL_SUFFIX = "/predictions"
REPLICATE_POLL_PATH = "/predictions/{task_id}"

#: Per-provider cost estimates in **minor units per output second** (USD cents). List prices
#: from the provider docs; kie numbers are ``credits/s`` converted by the published $ rate
#: (``$0.0755`` for 15.1 credits/s), WaveSpeed's from the Seedance 2.5 resolution table.
FAL_COST_MINOR_PER_SECOND = {"720p": 9.5, "1080p": 12.0, "4k": 40.0}
REPLICATE_COST_MINOR_PER_SECOND = {"720p": 10.0, "1080p": 15.0, "4k": 45.0}

KIE_COST_MINOR_PER_SECOND = {"720p": 7.55, "1080p": 10.1, "4k": 37.75}
WAVESPEED_COST_MINOR_PER_SECOND = {"480p": 18.0, "720p": 36.0, "1080p": 90.0, "4k": 180.0}

#: The registry of lanes this module knows. ``supports.image_base64`` is False for both: the
#: model calls take URLs, and no data-URI/base64 image input is documented.
PROVIDERS: dict[str, dict[str, Any]] = {
    "kling_kie": {
        "provider": "kling_kie",
        "label": "kie.ai Kling 3.0",
        "job": "motion",
        "kind": "api",
        "model": KLING_MODEL,
        "api_key_env": KIE_API_KEY_ENV,
        "api_url_env": KIE_API_URL_ENV,
        "default_api_url": KIE_DEFAULT_API_URL,
        "submit_path": KIE_SUBMIT_PATH,
        "poll_path": KIE_POLL_PATH,
        "supports": {"text_to_video": True, "image_to_video": True, "image_base64": False},
        "resolutions": ("720p", "1080p", "4k"),
        "seconds_range": (3, 15),
        "cost_minor_per_second": KIE_COST_MINOR_PER_SECOND,
        "cost_hint": "$0.0755/s at 720p std / $0.101/s at 1080p pro / $0.3775/s at 4K, "
                     "without sound (list price; estimate only)",
        "notes": (
            "PROVISIONAL: kie.ai Kling 3.0 shape from https://docs.kie.ai/market/kling/kling-3-0 "
            "and no KIE_API_KEY exists in this lab, so the lane has never been called live. "
            "image-to-video requires an explicit public image_url (image_urls is URL-only, no "
            "base64); text-to-video works from the prompt alone. Sent with sound=false and "
            "multi_shots=false; text-to-video defaults to 16:9."
        ),
    },
    "seedance_wavespeed": {
        "provider": "seedance_wavespeed",
        "label": "WaveSpeedAI Seedance 2.5",
        "job": "motion",
        "kind": "api",
        "model": SEEDANCE_MODEL,
        "api_key_env": WAVESPEED_API_KEY_ENV,
        "api_url_env": WAVESPEED_API_URL_ENV,
        "default_api_url": WAVESPEED_DEFAULT_API_URL,
        "submit_path": WAVESPEED_T2V_PATH,  # image-to-video uses WAVESPEED_I2V_PATH
        "poll_path": WAVESPEED_RESULT_PATH,
        "supports": {"text_to_video": True, "image_to_video": True, "image_base64": False},
        "resolutions": ("480p", "720p", "1080p", "4k"),
        "seconds_range": (4, 30),
        "cost_minor_per_second": WAVESPEED_COST_MINOR_PER_SECOND,
        "cost_hint": "$0.18/s at 480p, $0.36/s at 720p, $0.90/s at 1080p, $1.80/s at 4k "
                     "(list price; estimate only)",
        "notes": (
            "PROVISIONAL: WaveSpeedAI Seedance 2.5 shape from "
            "https://wavespeed.ai/docs/docs-api/bytedance/seedance-2.5/image-to-video and no "
            "WAVESPEED_API_KEY exists in this lab, so the lane has never been called live. "
            "image-to-video requires an explicit public image_url (the model's image field is "
            "a URL; base64 exists only for outputs); text-to-video works from the prompt "
            "alone. Sent with generate_audio=false."
        ),
    },
    "fal_video": {
        "provider": "fal_video",
        "label": "fal.ai queue (text-to-video)",
        "job": "motion",
        "kind": "api",
        "model": FAL_DEFAULT_MODEL,
        "api_key_env": FAL_API_KEY_ENV,
        "api_url_env": FAL_API_URL_ENV,
        "default_api_url": FAL_DEFAULT_API_URL,
        "api_model_env": FAL_MODEL_ENV,
        "submit_path": "",  # built per request: /<model-id>
        "poll_path": FAL_STATUS_SUFFIX,
        "auth_scheme": "key",     # fal sends `Authorization: Key <FAL_KEY>`
        "envelope": "flat",       # no {code,data} wrapper
        "supports": {"text_to_video": True, "image_to_video": False, "image_base64": False},
        "resolutions": ("720p", "1080p", "4k"),
        "seconds_range": (4, 10),
        "cost_minor_per_second": FAL_COST_MINOR_PER_SECOND,
        "cost_hint": "~$0.095/s at 720p, $0.12/s at 1080p (list price; per-model price varies)",
        "notes": (
            "PROVISIONAL: fal queue API shape from https://docs.fal.ai/model-apis/model-endpoints/queue. "
            "Model id is part of every URL and the input object is model-specific, so FAL_MODEL "
            f"(default {FAL_DEFAULT_MODEL}) must match a model that accepts prompt/duration/"
            "aspect_ratio. Text-to-video only: no base64 or start-image input is assumed."
        ),
    },
    "replicate_video": {
        "provider": "replicate_video",
        "label": "Replicate (text-to-video)",
        "job": "motion",
        "kind": "api",
        "model": REPLICATE_DEFAULT_MODEL,
        "api_key_env": REPLICATE_API_KEY_ENV,
        "api_url_env": REPLICATE_API_URL_ENV,
        "default_api_url": REPLICATE_DEFAULT_API_URL,
        "api_model_env": REPLICATE_MODEL_ENV,
        "submit_path": "",  # built per request: /models/<owner>/<name>/predictions
        "poll_path": REPLICATE_POLL_PATH,
        "auth_scheme": "bearer",
        "envelope": "flat",
        "supports": {"text_to_video": True, "image_to_video": False, "image_base64": False},
        "resolutions": ("720p", "1080p", "4k"),
        "seconds_range": (4, 10),
        "cost_minor_per_second": REPLICATE_COST_MINOR_PER_SECOND,
        "cost_hint": "~$0.10/s at 720p, $0.15/s at 1080p (list price; per-model price varies)",
        "notes": (
            "PROVISIONAL: Replicate HTTP API shape from https://replicate.com/docs/reference/http "
            "(official model -> /models/{owner}/{name}/predictions, then /predictions/{id}). "
            f"REPLICATE_MODEL (default {REPLICATE_DEFAULT_MODEL}) must be an official model that "
            "accepts prompt/duration/aspect_ratio. Text-to-video only."
        ),
    },
}

#: Destination file prefix: ``motion_<provider>_<request hash>.<ext>`` in MEDIA.
OUTPUT_PREFIX = "motion"
#: Deterministic provenance prompt when the caller supplies an image asset but no prompt.
PROMPT_TEMPLATE = "motion of asset {image}"
#: Every motion output is lab-owned (the provider's terms govern commercial use).
LICENCE = "lab-owned"
#: ``usage_entry`` vocabulary (see ``creator_schema.py``): a video second is ``second``.
USAGE_KIND = "other"
USAGE_UNIT = "second"
#: Billed-quantity note: the number in the ledger is an estimate, never a settlement.
COST_NOTE = (
    "estimate only: provider list price rounded up to whole cents, recorded as "
    "usage_entry.reserved_minor with settled_minor=0"
)

#: Defaults for the public interface.
DEFAULT_SECONDS = 5
DEFAULT_RESOLUTION = "720p"

#: HTTP timeouts: short metadata calls, a large-download budget, and the poll deadline.
REQUEST_TIMEOUT = 120.0
DOWNLOAD_TIMEOUT = 300.0
POLL_DEADLINE = 900.0
POLL_INTERVAL = 5.0
#: Metadata bodies are small; refuse anything absurd (never trusts Content-Length).
BODY_LIMIT = 2 * 1024 * 1024
#: Source cap for a still that only has to be *validated* locally (never uploaded).
MAX_IMAGE_BYTES = 25 * 1024 * 1024
#: Output cap for the downloaded video (a 1080p short is far below this).
MAX_OUTPUT_BYTES = 256 * 1024 * 1024
#: Size of one read/copy chunk.
READ_CHUNK = 64 * 1024
#: Longest accepted ``image_url`` (defensive; real CDN URLs are far shorter).
MAX_IMAGE_URL_CHARS = 2048

#: Sniffed still types. The row's file name is not trusted; the magic bytes decide.
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
#: Video extensions accepted for the downloaded result (content type first, URL suffix second).
VIDEO_EXTENSIONS = (".mp4", ".webm", ".mov", ".mkv")

USER_AGENT = "creatoros-lite/1.0"

#: kie task states (closed vocabulary: waiting/queuing/generating/success/fail).
_KIE_COMPLETE_STATES = frozenset({"success", "succeeded", "complete", "completed"})
_KIE_ERROR_STATES = frozenset({"fail", "failed", "failure", "error", "cancelled", "canceled"})
_KIE_PENDING_STATES = frozenset({"waiting", "queuing", "queueing", "generating", "processing"})
#: Wavespeed task statuses: created/processing/completed + failure terminal states. The docs
#: say "any other status: keep polling", so unknown values are pending here (unlike kie).
_WAVESPEED_COMPLETE_STATUSES = frozenset({"completed", "complete", "succeeded", "success"})
_WAVESPEED_ERROR_STATUSES = frozenset(
    {"failed", "failure", "error", "cancelled", "canceled", "timeout", "deleted"}
)
#: fal queue statuses: IN_QUEUE / IN_PROGRESS / COMPLETED (documented), plus FAILED defensively.
_FAL_COMPLETE_STATUSES = frozenset({"completed", "complete", "succeeded", "success"})
_FAL_ERROR_STATUSES = frozenset({"failed", "failure", "error", "cancelled", "canceled"})
_FAL_PENDING_STATUSES = frozenset({"in_queue", "in_progress", "queued", "queueing", "pending",
                                   "starting", "processing", "running"})
#: Replicate prediction statuses: starting / processing / succeeded / failed / canceled.
_REPLICATE_COMPLETE_STATUSES = frozenset({"succeeded", "success", "completed", "complete"})
_REPLICATE_ERROR_STATUSES = frozenset({"failed", "failure", "error", "canceled", "cancelled"})
_REPLICATE_PENDING_STATUSES = frozenset({"starting", "processing", "queued", "pending", "running"})

#: The honest label every surface repeats: this integration is not verified.
PROVISIONAL = True
NOTE = (
    "Cloud motion API shape documented from the official docs; none of KIE_API_KEY, "
    "WAVESPEED_API_KEY, FAL_KEY or REPLICATE_API_TOKEN exists in this lab, so the first live "
    "call must be verified before trusting the lane"
)

# Self-contained logger (uvicorn configures uvicorn.* only), same as lipsync/upscale/music.
log = logging.getLogger("motion")
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s motion: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False

#: Injectable clock/sleep so tests never wait on a real poll interval.
_clock = time.monotonic
_sleep = time.sleep


# --------------------------------------------------------------------------- errors
class MotionError(Exception):
    """Base class for every motion-lane failure (typed, safe to catch at a route)."""


class MotionUnavailable(MotionError):
    """The selected motion lane is not configured in this process.

    ``env_names`` holds the environment variable names that would enable the lane (never a
    value).
    """

    def __init__(self, env_names: list[str] | tuple[str, ...] = ()):
        self.env_names = (env_names,) if isinstance(env_names, str) else tuple(env_names)
        names = ", ".join(self.env_names) or KIE_API_KEY_ENV
        super().__init__(f"motion generation is not configured; set {names}")


class MotionRequestError(MotionError):
    """The provider request failed (network, HTTP, envelope, shape, redirect, size, bad URL)."""


class MotionAssetError(MotionError, ValueError):
    """A requested input cannot be used (a caller/state problem).

    Also a ``ValueError`` so a route can map it to 400 without a special case, while a typed
    catch (``except MotionAssetError``) stays available for callers that want the reason.
    """


# --------------------------------------------------------------------------- env / media
def _env(name: str) -> str:
    """Value of an env var, stripped; blank/missing is the empty string (never logged)."""
    return str(os.environ.get(name) or "").strip()


def media_dir() -> pathlib.Path:
    """MEDIA root: ``MEDIA_DIR`` (what main.py/compose set), then ``MEDIA``, then /media."""
    raw = os.environ.get("MEDIA_DIR") or os.environ.get("MEDIA") or "/media"
    return pathlib.Path(str(raw).strip() or "/media")


def _config(provider: str) -> dict[str, Any]:
    """The config dict for a known provider id (ValueError otherwise)."""
    cfg = PROVIDERS.get(provider) if isinstance(provider, str) else None
    if cfg is None:
        known = ", ".join(sorted(PROVIDERS))
        raise ValueError(f"unknown motion provider {provider!r}; known: {known}")
    return cfg


def available(provider: str = DEFAULT_PROVIDER) -> bool:
    """True when that lane is configured in this process (its API key env is non-blank)."""
    return bool(_env(_config(provider)["api_key_env"]))


def api_key(provider: str = DEFAULT_PROVIDER) -> str:
    """The provider API key (for the Authorization header only); fails closed when unset."""
    cfg = _config(provider)
    key = _env(cfg["api_key_env"])
    if not key:
        raise MotionUnavailable([cfg["api_key_env"]])
    return key


def api_url(provider: str = DEFAULT_PROVIDER) -> str:
    """Base URL of the provider API (no trailing slash).

    The provider URL env unset/blank falls back to its documented default; a value that is not
    an http(s) URL without embedded credentials is refused (the value itself is not shown).
    """
    cfg = _config(provider)
    raw = _env(cfg["api_url_env"]) or cfg["default_api_url"]
    base = raw.rstrip("/")
    if not _is_http_url(base):
        raise MotionRequestError(f"{cfg['api_url_env']} must be an http(s) URL (value not shown)")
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
    """Collapse to one line, strip any provider key if echoed, and drop URL query strings."""
    value = str(text or "")
    for cfg in PROVIDERS.values():
        key = _env(cfg["api_key_env"])
        if key:
            value = value.replace(key, "***")
    scrubbed = _URL_RE.sub(lambda match: _safe_url(match.group(0)), value)
    return " ".join(scrubbed.split())


def _failure_text(provider: str, what: str, error: BaseException) -> str:
    """The only place a transport failure becomes text (single line, URL- and key-safe)."""
    if isinstance(error, urllib.error.HTTPError):
        code = int(getattr(error, "code", 0) or 0)
        detail = _scrub(str(getattr(error, "reason", "") or ""))
        suffix = f" ({detail})" if detail else ""
        return f"motion {provider} {what} failed with HTTP {code}{suffix}"
    if isinstance(error, urllib.error.URLError):
        reason = getattr(error, "reason", None)
        kind = type(reason).__name__ if reason is not None else "URLError"
        detail = _scrub(str(reason or ""))[:160]
        suffix = f": {detail}" if detail else ""
        return f"motion {provider} {what} failed ({kind}){suffix}"
    detail = _scrub(str(error))[:160]
    suffix = f": {detail}" if detail else ""
    return f"motion {provider} {what} failed ({type(error).__name__}){suffix}"


# --------------------------------------------------------------------------- validation
def _provider_value(provider: Any) -> str:
    """A known provider id (ValueError for anything else; the registry is fixed)."""
    if not isinstance(provider, str) or not provider.strip():
        known = ", ".join(sorted(PROVIDERS))
        raise ValueError(f"unknown motion provider {provider!r}; known: {known}")
    value = provider.strip()
    if value not in PROVIDERS:
        known = ", ".join(sorted(PROVIDERS))
        raise ValueError(f"unknown motion provider {value!r}; known: {known}")
    return value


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


def _seconds_value(provider: str, seconds: Any) -> int:
    """Requested output seconds: int or digits-only string inside the provider's range."""
    if isinstance(seconds, bool):
        raise ValueError("seconds must be an integer number of seconds")
    if isinstance(seconds, int):
        value = seconds
    elif isinstance(seconds, str) and seconds.strip().isdigit():
        value = int(seconds.strip())
    else:
        raise ValueError("seconds must be an integer number of seconds")
    low, high = _config(provider)["seconds_range"]
    if not low <= value <= high:
        raise ValueError(f"seconds must be between {low} and {high} for {provider}")
    return value


_RESOLUTION_ALIASES = {"2160p": "4k", "uhd": "4k", "fullhd": "1080p", "hd": "720p"}


def _resolution_value(provider: str, resolution: Any) -> str:
    """Canonical resolution for a provider (720p / 1080p / 4k, plus 480p for WaveSpeed)."""
    if not isinstance(resolution, str) or not resolution.strip():
        raise ValueError("resolution must be a non-empty string")
    value = resolution.strip().lower()
    value = _RESOLUTION_ALIASES.get(value, value)
    allowed = _config(provider)["resolutions"]
    if value not in allowed:
        names = ", ".join(allowed)
        raise ValueError(f"resolution must be one of: {names} for {provider}")
    return value


def _prompt_value(prompt: Any) -> str | None:
    """A prompt string (stripped, capped at Kling's 2,500-character documented limit)."""
    if prompt is None:
        return None
    if not isinstance(prompt, str):
        raise ValueError("prompt must be a string")
    value = prompt.strip()
    if not value:
        return None
    if len(value) > 2500:
        raise ValueError("prompt must be at most 2500 characters")
    return value


def _image_url_value(image_url: Any) -> str | None:
    """An explicit public http(s) URL, or None; never echoes the value in an error."""
    if image_url is None:
        return None
    if not isinstance(image_url, str) or not image_url.strip():
        raise ValueError("image_url must be an http(s) URL or None")
    value = image_url.strip()
    if len(value) > MAX_IMAGE_URL_CHARS:
        raise ValueError("image_url is too long")
    if not _is_http_url(value):
        raise ValueError("image_url must be an http(s) URL without embedded credentials")
    return value


def _request_prompt(prompt: str | None, image_asset_id: int | None,
                    image_url: str | None) -> str:
    """The deterministic prompt: the caller's text, or ``motion of asset <id>``.

    Text-to-video needs a prompt. Image-to-video with an asset id can fall back to the
    deterministic provenance prompt; an image URL with neither a prompt nor an asset id cannot
    (inventing a description would be a lie in the provenance row).
    """
    if isinstance(prompt, str) and prompt.strip():
        return prompt.strip()
    if image_asset_id is not None:
        return PROMPT_TEMPLATE.format(image=image_asset_id)
    if image_url:
        raise MotionAssetError(
            "prompt is required when image_url is used without image_asset_id"
        )
    raise MotionAssetError(
        "motion needs a prompt (text-to-video) or an image_asset_id plus a public image_url "
        "(image-to-video)"
    )


def _require_public_image(cfg: Mapping[str, Any], image_asset_id: int | None,
                          image_url: str | None) -> None:
    """Refuse a local-only still: these APIs fetch images, and neither takes base64 input."""
    if image_asset_id is None or image_url is not None:
        return
    if cfg["supports"]["image_base64"]:  # pragma: no cover - no provider does this
        return
    raise MotionAssetError(
        f"image-to-video via {cfg['provider']} needs an explicit public image_url: "
        f"{cfg['provider']} fetches the image itself and does not accept base64/data-URI "
        f"input, and this lab is Tailscale-only, so local asset {image_asset_id} is not "
        f"reachable. Host the still at a public http(s) URL and pass image_url=...; no public "
        f"URL is invented for a local file (the provider file-upload APIs are not wired in "
        f"this PROVISIONAL lane)."
    )


def _request_hash(provider: str, model: str, prompt: str, image_asset_id: int | None,
                  image_url: str | None, seconds: int, resolution: str) -> str:
    """sha256 of the canonical request; also the stable suffix of the output file name."""
    material = {
        "provider": provider,
        "model": model,
        "prompt": " ".join(prompt.split()),
        "image_asset_id": image_asset_id,
        "image_url": image_url or "",
        "seconds": int(seconds),
        "resolution": resolution,
    }
    canonical = json.dumps(material, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _estimate_minor(cfg: Mapping[str, Any], seconds: int, resolution: str) -> int:
    """Integer minor-unit estimate from the documented rate, rounded up (never a claim)."""
    rate = cfg["cost_minor_per_second"][resolution]
    return int(math.ceil(float(seconds) * float(rate)))


def _model_for(cfg: Mapping[str, Any], mode: str) -> str:
    """The provider model id that will actually be called (provenance + idempotency key)."""
    if cfg["provider"] == "seedance_wavespeed":
        return SEEDANCE_I2V_MODEL if mode == "image_to_video" else SEEDANCE_T2V_MODEL
    return _model_id(cfg)


def _model_id(cfg: Mapping[str, Any]) -> str:
    """Model id for lanes whose model is deploy-time config (fal, Replicate).

    The env override exists because both providers version their models by name in the URL:
    a hard-coded id goes stale, while an override keeps the lane usable without a code change.
    """
    model_env = cfg.get("api_model_env")
    override = _env(str(model_env)) if model_env else ""
    return override or str(cfg["model"])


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


def _image_type(head: bytes) -> tuple[str, str] | None:
    """``(extension, mime)`` for PNG/JPEG/WebP magic bytes, else None."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png", "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg", "image/jpeg"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp", "image/webp"
    return None


def _sniff_image(path: pathlib.Path, asset_id: int) -> tuple[str, str]:
    """Read a still's header and size, refusing the wrong type/empty/oversized file.

    This is a local sanity check only: the bytes are never sent to the provider (the provider
    fetches the caller-supplied public ``image_url`` instead).
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(16)
        size = path.stat().st_size
    except OSError as error:
        raise MotionAssetError(
            f"image asset {asset_id} file cannot be read ({type(error).__name__})"
        ) from None
    if size <= 0:
        raise MotionAssetError(f"image asset {asset_id} file is empty")
    if size > MAX_IMAGE_BYTES:
        raise MotionAssetError(
            f"image asset {asset_id} file is {size} bytes; the cap is {MAX_IMAGE_BYTES}"
        )
    detected = _image_type(head)
    if detected is None:
        raise MotionAssetError(
            f"image asset {asset_id} file is not a supported image (PNG/JPEG/WebP)"
        )
    return detected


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


def _check_redirect(provider: str, request_url: str, what: str) -> Any:
    """Return a validator for ``response.geturl()`` that refuses a foreign-host redirect."""
    expected = urllib.parse.urlsplit(request_url).hostname

    def check(response: Any) -> None:
        final = _response_url(response, request_url)
        actual = urllib.parse.urlsplit(final).hostname
        if expected and actual and actual.lower() != expected.lower():
            raise MotionRequestError(
                f"motion {provider} {what} redirected off the provider host "
                f"({_safe_url(request_url)} -> {_safe_url(final)})"
            )

    return check


def _urlopen(request: urllib.request.Request, *, provider: str, timeout: float,
             what: str) -> Any:
    """One request; every transport failure and foreign redirect becomes a typed error."""
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        raise MotionRequestError(_failure_text(provider, what, error)) from None
    except urllib.error.URLError as error:
        raise MotionRequestError(_failure_text(provider, what, error)) from None
    except TimeoutError:
        raise MotionRequestError(
            f"motion {provider} {what} timed out after {timeout:g}s"
        ) from None
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise MotionRequestError(_failure_text(provider, what, error)) from None
    _check_redirect(provider, getattr(request, "full_url", ""), what)(response)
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


def _require_success(provider: str, response: Any, what: str) -> None:
    status = _status(response)
    if status is not None and not 200 <= status < 300:
        raise MotionRequestError(f"motion {provider} {what} failed with HTTP {status}")


def _read_bounded(provider: str, response: Any, limit: int, what: str) -> bytes:
    """Read a body, refusing anything over ``limit`` bytes (never trusts Content-Length)."""
    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            chunk = response.read(READ_CHUNK)
            if not chunk:
                break
            if not isinstance(chunk, (bytes, bytearray)):
                raise MotionRequestError(
                    f"motion {provider} {what} returned a non-binary body"
                )
            total += len(chunk)
            if total > limit:
                raise MotionRequestError(
                    f"motion {provider} {what} exceeds the {limit} byte cap"
                )
            chunks.append(bytes(chunk))
    except MotionRequestError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise MotionRequestError(_failure_text(provider, what, error)) from None
    return b"".join(chunks)


def _json_body(provider: str, raw: bytes, what: str) -> Any:
    """Decode a JSON response body or raise a typed error (never a bare JSON traceback)."""
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise MotionRequestError(
            f"motion {provider} {what} returned a non-JSON response"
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


def _api_request(cfg: Mapping[str, Any], base: str, path_or_url: str, *, data: bytes | None,
                 method: str, what: str, content_type: str | None = None,
                 timeout: float = REQUEST_TIMEOUT) -> Any:
    """One request to the API: the key travels only in the header, to the API host only."""
    provider = cfg["provider"]
    url = path_or_url if path_or_url.startswith(("http://", "https://")) else f"{base}{path_or_url}"
    headers = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        # fal uses `Key <secret>`, every other lane `Bearer <secret>`; the value stays in this
        # header and is never logged.
        "Authorization": f"{('Key' if str(cfg.get('auth_scheme') or 'bearer') == 'key' else 'Bearer')} {api_key(provider)}",
    }
    if content_type:
        headers["Content-Type"] = content_type
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    return _urlopen(request, provider=provider, timeout=timeout, what=what)


def _post_json(cfg: Mapping[str, Any], base: str, path: str, payload: Mapping[str, Any],
               what: str) -> Any:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with _api_request(
        cfg, base, path, data=body, method="POST", what=what, content_type="application/json"
    ) as response:
        _require_success(cfg["provider"], response, what)
        return _json_body(
            cfg["provider"], _read_bounded(cfg["provider"], response, BODY_LIMIT, what), what
        )


def _get_json(cfg: Mapping[str, Any], base: str, path: str, what: str) -> Any:
    with _api_request(cfg, base, path, data=None, method="GET", what=what) as response:
        _require_success(cfg["provider"], response, what)
        return _json_body(
            cfg["provider"], _read_bounded(cfg["provider"], response, BODY_LIMIT, what), what
        )


# --------------------------------------------------------------------------- envelopes
def _response_code(payload: Mapping[str, Any]) -> int | None:
    """The provider's body-level status code as an int (``None`` when missing/unreadable)."""
    value = payload.get("code")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _error_detail(payload: Mapping[str, Any]) -> str:
    """One-line, scrubbed, capped failure reason from a payload (may be empty)."""
    for key in ("failMsg", "fail_msg", "error", "error_message", "message", "msg",
                "failure_reason", "detail"):
        value = payload.get(key)
        if isinstance(value, Mapping):
            value = value.get("message") or value.get("detail") or value.get("msg")
        if isinstance(value, str) and value.strip():
            return _scrub(value)[:200]
    return ""


def _envelope(cfg: Mapping[str, Any], payload: Any, what: str) -> dict[str, Any]:
    """Validate the documented response envelope and return its ``data`` object.

    Both providers report success with ``{"code": 200, "message"/"msg": ..., "data": {...}}``;
    kie returns HTTP 200 even for failures, so the body-level code is the real status.
    """
    provider = cfg["provider"]
    if not isinstance(payload, Mapping):
        raise MotionRequestError(f"motion {provider} {what} returned an unexpected response")
    if str(cfg.get("envelope") or "code-data") == "flat":
        # fal and Replicate answer with the object itself, no {code,data} wrapper; HTTP status is
        # the real verdict and _require_success already checked it.
        return {str(key): value for key, value in payload.items()}
    code = _response_code(payload)
    if code is None:
        raise MotionRequestError(
            f"motion {provider} {what} returned no usable status code"
        )
    if code != 200:
        detail = _error_detail(payload)
        suffix = f": {detail}" if detail else ""
        raise MotionRequestError(
            f"motion {provider} {what} failed (code {code}){suffix}"
        )
    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise MotionRequestError(
            f"motion {provider} {what} returned no data object"
        )
    return dict(data)


def _provider_id_value(value: Any) -> bool:
    """True when ``value`` is a usable provider id string (bounded, no separators)."""
    return (
        isinstance(value, str)
        and 0 < len(value.strip()) <= 200
        and re.fullmatch(r"[A-Za-z0-9._:-]+", value.strip()) is not None
    )


def _task_id(data: Mapping[str, Any], provider: str, what: str) -> str:
    """Extract the provider task id from a submit/data payload (documented key names)."""
    for key in ("taskId", "task_id", "request_id", "id", "prediction_id"):
        value = data.get(key)
        if _provider_id_value(value):
            return str(value).strip()
    raise MotionRequestError(f"motion {provider} {what} returned no usable task id")


def _parse_json_string(provider: str, value: Any, what: str) -> Any:
    """Parse a JSON-string field (kie's ``resultJson``) or refuse it as a shape error."""
    if isinstance(value, (Mapping, list)):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return json.loads(value)
    except ValueError:
        raise MotionRequestError(
            f"motion {provider} {what} returned an unreadable JSON result field"
        ) from None


# --------------------------------------------------------------------------- submit
def _submit(cfg: Mapping[str, Any], base: str, mode: str, prompt: str,
            image_url: str | None, seconds: int, resolution: str) -> str:
    """Submit one generation using the provider's documented request shape."""
    if cfg["provider"] == "kling_kie":
        return _kling_submit(cfg, base, prompt, image_url, seconds, resolution)
    if cfg["provider"] == "fal_video":
        return _fal_submit(cfg, base, prompt, image_url, seconds)
    if cfg["provider"] == "replicate_video":
        return _replicate_submit(cfg, base, prompt, image_url, seconds)
    return _seedance_submit(cfg, base, mode, prompt, image_url, seconds, resolution)


def _fal_submit(cfg: Mapping[str, Any], base: str, prompt: str, image_url: str | None,
                seconds: int) -> str:
    """``POST /<model-id>`` on the fal queue; the model id is the first path segment."""
    if image_url:
        raise MotionAssetError(
            "motion fal_video is text-to-video only; image-to-video is not wired for this lane"
        )
    model = _model_id(cfg)
    payload: dict[str, Any] = {
        "prompt": prompt,
        "duration": int(seconds),
        "aspect_ratio": "16:9",
    }
    response = _post_json(cfg, base, f"/{model}", payload, "submit")
    data = _envelope(cfg, response, "submit")
    return _task_id(data, cfg["provider"], "submit")


def _replicate_submit(cfg: Mapping[str, Any], base: str, prompt: str, image_url: str | None,
                      seconds: int) -> str:
    """``POST /models/<owner>/<name>/predictions`` for an official Replicate model."""
    if image_url:
        raise MotionAssetError(
            "motion replicate_video is text-to-video only; image-to-video is not wired for this lane"
        )
    model = _model_id(cfg)
    if model.count("/") != 1 or not model.strip():
        raise MotionRequestError(
            f"{REPLICATE_MODEL_ENV} must be an official model id 'owner/name' (value not shown)"
        )
    payload = {"input": {"prompt": prompt, "duration": int(seconds), "aspect_ratio": "16:9"}}
    path = f"{REPLICATE_MODELS_PREFIX}{model}{REPLICATE_MODEL_SUFFIX}"
    response = _post_json(cfg, base, path, payload, "submit")
    data = _envelope(cfg, response, "submit")
    return _task_id(data, cfg["provider"], "submit")


def _kling_submit(cfg: Mapping[str, Any], base: str, prompt: str, image_url: str | None,
                  seconds: int, resolution: str) -> str:
    """``POST /api/v1/jobs/createTask`` with the documented Kling 3.0 input object."""
    input_payload: dict[str, Any] = {
        "prompt": prompt,
        "sound": False,          # documented as required; sound costs more
        "duration": str(seconds),  # documented as a string enum "3".."15"
        "mode": KLING_MODES[resolution],
        "multi_shots": False,
    }
    if image_url:
        input_payload["image_urls"] = [image_url]
    else:
        # "For text-to-video, set it explicitly: 16:9, 9:16 or 1:1."
        input_payload["aspect_ratio"] = KLING_TEXT_ASPECT_RATIO
    payload = {"model": KLING_MODEL, "input": input_payload}
    response = _post_json(cfg, base, KIE_SUBMIT_PATH, payload, "submit")
    data = _envelope(cfg, response, "submit")
    return _task_id(data, cfg["provider"], "submit")


def _seedance_submit(cfg: Mapping[str, Any], base: str, mode: str, prompt: str,
                     image_url: str | None, seconds: int, resolution: str) -> str:
    """``POST /api/v3/bytedance/seedance-2.5/{text|image}-to-video`` with model parameters."""
    payload: dict[str, Any] = {
        "prompt": prompt,
        "duration": int(seconds),       # range 4-30, documented as seconds
        "resolution": resolution,        # 480p / 720p / 1080p / 4k
        "generate_audio": False,         # a motion plate for our own mix, not a soundtrack
    }
    path = WAVESPEED_T2V_PATH
    if image_url:
        payload["image"] = image_url     # documented I2V field: a start-image URL
        path = WAVESPEED_I2V_PATH
    response = _post_json(cfg, base, path, payload, "submit")
    data = _envelope(cfg, response, "submit")
    return _task_id(data, cfg["provider"], "submit")


# --------------------------------------------------------------------------- poll
def _poll(cfg: Mapping[str, Any], base: str, task_id: str) -> dict[str, Any]:
    """One status read using the provider's documented endpoint."""
    quoted = urllib.parse.quote(task_id, safe="")
    if cfg["provider"] == "kling_kie":
        path = f"{KIE_POLL_PATH}?taskId={quoted}"
    elif cfg["provider"] == "fal_video":
        model = _model_id(cfg)
        status_path = f"/{model}" + FAL_STATUS_SUFFIX.format(task_id=quoted)
        status_data = _envelope(cfg, _get_json(cfg, base, status_path, "poll"), "poll")
        if str(status_data.get("status") or "").strip().lower() in _FAL_COMPLETE_STATUSES:
            # fal separates status and result: one more GET returns the model output itself.
            result_path = f"/{model}" + FAL_RESULT_SUFFIX.format(task_id=quoted)
            result = _envelope(cfg, _get_json(cfg, base, result_path, "poll"), "poll")
            merged = dict(result)
            merged.setdefault("status", status_data.get("status"))
            return merged
        return status_data
    elif cfg["provider"] == "replicate_video":
        path = REPLICATE_POLL_PATH.format(task_id=quoted)
    else:
        path = WAVESPEED_RESULT_PATH.format(task_id=quoted)
    data = _envelope(cfg, _get_json(cfg, base, path, "poll"), "poll")
    return data


def _kling_state(data: Mapping[str, Any]) -> tuple[str, str, str]:
    """Map a kie task state to ``(kind, state, detail)``; unknown states fail fast."""
    value = data.get("state")
    if not isinstance(value, str) or not value.strip():
        raise MotionRequestError("motion kling_kie poll returned no usable state")
    state = value.strip()
    lowered = state.lower()
    if lowered in _KIE_COMPLETE_STATES:
        return "complete", state, ""
    if lowered in _KIE_ERROR_STATES:
        detail = _error_detail(data)
        fail_code = data.get("failCode") or data.get("fail_code")
        if not detail and isinstance(fail_code, (str, int)) and str(fail_code).strip():
            detail = f"failCode {_scrub(str(fail_code))[:20]}"
        return "error", state, detail
    if lowered in _KIE_PENDING_STATES:
        return "pending", state, ""
    raise MotionRequestError(
        f"motion kling_kie poll returned an unexpected state ({_scrub(state)[:60]!r})"
    )


def _seedance_state(data: Mapping[str, Any]) -> tuple[str, str, str]:
    """Map a WaveSpeed status to ``(kind, state, detail)``; other statuses keep polling."""
    value = data.get("status")
    if not isinstance(value, str) or not value.strip():
        raise MotionRequestError("motion seedance_wavespeed poll returned no usable status")
    status = value.strip()
    lowered = status.lower()
    if lowered in _WAVESPEED_COMPLETE_STATUSES:
        return "complete", status, ""
    if lowered in _WAVESPEED_ERROR_STATUSES:
        return "error", status, _error_detail(data)
    return "pending", status, ""


def _fal_state(data: Mapping[str, Any]) -> tuple[str, str, str]:
    """Map a fal queue status to ``(kind, state, detail)``; unknown values keep polling."""
    value = data.get("status")
    if not isinstance(value, str) or not value.strip():
        raise MotionRequestError("motion fal_video poll returned no usable status")
    status = value.strip()
    lowered = status.lower()
    if lowered in _FAL_COMPLETE_STATUSES:
        return "complete", status, ""
    if lowered in _FAL_ERROR_STATUSES:
        return "error", status, _error_detail(data)
    if lowered in _FAL_PENDING_STATUSES:
        return "pending", status, ""
    # fal documents "any other status: keep polling"; a completed result without a status is
    # handled by the result merge in _poll, so anything else is still pending.
    return "pending", status, ""


def _replicate_state(data: Mapping[str, Any]) -> tuple[str, str, str]:
    """Map a Replicate prediction status to ``(kind, state, detail)``."""
    value = data.get("status")
    if not isinstance(value, str) or not value.strip():
        raise MotionRequestError("motion replicate_video poll returned no usable status")
    status = value.strip()
    lowered = status.lower()
    if lowered in _REPLICATE_COMPLETE_STATUSES:
        return "complete", status, ""
    if lowered in _REPLICATE_ERROR_STATUSES:
        return "error", status, _error_detail(data)
    if lowered in _REPLICATE_PENDING_STATUSES:
        return "pending", status, ""
    return "pending", status, ""


def _state(cfg: Mapping[str, Any], data: Mapping[str, Any]) -> tuple[str, str, str]:
    """Dispatch the status mapping for the selected provider."""
    if cfg["provider"] == "kling_kie":
        return _kling_state(data)
    if cfg["provider"] == "fal_video":
        return _fal_state(data)
    if cfg["provider"] == "replicate_video":
        return _replicate_state(data)
    return _seedance_state(data)


def _wait(cfg: Mapping[str, Any], base: str, task_id: str,
          deadline: float | None = None) -> dict[str, Any]:
    """Poll until complete/error or the total deadline passes; never resubmits."""
    provider = cfg["provider"]
    limit = POLL_DEADLINE if deadline is None else float(deadline)
    started = _clock()
    while True:
        if _clock() - started > limit:
            raise MotionRequestError(
                f"motion {provider} generation did not finish within {int(limit)} s; "
                f"the remote task {task_id} may still be running (it is not resubmitted)"
            )
        data = _poll(cfg, base, task_id)
        kind, state, detail = _state(cfg, data)
        if kind == "complete":
            return data
        if kind == "error":
            suffix = f": {detail}" if detail else "; see the provider dashboard"
            raise MotionRequestError(
                f"motion {provider} generation failed (status {_scrub(state)[:60]!r}){suffix}"
            )
        _sleep(POLL_INTERVAL)


# --------------------------------------------------------------------------- result / download
def _first_http_url(provider: str, candidates: Any, what: str) -> str | None:
    """The first usable http(s) URL from a list of candidate values (no credentials)."""
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            url = candidate.strip()
            if not _is_http_url(url):
                raise MotionRequestError(
                    f"motion {provider} {what} returned a video URL that is not http(s) "
                    f"(value not shown)"
                )
            return url
    return None


def _kling_result_url(data: Mapping[str, Any]) -> str:
    """The finished video URL from a kie task (``resultJson.resultUrls`` first)."""
    provider = "kling_kie"
    candidates: list[Any] = []
    parsed = _parse_json_string(provider, data.get("resultJson"), "poll")
    if isinstance(parsed, Mapping):
        for key in ("resultUrls", "result_urls", "urls"):
            value = parsed.get(key)
            if isinstance(value, list):
                candidates.extend(value)
            elif isinstance(value, str):
                candidates.append(value)
        candidates.extend(parsed.get(key) for key in ("url", "video_url", "download_url"))
    elif isinstance(parsed, list):
        candidates.extend(parsed)
    response = data.get("response")
    if isinstance(response, Mapping):
        for key in ("resultUrls", "result_urls"):
            value = response.get(key)
            candidates.extend(value if isinstance(value, list) else [value])
        candidates.extend(response.get(key) for key in ("url", "video_url", "download_url"))
    candidates.extend(data.get(key) for key in ("url", "video_url", "download_url", "output_url"))
    for key in ("result", "output", "asset", "video"):
        nested = data.get(key)
        if isinstance(nested, Mapping):
            for inner in ("url", "video_url", "download_url", "file_url"):
                candidates.append(nested.get(inner))
    url = _first_http_url(provider, candidates, "poll")
    if url is None:
        raise MotionRequestError(
            "motion kling_kie poll completed without a video URL"
        )
    return url


def _seedance_result_url(data: Mapping[str, Any]) -> str:
    """The finished video URL from a WaveSpeed prediction (``outputs`` first)."""
    provider = "seedance_wavespeed"
    candidates: list[Any] = []
    outputs = data.get("outputs")
    if isinstance(outputs, list):
        candidates.extend(outputs)
    elif isinstance(outputs, str):
        candidates.append(outputs)
    for key in ("result", "output"):
        nested = data.get(key)
        if isinstance(nested, Mapping):
            inner_outputs = nested.get("outputs")
            if isinstance(inner_outputs, list):
                candidates.extend(inner_outputs)
            elif isinstance(inner_outputs, str):
                candidates.append(inner_outputs)
            for inner in ("url", "video_url", "download_url"):
                candidates.append(nested.get(inner))
    candidates.extend(data.get(key) for key in ("url", "video_url", "download_url", "output_url"))
    url = _first_http_url(provider, candidates, "poll")
    if url is None:
        raise MotionRequestError(
            "motion seedance_wavespeed poll completed without a video URL"
        )
    return url


def _flat_result_url(provider: str, data: Mapping[str, Any]) -> str:
    """Video URL from a flat provider body (fal model output or a Replicate prediction)."""
    candidates: list[Any] = []
    for key in ("output", "video", "videos", "urls", "url", "video_url", "download_url", "outputs"):
        value = data.get(key)
        if isinstance(value, str):
            candidates.append(value)
        elif isinstance(value, list):
            candidates.extend(value)
        elif isinstance(value, Mapping):
            for inner in ("url", "video_url", "download_url", "file_url"):
                candidates.append(value.get(inner))
            for inner in ("urls", "videos", "output"):
                nested = value.get(inner)
                candidates.extend(nested if isinstance(nested, list) else [nested])
    url = _first_http_url(provider, candidates, "poll")
    if url is None:
        raise MotionRequestError(f"motion {provider} poll completed without a video URL")
    return url


def _result_url(cfg: Mapping[str, Any], data: Mapping[str, Any]) -> str:
    """Dispatch result-URL extraction for the selected provider."""
    provider = cfg["provider"]
    if provider == "kling_kie":
        return _kling_result_url(data)
    if provider in ("fal_video", "replicate_video"):
        return _flat_result_url(provider, data)
    return _seedance_result_url(data)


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


def _download_video(cfg: Mapping[str, Any], url: str) -> tuple[bytes, str]:
    """Download the finished video (no API key is sent to the result host)."""
    provider = cfg["provider"]
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "video/mp4,video/webm;q=0.9,application/octet-stream;q=0.5",
            "User-Agent": USER_AGENT,
        },
        method="GET",
    )
    with _urlopen(request, provider=provider, timeout=DOWNLOAD_TIMEOUT, what="download") as response:
        _require_success(provider, response, "download")
        content_type = _content_type(response)
        data = _read_bounded(provider, response, MAX_OUTPUT_BYTES, "download")
    if not data:
        raise MotionRequestError(f"motion {provider} download returned an empty body")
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
        raise MotionRequestError(
            f"motion: cannot write the video file ({type(error).__name__})"
        ) from None


# --------------------------------------------------------------------------- persistence
_SELECT_ASSET_SQL = """
select id, file, brand_id, prompt, width, height
  from asset
 where id = %s
"""

#: Idempotency lookup: the deterministic provenance prompt + the exact model that produced it.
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

#: The cost ledger line: a requested video second is ``unit='second'``; ``kind='other'`` is the
#: only allowed ``usage_entry`` kind that fits an external media API (see creator_schema.py).
#: ``reserved_minor`` carries the estimate; ``settled_minor`` stays 0 (nothing is billed here).
_INSERT_USAGE_SQL = """
insert into usage_entry
    (workspace_id, kind, unit, quantity, reserved_minor, settled_minor, provider, model)
values (%s::uuid, %s, %s, %s, %s, 0, %s, %s)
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
        raise MotionRequestError("motion asset insert returned no id")
    value = row.get("id") if isinstance(row, Mapping) else row[0]
    try:
        asset_id = int(value)
    except (TypeError, ValueError):
        raise MotionRequestError("motion asset insert returned no usable id") from None
    if asset_id <= 0:
        raise MotionRequestError("motion asset insert returned no usable id")
    return asset_id


def _source_asset(asset_id: int) -> dict[str, Any]:
    """Load one legacy asset row (no workspace column exists on that table)."""
    rows = query(WS, _SELECT_ASSET_SQL, (asset_id,))
    if not rows:
        raise MotionAssetError(f"image asset {asset_id} not found")
    row = dict(rows[0])
    file_name = _row_value(row, "file")
    if not isinstance(file_name, str) or not file_name.strip():
        raise MotionAssetError(f"image asset {asset_id} has no file")
    return row


def _source_image(asset_id: int, row: Mapping[str, Any]) -> tuple[pathlib.Path, str, str]:
    """Resolve, sniff and size-check the still; returns (path, extension, mime)."""
    file_name = _row_value(row, "file")
    path = _resolve_media(file_name)
    if path is None:
        raise MotionAssetError(
            f"image asset {asset_id} file {file_name!r} is missing from the media directory"
        )
    extension, mime = _sniff_image(path, asset_id)
    return path, extension, mime


def _image_url_host(image_url: str | None) -> str | None:
    """Host of a caller-supplied public image URL (no path/query -- safe to echo)."""
    if not image_url:
        return None
    try:
        return urllib.parse.urlsplit(image_url).hostname
    except ValueError:  # pragma: no cover - already validated
        return None


def _result_payload(*, asset_id: int, filename: str, provider: str,
                    model: str, mode: str, prompt: str, image_asset_id: int | None,
                    image_url: str | None, seconds: int, resolution: str, reused: bool,
                    estimate: int, request_hash: str, elapsed: float) -> dict[str, Any]:
    """Build the public result dict shared by the fresh and the idempotent-reuse path."""
    return {
        "asset_id": asset_id,
        "file": filename,
        "provider": provider,
        "model": model,
        "mode": mode,
        "prompt": prompt,
        "image_asset_id": image_asset_id,
        "image_url_host": _image_url_host(image_url),
        "seconds": seconds,
        "resolution": resolution,
        "reused": reused,
        "url": f"/media/{filename}",
        "licence": LICENCE,
        "cost_estimate_minor": estimate,
        "cost_estimate_note": COST_NOTE,
        "request_hash": request_hash,
        "elapsed_seconds": elapsed,
        "provisional": PROVISIONAL,
    }


def _reused_asset(cfg: Mapping[str, Any], prompt: str, model: str, request_hash: str,
                  image_asset_id: int | None, image_url: str | None, seconds: int,
                  resolution: str, estimate: int) -> dict[str, Any] | None:
    """An existing (file, asset row) pair for this request hash, or None (no network).

    The destination name is deterministic, so a row only counts when its file is under MEDIA
    and carries the expected ``motion_<provider>_<hash>.`` prefix; a dangling row is ignored.
    """
    provider = cfg["provider"]
    rows = query(WS, _SELECT_EXISTING_SQL, (prompt, model))
    destination_prefix = f"{OUTPUT_PREFIX}_{provider}_{request_hash[:16]}."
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
        log.info("motion: reused %s (%s %s s)", name, provider, seconds)
        return _result_payload(
            asset_id=reused_id,
            filename=name,
            provider=provider,
            model=model,
            mode="image_to_video" if (image_asset_id is not None or image_url) else "text_to_video",
            prompt=prompt,
            image_asset_id=image_asset_id,
            image_url=image_url,
            seconds=seconds,
            resolution=resolution,
            reused=True,
            estimate=estimate,
            request_hash=request_hash,
            elapsed=0.0,
        )
    return None


def _record_asset_row(cfg: Mapping[str, Any], source_row: Mapping[str, Any] | None,
                      filename: str, prompt: str, model: str, seconds: int,
                      estimate: int) -> int:
    """Insert asset + provenance + usage_entry in ONE transaction; return the asset id."""
    brand_id = _row_value(source_row, "brand_id") if source_row is not None else None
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
            (WS, USAGE_KIND, USAGE_UNIT, seconds, int(estimate), cfg["provider"], model),
        )
    return new_id


# --------------------------------------------------------------------------- public API
def generate(provider: str, *, prompt: str | None = None, image_asset_id: int | None = None,
             image_url: str | None = None, seconds: int = DEFAULT_SECONDS,
             resolution: str = DEFAULT_RESOLUTION, force: bool = False) -> dict[str, Any]:
    """Generate one motion clip (MP4) with a cloud provider -- **PROVISIONAL**, fail-closed.

    ``provider`` is ``"kling_kie"`` (kie.ai Kling 3.0), ``"seedance_wavespeed"`` (WaveSpeedAI
    Seedance 2.5), ``"fal_video"`` (fal queue) or ``"replicate_video"`` (Replicate). The last two
    are text-to-video only and their model id comes from ``FAL_MODEL`` / ``REPLICATE_MODEL``.
    Text-to-video uses ``prompt`` alone. Image-to-video needs an image input:
    these APIs fetch the image themselves, so a local ``image_asset_id`` is only accepted
    together with an explicit public ``image_url`` -- the still is validated under MEDIA but
    its bytes are never sent, and a local-only asset is refused with :class:`MotionAssetError`
    (the lab is Tailscale-only and neither model takes base64/data-URI input).

    ``seconds`` is the requested output length (kie 3-15, WaveSpeed 4-30) and ``resolution``
    is one of ``720p`` / ``1080p`` / ``4k`` (plus ``480p`` on WaveSpeed). ``force=True``
    re-runs the generation even when a motion clip for the same request hash already exists.

    Returned keys: ``{asset_id, file, provider, model, mode, prompt, image_asset_id,
    image_url_host, seconds, resolution, reused, url, licence, cost_estimate_minor,
    cost_estimate_note, request_hash, elapsed_seconds, provisional}``. ``cost_estimate_minor``
    is an integer minor-unit *estimate* from the documented rate (never a settled charge;
    ``usage_entry.settled_minor`` is 0). Raises :class:`MotionUnavailable` when the provider
    key is unset, :class:`MotionAssetError` (a ``ValueError``) for an unusable input, and
    :class:`MotionRequestError` when the provider fails.

    **Provisional**: none of the four lanes has ever been called live from this host.
    """
    provider_value = _provider_value(provider)
    cfg = PROVIDERS[provider_value]
    seconds_value = _seconds_value(provider_value, seconds)
    resolution_value = _resolution_value(provider_value, resolution)
    image_value = None if image_asset_id is None else _asset_id_value(image_asset_id)
    image_url_value = _image_url_value(image_url)
    prompt_value = _prompt_value(prompt)
    used_prompt = _request_prompt(prompt_value, image_value, image_url_value)
    mode = "image_to_video" if (image_value is not None or image_url_value) else "text_to_video"
    _require_public_image(cfg, image_value, image_url_value)  # loud refusal, before any call
    if mode == "image_to_video" and not cfg["supports"]["image_to_video"]:
        raise MotionAssetError(
            f"motion {provider_value} is text-to-video only; image-to-video is not wired for "
            f"this lane"
        )

    api_key(provider_value)  # fail closed before touching the database or the network
    base = api_url(provider_value)
    model = _model_for(cfg, mode)
    request_hash = _request_hash(provider_value, model, used_prompt, image_value,
                                 image_url_value, seconds_value, resolution_value)
    estimate = _estimate_minor(cfg, seconds_value, resolution_value)

    source_row = _source_asset(image_value) if image_value is not None else None
    if image_value is not None and source_row is not None:
        _source_image(image_value, source_row)  # validate type/size; bytes stay local

    started = _clock()
    if not force:
        reused = _reused_asset(cfg, used_prompt, model, request_hash, image_value,
                               image_url_value, seconds_value, resolution_value, estimate)
        if reused is not None:
            return reused

    task_id = _submit(cfg, base, mode, used_prompt, image_url_value, seconds_value,
                      resolution_value)
    completed = _wait(cfg, base, task_id)
    video, extension = _download_video(cfg, _result_url(cfg, completed))

    media = media_dir()
    try:
        media.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise MotionRequestError(
            f"motion: cannot create the media directory ({type(error).__name__})"
        ) from None

    filename = f"{OUTPUT_PREFIX}_{provider_value}_{request_hash[:16]}{extension}"
    destination = media / filename
    existed = destination.exists()
    new_id = 0
    try:
        _write_atomic(destination, video)
        new_id = _record_asset_row(cfg, source_row, filename, used_prompt, model,
                                   seconds_value, estimate)
    except BaseException:
        if not existed:
            _unlink(destination)
        raise

    elapsed = round(_clock() - started, 1)
    log.info(
        "motion: %s %s -> %s (%s s at %s, model %s, asset row %s, task %s)",
        provider_value, mode, filename, seconds_value, resolution_value, model, new_id, task_id,
    )
    return _result_payload(
        asset_id=new_id,
        filename=filename,
        provider=provider_value,
        model=model,
        mode=mode,
        prompt=used_prompt,
        image_asset_id=image_value,
        image_url=image_url_value,
        seconds=seconds_value,
        resolution=resolution_value,
        reused=False,
        estimate=estimate,
        request_hash=request_hash,
        elapsed=elapsed,
    )


def describe(provider: str = DEFAULT_PROVIDER) -> dict[str, Any]:
    """Configuration snapshot for one lane: booleans, env *names*, host-only endpoint.

    ``provisional`` is always ``True``: the API shapes are transcribed from public docs and
    no key exists in this lab yet, so the first live call must be verified before the
    lane is trusted (see :data:`NOTE`).
    """
    provider_value = _provider_value(provider)
    cfg = PROVIDERS[provider_value]
    configured = available(provider_value)
    endpoint = None
    if configured:
        try:
            endpoint = _host_url(api_url(provider_value))
        except MotionError:
            endpoint = None
    return {
        "provider": provider_value,
        "configured": configured,
        "endpoint": endpoint,
        "env_required": [cfg["api_key_env"]],
        "model": cfg["model"],
        "cost_hint": cfg["cost_hint"],
        "provisional": PROVISIONAL,
        "notes": cfg["notes"],
        "supports": dict(cfg["supports"]),
    }


__all__ = [
    "DEFAULT_PROVIDER",
    "PROVIDERS",
    "KIE_API_KEY_ENV",
    "KIE_API_URL_ENV",
    "KIE_DEFAULT_API_URL",
    "KIE_SUBMIT_PATH",
    "KIE_POLL_PATH",
    "KLING_MODEL",
    "KLING_MODES",
    "KLING_TEXT_ASPECT_RATIO",
    "WAVESPEED_API_KEY_ENV",
    "WAVESPEED_API_URL_ENV",
    "WAVESPEED_DEFAULT_API_URL",
    "WAVESPEED_T2V_PATH",
    "WAVESPEED_I2V_PATH",
    "WAVESPEED_RESULT_PATH",
    "SEEDANCE_MODEL",
    "SEEDANCE_T2V_MODEL",
    "SEEDANCE_I2V_MODEL",
    "KIE_COST_MINOR_PER_SECOND",
    "WAVESPEED_COST_MINOR_PER_SECOND",
    "OUTPUT_PREFIX",
    "PROMPT_TEMPLATE",
    "LICENCE",
    "USAGE_KIND",
    "USAGE_UNIT",
    "COST_NOTE",
    "DEFAULT_SECONDS",
    "DEFAULT_RESOLUTION",
    "REQUEST_TIMEOUT",
    "DOWNLOAD_TIMEOUT",
    "POLL_DEADLINE",
    "POLL_INTERVAL",
    "BODY_LIMIT",
    "MAX_IMAGE_BYTES",
    "MAX_OUTPUT_BYTES",
    "READ_CHUNK",
    "MAX_IMAGE_URL_CHARS",
    "IMAGE_EXTENSIONS",
    "VIDEO_EXTENSIONS",
    "PROVISIONAL",
    "NOTE",
    "MotionError",
    "MotionUnavailable",
    "MotionRequestError",
    "MotionAssetError",
    "available",
    "api_key",
    "api_url",
    "media_dir",
    "generate",
    "describe",
]
