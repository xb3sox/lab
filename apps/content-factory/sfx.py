"""Sound-effect / music-bed adapter: Openverse audio API for CreatorOS Lite -- fail closed.

One free, no-key lane that answers the "where does the sound come from" question for a scene
without touching the GPU or a paid API. Openverse aggregates Freesound, Jamendo and Wikimedia
Commons and serves a **preview** URL per result; this module searches it and imports exactly one
already-chosen result into ``MEDIA`` with provenance.

Two verbs, two levels of trust (same shape as ``stock.py``):

* :func:`search` asks the API for candidates and **downloads nothing**. It returns rows
  ``{provider, id, title, creator, licence, licence_url, url, preview_url, duration_ms, filetype,
  attribution, source_page}`` for a human/dashboard to choose. Anonymous requests work (Openverse
  rate-limits them); ``OPENVERSE_CLIENT_ID`` + ``OPENVERSE_CLIENT_SECRET`` switch to a
  client-credentials bearer token when an operator sets them, and a *broken* configured token
  fails loudly rather than silently falling back.
* :func:`import_asset` downloads exactly one chosen result into ``MEDIA`` and records it: ``asset``
  row + provenance (``model=openverse-<upstream>``, the mapped lab licence, ``source_url`` =
  the upstream landing page, ``prompt_sha256`` of the title) + a ``usage_entry`` in **one**
  transaction, after the download finished (no DB connection is held across the network call).
  The caller's row contributes **only its ``id``**: the licence, provider, title, filetype and
  download URL are re-derived from ``GET /v1/audio/<id>/`` on import, so rights metadata cannot be
  spoofed by a hand-built request body.

Licence mapping is closed on purpose. ``provenance.LICENCES`` can only record
``cc0``/``cc-by``/... so this adapter accepts **CC0/PDM -> cc0** and **BY -> cc-by** and *drops*
every other licence (BY-SA, BY-NC, BY-ND, BY-NC-SA, BY-NC-ND): a result this lab cannot describe
in its provenance table is a result it must not import. The request already asks the API for
``license=cc0,pdm,by``; the local check is defence in depth, not a duplicate of the query.

Download rules (the URL comes from an untrusted API response):

* ``https`` only, no ``user:password@`` userinfo, no explicit port;
* the host must be a known upstream CDN -- suffix match on whole DNS labels, so
  ``cdn.freesound.org.evil.example`` is refused;
* ``Content-Type`` must be ``audio/*`` or a generic ``application/octet-stream`` (some CDNs);
* the body is capped at 25 MB (``Content-Length`` checked first when present), streamed into a
  uniquely named ``.part`` sibling inside MEDIA, and only ``os.replace``d into the final name
  **after** the row+provenance+usage transaction commits. A failure at any point deletes only that
  ``.part`` file and leaves a pre-existing file byte-identical; if the rename itself fails the
  committed rows are deleted again, so nothing points at a missing file.
* ``urllib`` follows redirects, and it forwards request headers while doing so. Two layers stop
  that from leaking the bearer token or reaching an internal host: a redirect handler strips
  ``Authorization`` whenever the origin changes (so the token is never sent to a new host), and
  the **final** URL (``response.geturl()``) is re-checked -- same origin for the API calls, CDN
  allowlist for a download.

Tenancy: ``asset`` is the legacy table (no ``workspace_id``); every other write is
workspace-scoped through ``db.tx(WS)`` and all SQL is parameterized.

Integration (``main.py``)::

    import sfx as creator_sfx
    rows = creator_sfx.search("rain on a window", per_page=8)
    imported = creator_sfx.import_asset(rows[0])
"""
from __future__ import annotations

import http.client
import json
import logging
import os
import pathlib
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Mapping
from typing import Any

import provenance
from db import WS, query, tx

# --------------------------------------------------------------------------- constants
#: Search endpoint (``/audio/`` -- this adapter serves audio only; images are ``stock.py``).
SEARCH_ENDPOINT = "https://api.openverse.org/v1/audio/"
#: Client-credentials token endpoint, used only when both credential env vars are set.
TOKEN_ENDPOINT = "https://api.openverse.org/v1/auth_tokens/token/"

#: Optional credentials. Names only -- values never leave this module.
CLIENT_ID_ENV = "OPENVERSE_CLIENT_ID"
CLIENT_SECRET_ENV = "OPENVERSE_CLIENT_SECRET"

