"""Stock photo adapters (Pexels and Pixabay) for CreatorOS Lite -- fail closed.

Two verbs, two very different levels of trust:

* :func:`search` asks the provider API for candidates and **downloads nothing**: it returns
  the documented result rows ``{provider, id, width, height, url, preview_url, photographer,
  licence, source_page}`` so a human/dashboard can choose. It raises
  :class:`StockUnavailable` (typed, and the message names the env variable) when the key for
  that provider is absent; a blank key counts as absent. No key is ever read from, or echoed
  into, a URL, a log line or an exception (Pexels sends it in an ``Authorization`` header,
  Pixabay -- as documented by Pixabay -- takes it as a query parameter, so Pixabay URLs are
  redacted before they can reach any message).
* :func:`import_asset` downloads exactly one already-chosen result into ``MEDIA`` and records
  it: ``asset`` row + provenance (``model=<provider>``, ``licence=pexels|pixabay``,
  ``source_url=<provider page>``, ``prompt_sha256`` of the query/title) in **one**
  transaction. It fails closed without the provider key too: an import is only meaningful for
  a provider this process is actually configured to use, and that keeps every stock path in
  the same fail-closed shape as ``providers.py``/``publisher.py``.

Download rules (untrusted URLs from an API response):

* scheme must be http(s), no ``user:password@`` userinfo;
* the host must be the provider's documented CDN -- ``images.pexels.com`` for Pexels and
  ``cdn.pixabay.com`` for Pixabay -- compared on whole DNS labels so
  ``images.pexels.com.evil.example`` is refused;
* response ``Content-Type`` must be ``image/*``, the body is capped at 25 MB
  (``Content-Length`` is checked first when present), and the response is streamed to a
  ``<name>.part`` sibling inside MEDIA, then ``os.replace``d into place. A failed import never
  leaves a partial file behind, and an import never deletes a file that predated it.

Tenancy: ``asset`` is the legacy table created by ``main.py``; it has no ``workspace_id``
column (see ``provenance.py``), so asset rows cannot be tenant-filtered. Every other write
(``usage_entry``/tenant tables) is workspace-scoped, and all SQL is parameterized -- no value
is ever interpolated into a statement.

Integration (``main.py``)::

    import stock as creator_stock
    results = creator_stock.search("pexels", "lighthouse at dusk")
    imported = creator_stock.import_asset("pexels", results[0])

The caller decides which provider to use (``providers.pick("stock_image")`` is the registry's
honest answer) and merges ``{"query": ...}`` into a result dict when it wants the search text
recorded as the asset prompt.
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
from collections.abc import Mapping
from typing import Any

import provenance
from db import WS, query, tx

# --------------------------------------------------------------------------- constants
#: Provider ids this adapter understands.
PROVIDERS: tuple[str, ...] = ("pexels", "pixabay")

#: Environment variable per provider. Names only -- values never leave this module.
KEY_ENV: dict[str, str] = {
    "pexels": "PEXELS_API_KEY",
    "pixabay": "PIXABAY_API_KEY",
}

#: Licence id recorded per provider (mirrors ``provenance.LICENCES``).
LICENCES: dict[str, str] = {
    "pexels": "pexels",
    "pixabay": "pixabay",
}

SEARCH_ENDPOINTS: dict[str, str] = {
    "pexels": "https://api.pexels.com/v1/search",
    "pixabay": "https://pixabay.com/api/",
}

#: The only hosts a download may come from: the documented image CDNs.
ALLOWED_DOWNLOAD_HOSTS: dict[str, tuple[str, ...]] = {
    "pexels": ("images.pexels.com",),
    "pixabay": ("cdn.pixabay.com",),
}

#: Hosts a provider *page* (source_url) may come from.
ALLOWED_PAGE_HOSTS: dict[str, tuple[str, ...]] = {
    "pexels": ("pexels.com", "www.pexels.com"),
    "pixabay": ("pixabay.com", "www.pixabay.com"),
}

NOTES: dict[str, str] = {
    "pexels": "Free API (200 requests/hour); key goes in the Authorization header.",
    "pixabay": "Free API; key goes in the query string (documented by Pixabay), "
               "so its URLs are redacted before any message.",
}

#: Hard cap for one downloaded image: 25 MB.
MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
#: Socket timeout, seconds.
SEARCH_TIMEOUT = 20.0
DOWNLOAD_TIMEOUT = 60.0
#: Metadata bodies are small; refuse anything absurd.
SEARCH_BODY_LIMIT = 2 * 1024 * 1024
#: Size of one ``response.read()`` while streaming.
READ_CHUNK = 64 * 1024
#: Query budget (Pexels/Pixabay both accept more, this keeps URLs sane).
MAX_QUERY_CHARS = 200
#: Prompt text stored on the asset row.
MAX_PROMPT_CHARS = 2000
#: Per-page bounds.
PER_PAGE_MIN = 1
PER_PAGE_MAX = 50
#: ``kind`` values that mean "a still photo". Video is deliberately out of scope here.
KINDS: tuple[str, ...] = ("photo", "image")
#: Saved image extension (the spec fixes the name, whatever the source subtype is).
IMAGE_SUFFIX = ".jpg"

USER_AGENT = "creatoros-lite/1.0"

# Self-contained logger (uvicorn configures uvicorn.* only), same reasoning as jobs.py.
log = logging.getLogger("stock")
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s stock: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False


# --------------------------------------------------------------------------- errors
class StockError(Exception):
    """Base class for every stock-adapter failure (typed, safe to catch at a route)."""


class StockUnavailable(StockError):
    """The provider cannot be used in this process: its API key is absent.

    ``env_names`` holds the environment variable names that would enable it (never a value);
    the message names them too, so an operator can act on the failure.
    """

    def __init__(self, provider: str, env_names: list[str] | tuple[str, ...]):
        self.provider = str(provider or "")
        self.env_names = (env_names,) if isinstance(env_names, str) else tuple(env_names)
        names = ", ".join(self.env_names) or "the provider API key"
        super().__init__(
            f"stock provider {self.provider or 'unknown'} is not configured; set {names}"
        )


class StockRequestError(StockError):
    """A provider request/download failed (network, HTTP, shape, size, content type)."""


# --------------------------------------------------------------------------- SQL
# The legacy ``asset`` table has no workspace_id (it predates tenancy); the statement is
# still executed through db.tx(WS), which pins the session tenant. Every value is bound.
SELECT_BRAND_SQL = "SELECT id FROM brand WHERE name = %s"

INSERT_ASSET_SQL = (
    "INSERT INTO asset (brand_id, prompt, file, width, height) "
    "VALUES (%s, %s, %s, %s, %s) RETURNING id"
)


# --------------------------------------------------------------------------- env / media
def media_dir() -> pathlib.Path:
    """MEDIA root: ``MEDIA_DIR`` (what main.py/compose set), then ``MEDIA``, then /media."""
    raw = os.environ.get("MEDIA_DIR") or os.environ.get("MEDIA") or "/media"
    return pathlib.Path(str(raw).strip() or "/media")


def _env(name: str) -> str:
    """Value of an env var, stripped; blank/missing is the empty string (never logged)."""
    return (os.environ.get(name) or "").strip()


def _require_key(provider: str) -> str:
    """Return the provider key or raise :class:`StockUnavailable` naming the env var."""
    value = _env(KEY_ENV[provider])
    if not value:
        raise StockUnavailable(provider, [KEY_ENV[provider]])
    return value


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
    """Collapse to one line and remove every configured key and URL query string.

    Both provider keys are scrubbed (regardless of the caller) so an accidental echo of one
    provider's key in the other's error path still cannot leak it.
    """
    scrubbed = _URL_RE.sub(lambda match: _safe_url(match.group(0)), str(text or ""))
    for name in KEY_ENV.values():
        value = _env(name)
        if value:
            scrubbed = scrubbed.replace(value, "***")
    return " ".join(scrubbed.split())


def _failure_text(provider: str, what: str, error: BaseException) -> str:
    """The only place a request failure becomes text (single line, keys redacted)."""
    if isinstance(error, urllib.error.HTTPError):
        code = int(getattr(error, "code", 0) or 0)
        detail = _scrub(str(getattr(error, "reason", "") or ""))
        suffix = f" ({detail})" if detail else ""
        return f"{provider} {what} failed with HTTP {code}{suffix}"
    if isinstance(error, urllib.error.URLError):
        reason = getattr(error, "reason", None)
        kind = type(reason).__name__ if reason is not None else "URLError"
        detail = _scrub(str(reason or ""))[:160]
        suffix = f": {detail}" if detail else ""
        return f"{provider} {what} failed ({kind}){suffix}"
    detail = _scrub(str(error))[:160]
    suffix = f": {detail}" if detail else ""
    return f"{provider} {what} failed ({type(error).__name__}){suffix}"


# --------------------------------------------------------------------------- HTTP plumbing
def _open(provider: str, url: str, headers: Mapping[str, str], *, timeout: float,
          what: str) -> Any:
    """One GET request; every transport failure becomes :class:`StockRequestError`."""
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        raise StockRequestError(_failure_text(provider, what, error)) from None
    except urllib.error.URLError as error:
        raise StockRequestError(_failure_text(provider, what, error)) from None
    except TimeoutError:
        raise StockRequestError(f"{provider} {what} timed out after {timeout:g}s") from None
    except (OSError, ValueError) as error:
        raise StockRequestError(_failure_text(provider, what, error)) from None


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


def _read_bounded(response: Any, limit: int, provider: str, what: str) -> bytes:
    """Read a whole (small) body, refusing anything over ``limit`` bytes."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = response.read(READ_CHUNK)
        if not chunk:
            break
        if not isinstance(chunk, (bytes, bytearray)):
            raise StockRequestError(f"{provider} {what} returned a non-binary body")
        total += len(chunk)
        if total > limit:
            raise StockRequestError(
                f"{provider} {what} response exceeds the {limit} byte cap"
            )
        chunks.append(bytes(chunk))
    return b"".join(chunks)