#: Openverse licence code -> the lab's provenance licence id. Anything absent is refused.
LICENCE_MAP: dict[str, str] = {
    "cc0": "cc0",
    "pdm": "cc0",
    "by": "cc-by",
}

#: Licence codes requested from the API (the local map is still the authority).
REQUESTED_LICENCES: tuple[str, ...] = ("cc0", "pdm", "by")

#: Upstream CDNs an audio download may come from (whole-label suffix match).
ALLOWED_DOWNLOAD_HOSTS: tuple[str, ...] = (
    "freesound.org",
    "jamendo.com",
    "wikimedia.org",
)

#: Hosts an upstream *page* (source_url) may come from.
ALLOWED_PAGE_HOSTS: tuple[str, ...] = (
    "freesound.org",
    "jamendo.com",
    "wikimedia.org",
    "openverse.org",
)

#: ``filetype`` -> saved suffix. Unknown types are refused rather than guessed.
AUDIO_SUFFIX: dict[str, str] = {
    "mp3": ".mp3",
    "mp32": ".mp3",
    "ogg": ".ogg",
    "oga": ".ogg",
    "wav": ".wav",
    "flac": ".flac",
    "m4a": ".m4a",
    "webm": ".webm",
    "opus": ".opus",
}

#: Hard cap for one downloaded clip: 25 MB.
MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
#: Search body is metadata only; refuse anything absurd.
SEARCH_BODY_LIMIT = 2 * 1024 * 1024
#: Token bodies are tiny.
TOKEN_BODY_LIMIT = 64 * 1024
#: Socket timeouts, seconds.
SEARCH_TIMEOUT = 20.0
DOWNLOAD_TIMEOUT = 60.0
TOKEN_TIMEOUT = 15.0
#: Size of one ``response.read()`` while streaming.
READ_CHUNK = 64 * 1024
#: Query/prompt bounds.
MAX_QUERY_CHARS = 200
MAX_PROMPT_CHARS = 2000
#: Per-page bounds (Openverse caps ``page_size`` at 20 for anonymous callers; ask for less).
PER_PAGE_MIN = 1
PER_PAGE_MAX = 20
#: Duration clamp for a recorded usage quantity (seconds).
MAX_DURATION_SECONDS = 60 * 60
#: Usage-row vocabulary (the audio lane costs nothing: quantity is the clip length).
USAGE_KIND = "other"
USAGE_UNIT = "second"
USAGE_PROVIDER = "openverse"

#: Content types a CDN may legitimately answer with for an audio preview.
_AUDIO_TYPES: tuple[str, ...] = ("audio/", "application/octet-stream", "binary/octet-stream")

USER_AGENT = "creatoros-lite/1.0"

# Self-contained logger (uvicorn configures uvicorn.* only), same reasoning as jobs.py.
log = logging.getLogger("sfx")
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s sfx: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False


# --------------------------------------------------------------------------- errors
class SfxError(Exception):
    """Base class for every sfx failure (typed, safe to catch at a route)."""


class SfxRequestError(SfxError):
    """A search/token/download failed (network, HTTP, shape, size, content type)."""


class SfxConfigError(SfxError):
    """This lane is misconfigured locally (a half-set credential pair) -- a 503, not a 502."""


# --------------------------------------------------------------------------- SQL
INSERT_ASSET_SQL = "INSERT INTO asset (prompt, file) VALUES (%s, %s) RETURNING id"

INSERT_USAGE_SQL = """
INSERT INTO usage_entry
    (workspace_id, kind, unit, quantity, reserved_minor, settled_minor, provider, model)
VALUES (%s::uuid, %s, %s, %s, 0, 0, %s, %s)
RETURNING id
"""

SELECT_EXISTING_SQL = "SELECT id, file, licence FROM asset WHERE file = %s ORDER BY id DESC LIMIT 1"

# Compensation for a failed publish: the rename is the commit point for the file, so a rename
# failure has to undo the rows it already committed (nothing may point at a missing file).
DELETE_ASSET_SQL = "DELETE FROM asset WHERE id = %s"
DELETE_USAGE_SQL = "DELETE FROM usage_entry WHERE id = %s"


# --------------------------------------------------------------------------- env / media
def media_dir() -> pathlib.Path:
    """MEDIA root: ``MEDIA_DIR`` (what main.py/compose set), then ``MEDIA``, then /media."""
    raw = os.environ.get("MEDIA_DIR") or os.environ.get("MEDIA") or "/media"
    return pathlib.Path(str(raw).strip() or "/media")


def _env(name: str) -> str:
    """Value of an env var, stripped; blank/missing is the empty string (never logged)."""
    return (os.environ.get(name) or "").strip()


def _credentials() -> tuple[str, str] | None:
    """The configured (id, secret) pair, or None for anonymous access."""
    client_id = _env(CLIENT_ID_ENV)
    secret = _env(CLIENT_SECRET_ENV)
    if not client_id and not secret:
        return None
    if not client_id or not secret:
        raise SfxConfigError(
            f"Openverse credentials are half-configured; set both {CLIENT_ID_ENV} and "
            f"{CLIENT_SECRET_ENV} (or neither, for anonymous access)"
        )
    return client_id, secret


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
    return f"{parts.scheme.lower()}://{netloc}{parts.path or '/'}"


def _scrub(text: str) -> str:
    """Collapse to one line and remove every configured credential and URL query string."""
    scrubbed = _URL_RE.sub(lambda match: _safe_url(match.group(0)), str(text or ""))
    for name in (CLIENT_ID_ENV, CLIENT_SECRET_ENV):
        value = _env(name)
        if value:
            scrubbed = scrubbed.replace(value, "***")
    return " ".join(scrubbed.split())


def _failure_text(what: str, error: BaseException) -> str:
    """The only place a request failure becomes text (single line, credentials redacted)."""
    if isinstance(error, urllib.error.HTTPError):
        code = int(getattr(error, "code", 0) or 0)
        detail = _scrub(str(getattr(error, "reason", "") or ""))
        suffix = f" ({detail})" if detail else ""
        return f"openverse {what} failed with HTTP {code}{suffix}"
    if isinstance(error, urllib.error.URLError):
        reason = getattr(error, "reason", None)
        kind = type(reason).__name__ if reason is not None else "URLError"
        detail = _scrub(str(reason or ""))[:160]
        suffix = f": {detail}" if detail else ""
        return f"openverse {what} failed ({kind}){suffix}"
    detail = _scrub(str(error))[:160]
    suffix = f": {detail}" if detail else ""
    return f"openverse {what} failed ({type(error).__name__}){suffix}"


# --------------------------------------------------------------------------- HTTP plumbing
class _CredentialSafeRedirect(urllib.request.HTTPRedirectHandler):
    """Follow a redirect, but never carry ``Authorization`` to a different origin.

    ``urllib`` copies the request headers onto the redirect for us, which would hand a bearer
    token to whatever host the first hop names. This strips the header *before* the redirect is
    sent; the per-call origin/CDN assertion is the second layer.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, D102
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is None:
            return None
        try:
            moved = _origin(newurl) != _origin(req.full_url)
        except (AttributeError, ValueError):  # pragma: no cover - defensive
            moved = True
        if moved:
            for container in (redirected.headers, getattr(redirected, "unredirected_hdrs", {})):
                for name in [key for key in list(container) if key.lower() == "authorization"]:
                    container.pop(name, None)
        return redirected


#: Every request goes through the guard above (a module-level opener, so it is one object).
_OPENER = urllib.request.build_opener(_CredentialSafeRedirect())


def _open(url: str, headers: Mapping[str, str], *, timeout: float, what: str,
          data: bytes | None = None) -> Any:
    """One request; every transport failure becomes :class:`SfxRequestError`."""
    request = urllib.request.Request(
        url, headers=dict(headers), data=data, method="POST" if data is not None else "GET"
    )
    try:
        return _OPENER.open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        raise SfxRequestError(_failure_text(what, error)) from None
    except urllib.error.URLError as error:
        raise SfxRequestError(_failure_text(what, error)) from None
    except TimeoutError:
        raise SfxRequestError(f"openverse {what} timed out after {timeout:g}s") from None
    except (OSError, ValueError) as error:
        raise SfxRequestError(_failure_text(what, error)) from None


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
    return (_header(response, "Content-Type") or "").split(";")[0].strip().lower()


def _read_bounded(response: Any, limit: int, what: str) -> bytes:
    """Read a whole (small) body, refusing anything over ``limit`` bytes."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = response.read(READ_CHUNK)
        if not chunk:
            break
        if not isinstance(chunk, (bytes, bytearray)):
            raise SfxRequestError(f"openverse {what} returned a non-binary body")
        total += len(chunk)
        if total > limit:
            raise SfxRequestError(f"openverse {what} response exceeds the {limit} byte cap")
        chunks.append(bytes(chunk))
    return b"".join(chunks)