def _check_declared_size(response: Any, provider: str, what: str) -> None:
    """Refuse an oversized body before reading it when Content-Length says so."""
    declared = (_header(response, "Content-Length") or "").strip()
    if declared.isdigit() and int(declared) > MAX_DOWNLOAD_BYTES:
        raise StockRequestError(
            f"{provider} {what} is {int(declared)} bytes; the cap is {MAX_DOWNLOAD_BYTES}"
        )


def _stream_to_file(response: Any, destination: pathlib.Path, provider: str) -> int:
    """Stream the response to ``<destination>.part``, then atomically rename it."""
    temp = destination.with_name(destination.name + ".part")
    total = 0
    try:
        with open(temp, "wb") as handle:
            while True:
                chunk = response.read(READ_CHUNK)
                if not chunk:
                    break
                if not isinstance(chunk, (bytes, bytearray)):
                    raise StockRequestError(f"{provider} download returned a non-binary body")
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    raise StockRequestError(
                        f"{provider} download exceeds the {MAX_DOWNLOAD_BYTES} byte cap"
                    )
                handle.write(bytes(chunk))
        if total <= 0:
            raise StockRequestError(f"{provider} download returned an empty body")
        os.replace(temp, destination)
    except BaseException:
        _unlink(temp)
        raise
    return total