def _json_body(body: bytes, what: str) -> Any:
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise SfxRequestError(f"openverse {what} returned a non-JSON response") from None


def _check_declared_size(response: Any, what: str) -> None:
    """Refuse an oversized body before reading it when Content-Length says so."""
    declared = (_header(response, "Content-Length") or "").strip()
    if declared.isdigit() and int(declared) > MAX_DOWNLOAD_BYTES:
        raise SfxRequestError(
            f"openverse {what} is {int(declared)} bytes; the cap is {MAX_DOWNLOAD_BYTES}"
        )


def _stream_to_file(response: Any, path: pathlib.Path) -> int:
    """Stream the response into exactly ``path`` (the caller decides when it becomes visible)."""
    total = 0
    with open(path, "wb") as handle:
        while True:
            chunk = response.read(READ_CHUNK)
            if not chunk:
                break
            if not isinstance(chunk, (bytes, bytearray)):
                raise SfxRequestError("openverse download returned a non-binary body")
            total += len(chunk)
            if total > MAX_DOWNLOAD_BYTES:
                raise SfxRequestError(
                    f"openverse download exceeds the {MAX_DOWNLOAD_BYTES} byte cap"
                )
            handle.write(bytes(chunk))
    if total <= 0:
        raise SfxRequestError("openverse download returned an empty body")
    return total


def _unlink(path: pathlib.Path) -> None:
    """Best effort removal of a partial artefact."""
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