def _unlink(path: pathlib.Path) -> None:
    """Best effort removal of a partial artefact."""
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


# --------------------------------------------------------------------------- validation
def _provider(value: Any) -> str:
    """Normalise and validate a provider id; a caller bug raises ValueError."""
    text = value.strip().lower() if isinstance(value, str) else ""
    if text not in PROVIDERS:
        raise ValueError(f"unknown stock provider {value!r}; expected one of: {', '.join(PROVIDERS)}")
    return text


def _query_text(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("query must be a string")
    text = " ".join(value.split())
    if not text:
        raise ValueError("query must not be blank")
    if len(text) > MAX_QUERY_CHARS:
        raise ValueError(f"query is too long (max {MAX_QUERY_CHARS} characters)")
    return text


def _kind(value: Any) -> str:
    text = value.strip().lower() if isinstance(value, str) else ""
    if text not in KINDS:
        raise ValueError(
            f"unsupported stock kind {value!r}; this adapter serves stills only: "
            f"{', '.join(KINDS)}"
        )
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


def _provider_asset_id(value: Any) -> int:
    """Pexels/Pixabay ids are positive integers; refuse anything else (no path tricks)."""
    if isinstance(value, bool):
        raise ValueError("stock result id must be a positive integer")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        raise ValueError("stock result id must be a positive integer")
    if number <= 0:
        raise ValueError("stock result id must be a positive integer")
    return number


def _dimension(value: Any) -> int | None:
    """Width/height as a positive int, or None when the provider omitted it."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        return None
    return number if 0 < number <= 100_000 else None


def _photographer(value: Any) -> str:
    text = " ".join(str(value or "").split())
    return text[:100]


def _http_parts(value: Any) -> urllib.parse.SplitResult | None:
    """Parse an http(s) URL with no embedded credentials; None when unusable."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parts = urllib.parse.urlsplit(value.strip())
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    if parts.username or parts.password:
        return None
    return parts


def _host_allowed(host: str, allowed: tuple[str, ...]) -> bool:
    """Whole-label host comparison: ``evil-images.pexels.com`` is not ``images.pexels.com``."""
    candidate = (host or "").lower().rstrip(".")
    for entry in allowed:
        if candidate == entry or candidate.endswith("." + entry):
            return True
    return False


def _download_url(provider: str, value: Any) -> str:
    """Validate a download URL: http(s), no userinfo, provider CDN host only."""
    parts = _http_parts(value)
    if parts is None:
        raise ValueError("stock image url must be a plain http(s) URL")
    if not _host_allowed(parts.hostname or "", ALLOWED_DOWNLOAD_HOSTS[provider]):
        allowed = ", ".join(ALLOWED_DOWNLOAD_HOSTS[provider])
        raise ValueError(f"{provider} image url host is not allowed; expected {allowed}")
    return value.strip()


def _source_page(provider: str, value: Any, fallback: str) -> str:
    """The provider page for provenance; falls back to the (already validated) image URL."""
    parts = _http_parts(value)
    if parts is not None and _host_allowed(parts.hostname or "", ALLOWED_PAGE_HOSTS[provider]):
        return value.strip()
    return fallback


def _prompt_text(result: Mapping[str, Any], provider: str, asset_id: int) -> str:
    """Provenance prompt: the caller-supplied query/title, else a stable descriptive stub."""
    for key in ("query", "title"):
        value = result.get(key)
        if isinstance(value, str) and value.strip():
            text = " ".join(value.split())
            return text[:MAX_PROMPT_CHARS]
    return f"{provider} stock {asset_id}"


def _brand_id(brand: Any) -> int | None:
    """Resolve the optional brand *name* to its id before anything is downloaded."""
    if brand is None:
        return None
    if not isinstance(brand, str):
        raise ValueError("brand must be a string or None")
    name = " ".join(brand.split())
    if not name:
        raise ValueError("brand must not be blank")
    if len(name) > 200:
        raise ValueError("brand name is too long (max 200 characters)")
    rows = query(WS, SELECT_BRAND_SQL, (name,))
    if not rows:
        raise ValueError(f"unknown brand {name!r}")
    row = rows[0]
    value = row.get("id") if isinstance(row, Mapping) else row[0]
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError("brand lookup returned no usable id") from None


def _row_id(row: Any) -> int:
    """The id from an ``INSERT ... RETURNING id`` row (dict or tuple cursor)."""
    if row is None:
        raise StockRequestError("stock asset insert returned no id")
    value = row.get("id") if isinstance(row, Mapping) else row[0]
    try:
        asset_id = int(value)
    except (TypeError, ValueError):
        raise StockRequestError("stock asset insert returned no usable id") from None
    if asset_id <= 0:
        raise StockRequestError("stock asset insert returned no usable id")
    return asset_id


# --------------------------------------------------------------------------- search
def _search_url(provider: str, query: str, per_page: int, key: str) -> str:
    """Build the documented search URL (Pixabay's key rides in the query string by design)."""
    if provider == "pexels":
        params = urllib.parse.urlencode({"query": query, "per_page": per_page})
        return f"{SEARCH_ENDPOINTS[provider]}?{params}"
    params = urllib.parse.urlencode(
        {
            "key": key,
            "q": query,
            "per_page": per_page,
            "image_type": "photo",
            "safesearch": "true",
        }
    )
    return f"{SEARCH_ENDPOINTS[provider]}?{params}"


def _search_headers(provider: str, key: str) -> dict[str, str]:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if provider == "pexels":
        headers["Authorization"] = key
    return headers


def search(provider: str, query: str, kind: str = "photo", per_page: int = 10) -> list[dict]:
    """Search one provider and return result rows (images referenced by URL, nothing saved).

    Raises :class:`StockUnavailable` (naming the env var) without the provider key,
    ``ValueError`` for invalid arguments, and :class:`StockRequestError` for a failed
    request. Individual candidates whose download URL is not on the provider CDN are
    dropped rather than trusted.
    """
    provider_id = _provider(provider)
    key = _require_key(provider_id)
    text = _query_text(query)
    _kind(kind)
    count = _per_page(per_page)

    url = _search_url(provider_id, text, count, key)
    try:
        with _open(
            provider_id, url, _search_headers(provider_id, key),
            timeout=SEARCH_TIMEOUT, what="search",
        ) as response:
            status = _status(response)
            if status is not None and not 200 <= status < 300:
                raise StockRequestError(f"{provider_id} search failed with HTTP {status}")
            body = _read_bounded(response, SEARCH_BODY_LIMIT, provider_id, "search")
    except StockRequestError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise StockRequestError(_failure_text(provider_id, "search", error)) from None

    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise StockRequestError(f"{provider_id} search returned a non-JSON response") from None
    return _parse_results(provider_id, payload)


def _parse_results(provider: str, payload: Any) -> list[dict]:
    if not isinstance(payload, Mapping):
        raise StockRequestError(f"{provider} search returned an unexpected response shape")
    items = payload.get("photos") if provider == "pexels" else payload.get("hits")
    if not isinstance(items, list):
        raise StockRequestError(f"{provider} search returned an unexpected response shape")
    results: list[dict] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        mapped = _map_pexels(item) if provider == "pexels" else _map_pixabay(item)
        if mapped is not None:
            results.append(mapped)
    return results


def _map_pexels(item: Mapping[str, Any]) -> dict | None:
    try:
        asset_id = _provider_asset_id(item.get("id"))
    except ValueError:
        return None
    src = item.get("src") if isinstance(item.get("src"), Mapping) else {}
    full = src.get("original") or src.get("large2x") or src.get("large") or src.get("medium")
    try:
        url = _download_url("pexels", full)
    except ValueError:
        return None
    try:
        preview = _download_url(
            "pexels", src.get("medium") or src.get("large") or src.get("small") or src.get("tiny")
        )
    except ValueError:
        preview = url
    return {
        "provider": "pexels",
        "id": asset_id,
        "width": _dimension(item.get("width")),
        "height": _dimension(item.get("height")),
        "url": url,
        "preview_url": preview,
        "photographer": _photographer(item.get("photographer")),
        "licence": LICENCES["pexels"],
        "source_page": _source_page("pexels", item.get("url"), url),
    }


def _map_pixabay(item: Mapping[str, Any]) -> dict | None:
    try:
        asset_id = _provider_asset_id(item.get("id"))
    except ValueError:
        return None
    full = item.get("largeImageURL") or item.get("webformatURL")
    try:
        url = _download_url("pixabay", full)
    except ValueError:
        return None
    try:
        preview = _download_url(
            "pixabay", item.get("previewURL") or item.get("webformatURL") or full
        )
    except ValueError:
        preview = url
    return {
        "provider": "pixabay",
        "id": asset_id,
        "width": _dimension(item.get("imageWidth")),
        "height": _dimension(item.get("imageHeight")),
        "url": url,
        "preview_url": preview,
        "photographer": _photographer(item.get("user")),
        "licence": LICENCES["pixabay"],
        "source_page": _source_page("pixabay", item.get("pageURL"), url),
    }


# --------------------------------------------------------------------------- import
def _download_image(provider: str, url: str, destination: pathlib.Path) -> int:
    """Download one validated CDN URL to ``destination`` (temp file + rename)."""
    headers = {"Accept": "image/*", "User-Agent": USER_AGENT}
    try:
        with _open(
            provider, url, headers, timeout=DOWNLOAD_TIMEOUT, what="download"
        ) as response:
            status = _status(response)
            if status is not None and not 200 <= status < 300:
                raise StockRequestError(f"{provider} download failed with HTTP {status}")
            content_type = _content_type(response)
            if not content_type.startswith("image/"):
                shown = content_type or "missing"
                raise StockRequestError(
                    f"{provider} download refused: content-type {shown!r} is not image/*"
                )
            _check_declared_size(response, provider, "download")
            return _stream_to_file(response, destination, provider)
    except StockRequestError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise StockRequestError(_failure_text(provider, "download", error)) from None


def import_asset(provider: str, result: dict, brand: str | None = None) -> dict:
    """Download one chosen search result into MEDIA and record it with provenance.

    Returns ``{asset_id, file, licence}``. The licence is derived from the provider and never
    taken from the untrusted result dict. The ``asset`` INSERT and the provenance UPDATE run
    in one transaction, after the download finished (no DB connection is held during the
    network call). Raises :class:`StockUnavailable` without the provider key, ``ValueError``
    for invalid input and :class:`StockRequestError` for a refused/failed download.
    """
    provider_id = _provider(provider)
    _require_key(provider_id)
    licence = LICENCES[provider_id]

    if not isinstance(result, Mapping):
        raise ValueError("stock result must be an object")
    claimed_provider = result.get("provider")
    if claimed_provider is not None and _provider(claimed_provider) != provider_id:
        raise ValueError("stock result belongs to a different provider")
    asset_id = _provider_asset_id(result.get("id"))
    download = _download_url(provider_id, result.get("url"))
    source_page = _source_page(provider_id, result.get("source_page"), download)
    prompt = _prompt_text(result, provider_id, asset_id)
    width = _dimension(result.get("width"))
    height = _dimension(result.get("height"))
    brand_id = _brand_id(brand)

    media = media_dir()
    try:
        media.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise StockRequestError(
            f"stock: cannot create the media directory ({type(error).__name__})"
        ) from None

    filename = f"stock_{provider_id}_{asset_id}{IMAGE_SUFFIX}"
    destination = media / filename
    # Never delete a file this call did not create (a re-import may replace it).
    existed = destination.exists()
    downloaded = False
    asset_row_id = 0
    try:
        _download_image(provider_id, download, destination)
        downloaded = True
        with tx(WS) as cur:
            cur.execute(INSERT_ASSET_SQL, (brand_id, prompt, filename, width, height))
            asset_row_id = _row_id(cur.fetchone())
            provenance.record_asset(
                cur,
                asset_row_id,
                model=provider_id,
                licence=licence,
                source_url=source_page,
                prompt=prompt,
            )
    except BaseException:
        if downloaded and not existed:
            _unlink(destination)
        raise

    log.info(
        "stock: imported %s asset %s as %s (asset row %s)",
        provider_id, asset_id, filename, asset_row_id,
    )
    return {"asset_id": asset_row_id, "file": filename, "licence": licence}


# --------------------------------------------------------------------------- status
def describe() -> dict[str, dict[str, Any]]:
    """Per-provider configuration snapshot: booleans and env *names* only, never values."""
    table: dict[str, dict[str, Any]] = {}
    for provider_id in PROVIDERS:
        table[provider_id] = {
            "configured": bool(_env(KEY_ENV[provider_id])),
            "env_required": [KEY_ENV[provider_id]],
            "licence": LICENCES[provider_id],
            "kind": "photo",
            "endpoint": SEARCH_ENDPOINTS[provider_id],
            "download_domains": list(ALLOWED_DOWNLOAD_HOSTS[provider_id]),
            "max_download_bytes": MAX_DOWNLOAD_BYTES,
            "notes": NOTES[provider_id],
        }
    return table


__all__ = [
    "PROVIDERS",
    "KEY_ENV",
    "LICENCES",
    "ALLOWED_DOWNLOAD_HOSTS",
    "ALLOWED_PAGE_HOSTS",
    "MAX_DOWNLOAD_BYTES",
    "SEARCH_TIMEOUT",
    "DOWNLOAD_TIMEOUT",
    "IMAGE_SUFFIX",
    "KINDS",
    "StockError",
    "StockUnavailable",
    "StockRequestError",
    "search",
    "import_asset",
    "describe",
    "media_dir",
]