# --------------------------------------------------------------------------- validation
def _query_text(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("query must be a string")
    text = " ".join(value.split())
    if not text:
        raise ValueError("query must not be blank")
    if len(text) > MAX_QUERY_CHARS:
        raise ValueError(f"query is too long (max {MAX_QUERY_CHARS} characters)")
    return text


def _per_page(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("per_page must be an integer")
    if isinstance(value, int):
        count = value
    elif isinstance(value, str) and value.strip().isdigit():
        count = int(value.strip())
    else:
        raise ValueError("per_page must be an integer")
    if not PER_PAGE_MIN <= count <= PER_PAGE_MAX:
        raise ValueError(f"per_page must be between {PER_PAGE_MIN} and {PER_PAGE_MAX}")
    return count


def _result_id(value: Any) -> str:
    """Openverse ids are UUIDs; accept the canonical dashed form only (no path tricks)."""
    text = str(value or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", text):
        raise ValueError("sfx result id must be a UUID")
    return text.lower()


def _http_parts(value: Any) -> urllib.parse.SplitResult | None:
    """Parse an https URL with no embedded credentials and no explicit port; None when unusable."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parts = urllib.parse.urlsplit(value.strip())
    except ValueError:
        return None
    if parts.scheme.lower() != "https" or not parts.hostname:
        return None
    if parts.username or parts.password:
        return None
    try:
        if parts.port is not None:
            return None
    except ValueError:
        return None
    return parts


def _host_allowed(host: str, allowed: tuple[str, ...]) -> bool:
    """Whole-label host comparison: ``cdn.freesound.org.evil.example`` is not ``freesound.org``."""
    candidate = (host or "").lower().rstrip(".")
    for entry in allowed:
        if candidate == entry or candidate.endswith("." + entry):
            return True
    return False


def _download_url(value: Any) -> str:
    """Validate a download URL: https, no userinfo/port, known upstream CDN only."""
    parts = _http_parts(value)
    if parts is None:
        raise ValueError("sfx audio url must be a plain https URL (no credentials, no port)")
    if not _host_allowed(parts.hostname or "", ALLOWED_DOWNLOAD_HOSTS):
        allowed = ", ".join(ALLOWED_DOWNLOAD_HOSTS)
        raise ValueError(f"sfx audio url host is not allowed; expected one of {allowed}")
    return str(value).strip()


def _source_page(value: Any, fallback: str) -> str:
    """The upstream landing page for provenance; falls back to the (validated) audio URL."""
    parts = _http_parts(value)
    if parts is not None and _host_allowed(parts.hostname or "", ALLOWED_PAGE_HOSTS):
        return str(value).strip()
    return fallback


def _licence(value: Any) -> str:
    """Map an Openverse licence code to a lab licence id; refuse anything unmappable."""
    code = str(value or "").strip().lower()
    mapped = LICENCE_MAP.get(code)
    if mapped is None:
        accepted = ", ".join(sorted(LICENCE_MAP))
        raise ValueError(f"sfx licence {code or 'unknown'!r} cannot be recorded; accepted: {accepted}")
    return mapped


def _lab_licence(value: Any) -> str:
    """A lab licence id this adapter is allowed to record (the values of :data:`LICENCE_MAP`).

    Used on the import path: the caller hands back a row this module produced, so the licence
    is already a lab id -- accepting an arbitrary id (``lab-owned``, ``provided-by-owner``)
    here would let a spoofed row claim provenance this lane cannot justify.
    """
    text = " ".join(str(value or "").split()).lower()
    accepted = sorted(set(LICENCE_MAP.values()))
    if text not in accepted:
        raise ValueError(
            f"sfx licence {text or 'unknown'!r} cannot be recorded; accepted: {', '.join(accepted)}"
        )
    return text


def _suffix(value: Any) -> str:
    """Saved file suffix from Openverse's ``filetype``; refuse unknown types."""
    filetype = str(value or "").strip().lower()
    suffix = AUDIO_SUFFIX.get(filetype)
    if suffix is None:
        accepted = ", ".join(sorted(AUDIO_SUFFIX))
        raise ValueError(f"sfx filetype {filetype or 'unknown'!r} is not supported; accepted: {accepted}")
    return suffix


def _duration_ms(value: Any) -> int | None:
    """Openverse ``duration`` is milliseconds; a positive int within the clamp, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        return None
    return number if 0 < number <= MAX_DURATION_SECONDS * 1000 else None


#: Control characters (ESC, NUL, ...) would reach logs and the DB verbatim -- strip them.
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _clean(value: Any, limit: int) -> str:
    """Single-line text with control characters removed (log/DB safe), truncated."""
    return _CONTROL_RE.sub("", " ".join(str(value or "").split()))[:limit]


def _slug(value: Any, fallback: str = "openverse") -> str:
    """A file-name/`model` safe token: the upstream provider never reaches a path verbatim."""
    text = _CONTROL_RE.sub("", str(value or "").strip().lower())
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text[:40] or fallback


def _row_id(row: Any) -> int:
    """The id from an ``INSERT ... RETURNING id`` row (dict or tuple cursor)."""
    if row is None:
        raise SfxRequestError("sfx asset insert returned no id")
    value = row.get("id") if isinstance(row, Mapping) else row[0]
    try:
        asset_id = int(value)
    except (TypeError, ValueError):
        raise SfxRequestError("sfx asset insert returned no usable id") from None
    if asset_id <= 0:
        raise SfxRequestError("sfx asset insert returned no usable id")
    return asset_id


def _any_id(row: Any) -> str | None:
    """The id from a ``RETURNING id`` row as text: asset ids are ints, usage ids are uuids."""
    if row is None:
        return None
    value = row.get("id") if isinstance(row, Mapping) else row[0]
    return None if value is None else str(value)


# --------------------------------------------------------------------------- auth
def _bearer_token() -> str | None:
    """A client-credentials token when configured, else None (anonymous access).

    A half-configured or failing credential pair raises: an operator who pasted a client id
    should not silently get anonymous rate limits.
    """
    credentials = _credentials()
    if credentials is None:
        return None
    client_id, secret = credentials
    body = urllib.parse.urlencode(
        {"client_id": client_id, "client_secret": secret, "grant_type": "client_credentials"}
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    with _open(TOKEN_ENDPOINT, headers, timeout=TOKEN_TIMEOUT, what="token",
               data=body) as response:
        status = _status(response)
        if status is not None and not 200 <= status < 300:
            raise SfxRequestError(f"openverse token failed with HTTP {status}")
        payload = _json_body(_read_bounded(response, TOKEN_BODY_LIMIT, "token"), "token")
    token = payload.get("access_token") if isinstance(payload, Mapping) else None
    if not isinstance(token, str) or not token.strip():
        raise SfxRequestError("openverse token response carried no access_token")
    return token.strip()


def _auth_headers(token: str | None) -> dict[str, str]:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


# --------------------------------------------------------------------------- search
def search(query: str, per_page: int = 10) -> list[dict]:
    """Search Openverse audio and return candidate rows (URLs only, nothing downloaded).

    Raises ``ValueError`` for invalid arguments and :class:`SfxRequestError` for a failed
    request. Rows whose licence or filetype this lab cannot record are dropped, never
    downgraded.
    """
    text = _query_text(query)
    count = _per_page(per_page)
    token = _bearer_token()
    params = urllib.parse.urlencode(
        {
            "q": text,
            "page_size": count,
            "license": ",".join(REQUESTED_LICENCES),
            "mature": "false",
        }
    )
    url = f"{SEARCH_ENDPOINT}?{params}"
    try:
        with _open(url, _auth_headers(token), timeout=SEARCH_TIMEOUT, what="search") as response:
            status = _status(response)
            if status is not None and not 200 <= status < 300:
                raise SfxRequestError(f"openverse search failed with HTTP {status}")
            # A redirect must stay on the API origin: the bearer token rides on this request.
            _assert_same_origin(_final_url(response, url), url, "search")
            body = _read_bounded(response, SEARCH_BODY_LIMIT, "search")
    except SfxRequestError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise SfxRequestError(_failure_text("search", error)) from None
    return _parse_results(_json_body(body, "search"))


def _parse_results(payload: Any) -> list[dict]:
    if not isinstance(payload, Mapping):
        raise SfxRequestError("openverse search returned an unexpected response shape")
    items = payload.get("results")
    if not isinstance(items, list):
        raise SfxRequestError("openverse search returned an unexpected response shape")
    rows: list[dict] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        mapped = _map_result(item)
        if mapped is not None:
            rows.append(mapped)
    return rows


def _map_result(item: Mapping[str, Any]) -> dict | None:
    """One API row -> one lab row; None when anything this lab records is unusable."""
    try:
        result_id = _result_id(item.get("id"))
        licence = _licence(item.get("license"))
        suffix = _suffix(item.get("filetype"))
        url = _download_url(item.get("url"))
    except ValueError:
        return None
    provider = _slug(item.get("provider") or item.get("source"), "openverse")
    title = _clean(item.get("title"), 200) or f"openverse audio {result_id}"
    return {
        "provider": provider,
        "id": result_id,
        "title": title,
        "creator": _clean(item.get("creator"), 100),
        "licence": licence,
        "licence_url": _source_page(item.get("license_url"), url),
        "url": url,
        "preview_url": url,
        "filetype": suffix.lstrip("."),
        "duration_ms": _duration_ms(item.get("duration")),
        "attribution": _clean(item.get("attribution"), 400),
        "source_page": _source_page(item.get("foreign_landing_url"), url),
    }


# --------------------------------------------------------------------------- import
def _final_url(response: Any, original: str) -> str:
    """The URL a response actually came from (``urllib`` follows redirects silently)."""
    getter = getattr(response, "geturl", None)
    if callable(getter):
        try:
            final = str(getter() or "")
        except Exception:  # noqa: BLE001 - an unreadable final URL is "unchanged"
            final = ""
        if final:
            return final
    return original


def _origin(url: str) -> tuple[str, str, int | None]:
    """``(scheme, host, port)`` with the scheme default filled in; used to compare origins."""
    parts = urllib.parse.urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        port = None
    scheme = parts.scheme.lower()
    if port is None:
        port = 443 if scheme == "https" else 80 if scheme == "http" else None
    return scheme, (parts.hostname or "").lower(), port


def _assert_same_origin(final: str, original: str, what: str) -> None:
    """Refuse a redirect that leaves the original origin (scheme, host **and** port)."""
    if _origin(final) != _origin(original):
        source = urllib.parse.urlsplit(original).hostname or "the API"
        raise SfxRequestError(f"openverse {what} redirected off {source} origin")


def _assert_allowed_cdn(final: str, what: str) -> None:
    """Refuse a redirect whose target is not itself a validated CDN URL (SSRF guard)."""
    parts = _http_parts(final)
    if parts is None or not _host_allowed(parts.hostname or "", ALLOWED_DOWNLOAD_HOSTS):
        raise SfxRequestError(
            f"openverse {what} redirected to a host that is not an allowed CDN"
        )


def _download_audio(url: str, path: pathlib.Path) -> int:
    """Download one validated CDN URL into ``path`` (a temp file; the caller renames it)."""
    headers = {"Accept": "audio/*", "User-Agent": USER_AGENT}
    try:
        with _open(url, headers, timeout=DOWNLOAD_TIMEOUT, what="download") as response:
            status = _status(response)
            if status is not None and not 200 <= status < 300:
                raise SfxRequestError(f"openverse download failed with HTTP {status}")
            # urllib follows redirects: a CDN answer must not land on an internal host.
            _assert_allowed_cdn(_final_url(response, url), "download")
            content_type = _content_type(response)
            if not any(content_type.startswith(kind) for kind in _AUDIO_TYPES):
                shown = content_type or "missing"
                raise SfxRequestError(
                    f"openverse download refused: content-type {shown!r} is not audio"
                )
            _check_declared_size(response, "download")
            return _stream_to_file(response, path)
    except SfxRequestError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise SfxRequestError(_failure_text("download", error)) from None


def _existing(filename: str) -> tuple[int, str | None] | None:
    """The (asset id, stored licence) already holding ``filename`` when the file is on disk."""
    rows = query(WS, SELECT_EXISTING_SQL, (filename,))
    if not rows:
        return None
    row = rows[0]
    value = row.get("id") if isinstance(row, Mapping) else row[0]
    stored = row.get("file") if isinstance(row, Mapping) else None
    licence = row.get("licence") if isinstance(row, Mapping) else None
    try:
        asset_id = int(value)
    except (TypeError, ValueError):
        return None
    if asset_id <= 0 or (stored is not None and stored != filename):
        return None
    return asset_id, (licence if isinstance(licence, str) else None)


def _detail(result_id: str, token: str | None) -> dict:
    """Re-read one item from the API: the only source of truth for its licence and file.

    An import must never take rights metadata from the request body, so the caller's row
    contributes its ``id`` and nothing else.
    """
    url = f"{SEARCH_ENDPOINT}{result_id}/"
    try:
        with _open(url, _auth_headers(token), timeout=SEARCH_TIMEOUT, what="detail") as response:
            status = _status(response)
            if status is not None and not 200 <= status < 300:
                raise SfxRequestError(f"openverse detail failed with HTTP {status}")
            _assert_same_origin(_final_url(response, url), url, "detail")
            payload = _json_body(_read_bounded(response, SEARCH_BODY_LIMIT, "detail"), "detail")
    except SfxRequestError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise SfxRequestError(_failure_text("detail", error)) from None
    if not isinstance(payload, Mapping):
        raise SfxRequestError("openverse detail returned an unexpected response shape")
    if _result_id(payload.get("id")) != result_id:
        raise SfxRequestError("openverse detail returned a different item")
    row = _map_result(payload)
    if row is None:
        raise SfxRequestError(
            "openverse detail cannot be recorded (licence, filetype or download host refused)"
        )
    return row


def import_asset(result: dict) -> dict:
    """Download one chosen search result into MEDIA and record it with provenance.

    Returns ``{asset_id, file, licence, reused}``. Only ``result["id"]`` is read: the licence,
    provider, title, filetype and download URL are re-fetched from the API, so a hand-built body
    cannot record rights metadata the item does not have. Raises ``ValueError`` for an invalid id,
    :class:`SfxConfigError` for a half-set credential pair and :class:`SfxRequestError` for a
    refused/failed request.
    """
    if not isinstance(result, Mapping):
        raise ValueError("sfx result must be an object")
    result_id = _result_id(result.get("id"))
    row = _detail(result_id, _bearer_token())

    licence = _lab_licence(row["licence"])
    suffix = "." + str(row["filetype"]).lstrip(".")
    download = _download_url(row["url"])
    source_page = _source_page(row["source_page"], download)
    provider = _slug(row["provider"])
    prompt = _clean(row["title"], MAX_PROMPT_CHARS) or f"openverse {provider} {result_id}"
    seconds = _duration_ms(row["duration_ms"])
    model = f"openverse-{provider}"

    media = media_dir()
    try:
        media.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise SfxRequestError(
            f"sfx: cannot create the media directory ({type(error).__name__})"
        ) from None

    filename = f"sfx_{provider}_{result_id}{suffix}"
    destination = media / filename
    if destination.is_file():
        existing = _existing(filename)
        if existing is not None:
            asset_id, stored_licence = existing
            log.info("sfx: reusing asset %s (%s)", asset_id, filename)
            return {
                "asset_id": asset_id,
                "file": filename,
                # What the ledger says, not what this call would have written.
                "licence": stored_licence or licence,
                "reused": True,
            }

    # Never delete or overwrite a file this call did not create: the bytes land in a uniquely
    # named ``.part`` sibling (no shared temp between two concurrent imports of one result), the
    # row+provenance+usage transaction runs, and only then does ``os.replace`` publish the file.
    temp = destination.with_name(f"{destination.name}.{uuid.uuid4().hex[:8]}.part")
    asset_row_id = 0
    usage_row_id: Any = None
    try:
        _download_audio(download, temp)
        with tx(WS) as cur:
            cur.execute(INSERT_ASSET_SQL, (prompt, filename))
            asset_row_id = _row_id(cur.fetchone())
            provenance.record_asset(
                cur,
                asset_row_id,
                model=model,
                licence=licence,
                source_url=source_page,
                prompt=prompt,
            )
            cur.execute(
                INSERT_USAGE_SQL,
                (
                    WS,
                    USAGE_KIND,
                    USAGE_UNIT,
                    max(1, round(seconds / 1000)) if seconds else 0,
                    USAGE_PROVIDER,
                    model,
                ),
            )
            usage_row_id = _any_id(cur.fetchone())
        try:
            os.replace(temp, destination)
        except OSError as error:
            # The rename is the commit point for the file: undo the rows so nothing points at
            # a file that does not exist.
            try:
                with tx(WS) as cur:
                    if usage_row_id is not None:
                        cur.execute(DELETE_USAGE_SQL, (usage_row_id,))
                    cur.execute(DELETE_ASSET_SQL, (asset_row_id,))
            except Exception as cleanup_error:  # noqa: BLE001 - report, do not mask the cause
                log.error(
                    "sfx: could not undo asset %s after a failed publish (%s)",
                    asset_row_id, type(cleanup_error).__name__,
                )
            raise SfxRequestError(
                f"sfx: could not publish {filename} ({type(error).__name__})"
            ) from None
    except BaseException:
        _unlink(temp)
        raise

    log.info("sfx: imported %s %s as %s (asset row %s)", provider, result_id, filename, asset_row_id)
    return {"asset_id": asset_row_id, "file": filename, "licence": licence, "reused": False}


# --------------------------------------------------------------------------- status
def describe() -> dict[str, Any]:
    """Configuration snapshot: booleans and env *names* only, never credential values."""
    client_id = _env(CLIENT_ID_ENV)
    secret = _env(CLIENT_SECRET_ENV)
    return {
        "configured": True,  # usable right now: anonymous search needs no credential
        "requires_key": False,
        "auth": "client_credentials" if client_id and secret else "anonymous",
        "env_optional": [CLIENT_ID_ENV, CLIENT_SECRET_ENV],
        "endpoint": SEARCH_ENDPOINT,
        "licences": dict(LICENCE_MAP),
        "download_domains": list(ALLOWED_DOWNLOAD_HOSTS),
        "filetypes": sorted(AUDIO_SUFFIX),
        "max_download_bytes": MAX_DOWNLOAD_BYTES,
        "max_per_page": PER_PAGE_MAX,
        "notes": "Free Openverse audio API, anonymous by default. CC0/PDM/BY only; BY-SA/NC/ND "
                 "results are dropped because provenance.LICENCES has no row for them. Import "
                 "re-reads the item from the API, so rights metadata never comes from the caller.",
    }


__all__ = [
    "SEARCH_ENDPOINT",
    "CLIENT_ID_ENV",
    "CLIENT_SECRET_ENV",
    "LICENCE_MAP",
    "REQUESTED_LICENCES",
    "ALLOWED_DOWNLOAD_HOSTS",
    "AUDIO_SUFFIX",
    "MAX_DOWNLOAD_BYTES",
    "PER_PAGE_MAX",
    "SfxError",
    "SfxRequestError",
    "search",
    "import_asset",
    "describe",
    "media_dir",
]
