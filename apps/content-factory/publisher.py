"""Publisher adapters and the publication state machine for CreatorOS Lite (week 2, module B).

One job kind (``publish``) drives one publication row through::

    scheduled --dispatch--> dispatching --adapter--> processing --readback--> confirmed
                               |                      |
                               |                      +--> failed   (terminal or backoff)
                               +--> failed  (retryable: jobs.py applies exponential backoff)
                               +--> unknown (outcome not determinable: NEVER blind-retried)

Rules this module keeps:

* no network in tests: the adapter is selected through :func:`get_publisher` and a test can
  replace it; :class:`DryRunPublisher` (``PUBLISH_DRY_RUN=1``) is the only credential-free path
  and it *never* claims a post was published (its ``get_status`` is ``'processing'`` forever);
* fail closed: :class:`BufferPublisher` without ``BUFFER_TOKEN`` raises
  ``PublishError(retryable=False)`` before any connection is attempted;
* no blind retries: a ``create_post`` POST is attempted exactly once per ``handle_publish`` call.
  When a write's outcome cannot be determined (timeout, 5xx, unparseable response) the row is
  set to ``'unknown'`` and the handler returns instead of raising - a human reconciles it;
* retryable errors are stored on the row (``last_error`` prefixed ``retryable:``) and re-raised so
  ``jobs.py`` applies its backoff; a retry may then dispatch the same ``'failed'`` row again,
  a permanently failed / unknown row is refused;
* every SQL statement is parameterized and carries ``workspace_id = %s``; no DDL;
* tokens, payloads and post text are never logged. ``last_error`` is credential-scrubbed and
  truncated to ``ERROR_CHARS``.

``handle_publish`` is registered with the job queue on import, so the integrator only has to
``import publisher`` once after ``jobs.py`` is imported (and delete ``jobs.publish``'s stub
registration there). ``main.py`` needs no other change for the worker path.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import socket
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from typing import Protocol, runtime_checkable

import approval
import jobs
import postiz
from db import execute, query, tx, WS

# --------------------------------------------------------------------------------------------
# Constants and logging
# --------------------------------------------------------------------------------------------

#: Environment flag that selects :class:`DryRunPublisher` instead of Buffer.
DRY_RUN_ENV = "PUBLISH_DRY_RUN"
SELFTEST_DRY_RUN_ONLY = "selftest_dry_run_only"
#: Environment variable holding the Buffer API key. Never logged, never stored in a row.
BUFFER_TOKEN_ENV = "BUFFER_TOKEN"
#: Buffer's single GraphQL endpoint; override with ``BUFFER_API_URL`` for a compatible proxy.
BUFFER_ENDPOINT_ENV = "BUFFER_API_URL"
BUFFER_DEFAULT_ENDPOINT = "https://api.buffer.com"
#: Optional fallback channel id when the publication row / content meta do not carry one.
BUFFER_CHANNEL_ENV = "BUFFER_CHANNEL_ID"
#: Per-request HTTP timeout, seconds. Overridable for slow networks.
HTTP_TIMEOUT_ENV = "PUBLISH_HTTP_TIMEOUT"
HTTP_TIMEOUT_S = 20.0

#: ``publication.last_error`` is truncated to this many characters.
ERROR_CHARS = 500
#: A retryable failure carries this prefix so a later attempt can tell it apart from a terminal
#: failure (jobs.py has already retried non-retryable rows by the time this matters).
RETRYABLE_PREFIX = "retryable: "

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_TERMINAL_STATES = frozenset({"confirmed"})
_IN_FLIGHT_STATES = frozenset({"dispatching", "processing"})

# Self-contained logger (uvicorn does not configure application loggers), same reasoning as
# jobs.py. Only ids, states and scrubbed error text are ever emitted here.
log = logging.getLogger("publisher")
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s publisher: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False


# --------------------------------------------------------------------------------------------
# Errors and the adapter protocol
# --------------------------------------------------------------------------------------------


class PublishError(Exception):
    """A publish attempt that did not produce a usable result.

    ``retryable`` - the attempt is safe to retry after a backoff (the caller, jobs.py, re-raises).
    ``unknown``   - the outcome could not be determined: the handler stores ``state='unknown'``
                    and does *not* re-raise, because retrying could post twice.
    """

    def __init__(self, message: str = "", *, retryable: bool = False, unknown: bool = False,
                 owner_retry_safe: bool = False):
        super().__init__(_scrub(" ".join(str(message).split())))
        self.retryable = bool(retryable)
        self.unknown = bool(unknown)
        self.owner_retry_safe = bool(owner_retry_safe)

    def __repr__(self) -> str:  # never render a payload/token through a generic repr
        return f"{type(self).__name__}(retryable={self.retryable}, unknown={self.unknown})"


@runtime_checkable
class Publisher(Protocol):
    """The only surface the state machine may rely on.

    ``create_post`` performs the write exactly once and returns
    ``{"provider_id": str, "url": str | None, "state": "processing" | "published"}``.
    ``get_status`` is a read used for readback and returns
    ``"processing" | "published" | "failed" | "unknown"``.
    """

    def create_post(self, payload: dict) -> dict: ...

    def get_status(self, provider_id: str) -> str: ...


def dry_run_enabled() -> bool:
    """True when ``PUBLISH_DRY_RUN`` asks for the credential-free adapter."""
    return (os.environ.get(DRY_RUN_ENV) or "").strip().lower() in _TRUE_VALUES


def get_publisher() -> Publisher:
    """Select the adapter: dry-run when configured, Buffer otherwise (fails closed).

    Tests replace this function (``publisher.get_publisher``) instead of touching the network.
    """
    if dry_run_enabled():
        return DryRunPublisher()
    return BufferPublisher()


# --------------------------------------------------------------------------------------------
# Small helpers (no secrets, no payloads in output)
# --------------------------------------------------------------------------------------------


def _scrub(text: str) -> str:
    """Remove the configured Buffer token from ``text`` in case an error echoes it."""
    for name in (BUFFER_TOKEN_ENV, "TELEGRAM_BOT_TOKEN", "POSTIZ_API_KEY"):
        token = (os.environ.get(name) or "").strip()
        if token and token in text:
            text = text.replace(token, "***")
    return text


def _error_text(error: BaseException, retryable: bool = False) -> str:
    """Single-line, token-scrubbed, truncated description stored in ``last_error``."""
    try:
        message = f"{type(error).__name__}: {error}"
    except Exception:  # noqa: BLE001 - a broken __str__ must not break the handler
        message = type(error).__name__
    text = " ".join(_scrub(message).split())[:ERROR_CHARS]
    return f"{RETRYABLE_PREFIX}{text}" if retryable else text


def _iso(value) -> str | None:
    """Render a DB timestamp (datetime or str) as an ISO-8601 string for an adapter payload."""
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    text = str(value).strip()
    return text or None


def _publication_id(payload: dict) -> str:
    """Validate the job payload ``{"publication_id": "<uuid>"}``; never echoes the payload."""
    if not isinstance(payload, dict):
        raise ValueError("publish payload must be an object")
    raw = payload.get("publication_id")
    if isinstance(raw, uuid.UUID):
        return str(raw)
    if not isinstance(raw, str):
        raise ValueError("publish payload publication_id must be a string")
    publication_id = raw.strip()
    if not publication_id:
        raise ValueError("publish payload is missing publication_id")
    if len(publication_id) > 100:
        raise ValueError("publish payload publication_id is not a valid id")
    return publication_id


VIDEO_EXT = (".mp4", ".mov", ".webm")


def _public_urls(names, meta: dict | None = None) -> list[str]:
    """Public R2 URLs for every media file, or [] = keep the Telegram hand-off.

    All or nothing, and only when the owner switched it on (PUBLISH_MEDIA_VIA=r2): every file
    must exist and be an image or video BEFORE anything is uploaded, reels stay on the hand-off
    (their MP4 is not an attached asset, so Buffer would get the still), and if any upload
    fails the ones already made are deleted again.
    """
    import pathlib
    import publicmedia
    if not publicmedia.switched_on():
        return []
    meta = meta if isinstance(meta, dict) else {}
    if meta.get("format") == "reel" or meta.get("render"):
        return []
    root = pathlib.Path(os.environ.get("MEDIA_DIR") or "/media").resolve()
    files = []
    for name in names:
        f = (root / str(name)).resolve()
        if root not in f.parents or not f.is_file() or not publicmedia.supported(f):
            return []
        files.append(f)
    urls: list[str] = []
    try:
        for f in files:
            urls.append(publicmedia.upload(f))
    except Exception as error:  # noqa: BLE001 - roll back, then fall back to the hand-off
        for url in urls:
            publicmedia.delete(publicmedia.key_of(url))
        log.warning("publish: public media upload failed (%s); using Telegram hand-off", type(error).__name__)
        return []
    return urls


def _adapter_payload(row: dict) -> dict:
    """Build the content dict handed to ``Publisher.create_post`` (no token, no secrets)."""
    title = str(row.get("title") or "")
    script = str(row.get("script") or "")
    return {
        "publication_id": str(row.get("id") or ""),
        "content_version_id": str(row.get("content_version_id") or ""),
        "approval_id": str(row["approval_id"]) if row.get("approval_id") else None,
        "channel": str(row.get("channel") or ""),
        "title": title,
        "script": script,
        # Buffer wants one body of text; the script is the post, the title is the fallback.
        "text": (script or title).strip(),
        "asset_ids": list(row.get("asset_ids") or []),
        "media_files": [str(f) for f in row.get("media_files") or [] if f],
        "meta": row.get("meta") if isinstance(row.get("meta"), dict) else {},
        "due_at": _iso(row.get("due_at")),
        "snapshot_sha256": row.get("snapshot_sha256"),
        "brand_id": row.get("brand_id"),
        "brand_channels": row.get("brand_channels") if isinstance(row.get("brand_channels"), dict) else {},
        "brand_count": int(row.get("brand_count") or 0),
    }


def _submit_postiz(payload: dict, account_id: str) -> dict:
    network = SERVICE_ALIASES.get(payload["channel"].lower(), payload["channel"].lower())
    names = payload["media_files"]
    if len(names) != len(payload["asset_ids"]):
        raise PublishError("An approved attachment is unavailable. Review the post again.")
    if payload["meta"].get("format") == "reel" or payload["meta"].get("render"):
        raise PublishError("Use the existing Telegram handoff for reels.")
    if network == "instagram":
        raise PublishError("Postiz Instagram requires a public media URL. Choose the existing Buffer route.")
    root = Path(os.environ.get("MEDIA_DIR") or "/media").resolve()
    paths = [(root / name).resolve() for name in names]
    if any(root not in path.parents or not path.is_file() for path in paths):
        raise PublishError("An approved attachment is unavailable. Review the post again.")
    try:
        account = next((channel for channel in postiz.list_channels() if channel["id"] == account_id), None)
        if not account or postiz.PROVIDER_NETWORKS.get(account["service"]) != network:
            raise PublishError("The approved Postiz account is unavailable for this network.")
        images = [postiz.upload_media(path) for path in paths]
        provider_id = postiz.create_post(account_id, account["service"], payload["text"], images)
    except postiz.PostizSubmissionUnknown as error:
        raise PublishError(str(error), unknown=True) from None
    except postiz.PostizError as error:
        raise PublishError(str(error)) from None
    return {"provider_id": f"postiz:{provider_id}", "state": "processing"}


# --------------------------------------------------------------------------------------------
# SQL (parameterized, every statement workspace-scoped)
# --------------------------------------------------------------------------------------------

LOAD_SQL = """
SELECT p.id,
       p.content_version_id,
       p.approval_id,
       p.channel,
       p.state,
       p.due_at,
       p.provider_id,
       p.external_url,
       p.snapshot_sha256,
       p.attempts,
       p.last_error,
       c.title,
       c.script,
       c.channel AS content_channel,
       c.asset_ids,
       c.meta,
       ARRAY(SELECT a.file FROM asset AS a
              WHERE a.id = ANY(c.asset_ids) AND a.status <> 'rejected'  -- covered by the post's approved snapshot (asset_ids)
              ORDER BY array_position(c.asset_ids, a.id)) AS media_files,
       c.brand_id,
       -- to_jsonb(b) so a database without brand.plan yet still loads (column added at startup)
       (SELECT to_jsonb(b) -> 'plan' -> 'buffer_channels' FROM brand AS b WHERE b.id = c.brand_id)
         AS brand_channels,
       (SELECT to_jsonb(b) -> 'plan' -> 'postiz_channels' FROM brand AS b WHERE b.id = c.brand_id)
         AS postiz_channels,
       (SELECT count(*) FROM brand) AS brand_count
FROM publication AS p
JOIN content_version AS c
  ON c.id = p.content_version_id
 AND c.workspace_id = p.workspace_id
WHERE p.workspace_id = %s::uuid
  AND p.id = %s::uuid
"""

# Atomic scheduled->dispatching claim. A retryable previous failure may be re-dispatched;
# anything else (in flight, confirmed, terminal failure, unknown) is refused in Python first.
CLAIM_SQL = """
UPDATE publication
SET state = 'dispatching',
    attempts = attempts + 1,
    last_error = NULL,
    updated_at = now()
WHERE workspace_id = %s::uuid
  AND id = %s::uuid
  AND (state = 'scheduled' OR (state = 'failed' AND last_error LIKE %s))
  AND owner_retry_used = %s
RETURNING id, state
"""

FAIL_SQL = """
UPDATE publication
SET state = 'failed',
    last_error = %s,
    owner_retry_safe = %s,
    updated_at = now()
WHERE workspace_id = %s::uuid
  AND id = %s::uuid
  AND state = 'dispatching'
"""

UNKNOWN_SQL = """
UPDATE publication
SET state = 'unknown',
    last_error = %s,
    updated_at = now()
WHERE workspace_id = %s::uuid
  AND id = %s::uuid
  AND state = 'dispatching'
"""

SUCCESS_SQL = """
UPDATE publication
SET state = %s,
    provider_id = %s,
    external_url = COALESCE(%s, external_url),
    last_error = NULL,
    confirmed_at = CASE WHEN %s::boolean THEN now() ELSE confirmed_at END,
    updated_at = now()
WHERE workspace_id = %s::uuid
  AND id = %s::uuid
  AND state = 'dispatching'
"""

READBACK_LOOKUP_SQL = """
SELECT id, state, provider_id
FROM publication
WHERE workspace_id = %s::uuid
  AND provider_id = %s
ORDER BY created_at DESC
LIMIT 1
"""

READBACK_CONFIRM_SQL = """
UPDATE publication
SET state = 'confirmed',
    external_url = COALESCE(%s, external_url),
    last_error = NULL,
    confirmed_at = now(),
    updated_at = now()
WHERE workspace_id = %s::uuid
  AND id = %s::uuid
  AND state = 'processing'
"""

READBACK_FAIL_SQL = """
UPDATE publication
SET state = 'failed',
    last_error = %s,
    updated_at = now()
WHERE workspace_id = %s::uuid
  AND id = %s::uuid
  AND state = 'processing'
"""

READBACK_UNKNOWN_SQL = """
UPDATE publication
SET state = 'unknown',
    last_error = %s,
    updated_at = now()
WHERE workspace_id = %s::uuid
  AND id = %s::uuid
  AND state <> 'unknown'
"""


# --------------------------------------------------------------------------------------------
# Dry-run adapter - the credential-free path the lab uses until a Buffer key exists
# --------------------------------------------------------------------------------------------


class DryRunPublisher:
    """Credential-free adapter selected by ``PUBLISH_DRY_RUN=1``.

    ``create_post`` returns a synthetic ``dryrun:<uuid>`` provider id and ``'processing'``;
    ``handle_publish`` therefore stores the publication as ``state='processing'`` and never
    ``'confirmed'``. ``get_status`` answers ``'processing'`` forever, so even a readback can
    never claim the post was published. This is deliberate: dry-run proves the whole state
    machine without lying about a publication.
    """

    def create_post(self, payload: dict) -> dict:  # noqa: ARG002 - payload unused by design
        return {
            "provider_id": f"dryrun:{uuid.uuid4()}",
            "url": None,
            "state": "processing",
        }

    def get_status(self, provider_id: str) -> str:  # noqa: ARG002 - always in flight
        return "processing"


# --------------------------------------------------------------------------------------------
# Buffer adapter (GraphQL, fail closed, exactly one POST per create_post call)
# --------------------------------------------------------------------------------------------

CREATE_POST_MUTATION = """
mutation CreatePost($input: CreatePostInput!) {
  createPost(input: $input) {
    __typename
    ... on PostActionSuccess {
      post { id status dueAt sentAt externalLink }
    }
    ... on InvalidInputError { message }
    ... on LimitReachedError { message }
    ... on UnauthorizedError { message }
    ... on NotFoundError { message }
    ... on UnexpectedError { message }
    ... on RestProxyError { message }
  }
}
"""

# The account's organization id is the key channels are grouped by.
ACCOUNT_ORGANIZATIONS_QUERY = """
query {
  account {
    organizations { id name }
  }
}
"""

CHANNELS_QUERY = """
query Channels($organizationId: OrganizationId!) {
  channels(input: { organizationId: $organizationId }) {
    id
    service
    displayName
    isDisconnected
  }
}
"""

# Platform name (ours) -> Buffer service name.
SERVICE_ALIASES = {
    "x": "twitter",
    "twitter": "twitter",
    "instagram": "instagram",
    "linkedin": "linkedin",
    "youtube": "youtube",
    "facebook": "facebook",
    "tiktok": "tiktok",
    "threads": "threads",
    "bluesky": "bluesky",
    "pinterest": "pinterest",
    "mastodon": "mastodon",
}

GET_POST_QUERY = """
query GetPost {
  post(input: { id: %s }) {
    id
    status
    sentAt
    externalLink
  }
}
"""

_GRAPHQL_PUBLISHED = frozenset({"sent"})
_GRAPHQL_PROCESSING = frozenset({"scheduled", "sending"})
_GRAPHQL_FAILED = frozenset({"error", "draft"})
# Buffer asks the owner/team for approval: nothing was sent, and retrying would not help.
_GRAPHQL_NEEDS_APPROVAL = frozenset({"needs_approval"})


class BufferPublisher:
    """Buffer GraphQL adapter (https://api.buffer.com), personal API key auth.

    A key is supplied through ``BUFFER_TOKEN``. Missing/blank key fails closed with
    ``PublishError(retryable=False)`` before any socket is opened. ``create_post`` performs one
    HTTP POST and never retries internally; ambiguity is reported as ``unknown`` instead.

    Channel mapping: ``publication.channel`` (or, in order, the adapter payload's
    ``buffer_channel_id`` / ``meta.buffer_channel_id`` / ``BUFFER_CHANNEL_ID``) must hold the
    Buffer channel id; a channel *name* is not a valid id and Buffer rejects it, which surfaces
    as a non-retryable failure rather than a guess. Media: ``payload["image_urls"]`` (publicly
    reachable URLs) is forwarded as Buffer image assets; legacy ``asset_ids`` are not resolvable
    to public URLs here and are ignored.
    """

    def __init__(self, token: str | None = None, endpoint: str | None = None,
                 timeout: float | None = None):
        if token is None:
            token = os.environ.get(BUFFER_TOKEN_ENV) or ""
        self._token = str(token).strip()
        configured = endpoint or os.environ.get(BUFFER_ENDPOINT_ENV) or BUFFER_DEFAULT_ENDPOINT
        self._endpoint = str(configured).strip() or BUFFER_DEFAULT_ENDPOINT
        try:
            timeout = float(timeout if timeout is not None
                            else (os.environ.get(HTTP_TIMEOUT_ENV) or HTTP_TIMEOUT_S))
        except (TypeError, ValueError):
            timeout = HTTP_TIMEOUT_S
        self._timeout = timeout

    # -- seam for tests: the only code that touches the network ---------------------------
    def _graphql(self, query_text: str, variables: dict | None, *, write: bool) -> dict:
        """POST one GraphQL request and return the decoded body. Never retries.

        ``write=True`` means the request may create state on Buffer's side, so ambiguous
        transport failures are raised as ``unknown`` (the state machine must not retry).
        """
        self._require_token()
        body = json.dumps(
            {"query": query_text, "variables": variables or {}},
            separators=(",", ":"),
        ).encode("utf-8")
        request = urllib.request.Request(
            self._endpoint,
            data=body,
            method="POST",
            headers={
                # The credential lives only in this header: never in a URL, log or row.
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "creatoros-lite/1.0",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as e:
            code = int(getattr(e, "code", 0) or 0)
            if code in (401, 403):
                raise PublishError(
                    f"Buffer rejected the API key (HTTP {code}); set a fresh BUFFER_TOKEN.",
                    retryable=False,
                ) from None
            if code == 429:
                # Rate limited: the mutation was not executed, so a backoff is safe.
                raise PublishError(
                    "Buffer rate limited the request (HTTP 429).", retryable=True
                ) from None
            if code == 408:
                if write:
                    raise PublishError(
                        "Buffer request timed out (HTTP 408); the post may or may not exist.",
                        unknown=True,
                    ) from None
                raise PublishError("Buffer read timed out (HTTP 408).", retryable=True) from None
            if 400 <= code < 500:
                raise PublishError(
                    f"Buffer rejected the request (HTTP {code}); see the API docs.",
                    retryable=False,
                ) from None
            raise PublishError(
                f"Buffer returned HTTP {code} for {'a write' if write else 'a read'}; "
                "outcome not determined.",
                retryable=not write,
                unknown=write,
            ) from None
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", e)
            if isinstance(reason, (socket.gaierror, ConnectionRefusedError)):
                # Nothing reached Buffer: safe to retry.
                raise PublishError(
                    "Could not connect to Buffer (DNS or connection refused).", retryable=True
                ) from None
            if write:
                raise PublishError(
                    "Buffer request failed in transit; the post may or may not exist.", unknown=True
                ) from None
            raise PublishError("Buffer read failed in transit.", retryable=True) from None
        except (TimeoutError, socket.timeout):
            if write:
                raise PublishError(
                    "Buffer request timed out; the post may or may not exist.", unknown=True
                ) from None
            raise PublishError("Buffer read timed out.", retryable=True) from None
        except OSError as e:
            if write:
                raise PublishError(
                    f"Buffer request failed in transit ({type(e).__name__}); outcome not determined.",
                    unknown=True,
                ) from None
            raise PublishError("Buffer read failed in transit.", retryable=True) from None

        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise PublishError(
                "Buffer returned a non-JSON response; outcome not determined.", unknown=True
            ) from None
        if not isinstance(decoded, dict):
            raise PublishError(
                "Buffer returned an unexpected response shape; outcome not determined.",
                unknown=True,
            ) from None
        errors = decoded.get("errors")
        if errors:
            details = []
            for item in errors if isinstance(errors, list) else [errors]:
                if isinstance(item, dict) and item.get("message"):
                    details.append(str(item["message"]))
                elif item:
                    details.append(str(item))
            message = _scrub("; ".join(details))[:300] or "unspecified GraphQL error"
            # A GraphQL-level error means the mutation was not executed: terminal, not unknown.
            raise PublishError(f"Buffer GraphQL error: {message}", retryable=False)
        return decoded

    def _require_token(self) -> None:
        if not self._token:
            raise PublishError(
                "BUFFER_TOKEN is not configured; Buffer publishing is disabled (fail closed). "
                "Set BUFFER_TOKEN or use PUBLISH_DRY_RUN=1.",
                retryable=False,
            )

    def _channel_id(self, payload: dict) -> str:
        """Resolve the Buffer channel id.

        Order: an explicit id in the payload/meta, BUFFER_CHANNEL_ID, a per-platform
        BUFFER_CHANNEL_<PLATFORM> override, then a lookup of the account's channels matched
        by service (x -> twitter). A platform *name* is never sent as a channel id.
        """
        meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
        channel_name = str(payload.get("channel") or "").strip().lower()
        for candidate in (payload.get("buffer_channel_id"), meta.get("buffer_channel_id")):
            value = str(candidate or "").strip()
            if value:
                return value
        # Per brand: the brand's own channel for this network (set on the Brands page).
        mapped = str((payload.get("brand_channels") or {}).get(SERVICE_ALIASES.get(channel_name, channel_name)) or
                     (payload.get("brand_channels") or {}).get(channel_name) or "").strip()
        if mapped:
            return mapped
        # With more than one brand, a network-wide fallback could post to another brand's
        # account: refuse instead of guessing (never retried; fix the brand's channel ids).
        if int(payload.get("brand_count") or 0) > 1:
            raise PublishError(
                f"brand {payload.get('brand_id') or '?'} has no Buffer channel for "
                f"{channel_name or 'this network'}; set it on the Brands page", retryable=False)
        value = str(os.environ.get(BUFFER_CHANNEL_ENV) or "").strip()
        if value:
            return value
        if channel_name:
            override = os.environ.get("BUFFER_CHANNEL_" + channel_name.upper().replace("-", "_"))
            if str(override or "").strip():
                return str(override).strip()
        return self._discover_channel_id(channel_name)

    def _organization_id(self) -> str:
        configured = str(os.environ.get("BUFFER_ORGANIZATION_ID") or "").strip()
        if configured:
            return configured
        decoded = self._graphql(ACCOUNT_ORGANIZATIONS_QUERY, None, write=False)
        organizations = ((decoded.get("data") or {}).get("account") or {}).get("organizations") or []
        for org in organizations:
            value = str((org or {}).get("id") or "").strip()
            if value:
                return value
        raise PublishError(
            "No Buffer organization found for this API key; set BUFFER_ORGANIZATION_ID.",
            retryable=False,
        )

    def list_channels(self) -> list[dict]:
        organization_id = self._organization_id()
        decoded = self._graphql(CHANNELS_QUERY, {"organizationId": organization_id}, write=False)
        data = decoded.get("data")
        channels = data.get("channels") if isinstance(data, dict) else None
        if not isinstance(channels, list) or any(not isinstance(channel, dict) for channel in channels):
            raise PublishError("Buffer returned an invalid channel list.", retryable=True)
        return channels

    def _discover_channel_id(self, channel_name: str) -> str:
        """Pick the Buffer channel whose service matches the content channel."""
        if not channel_name:
            raise PublishError(
                "No Buffer channel id: set content channel, content_version.meta.buffer_channel_id, "
                "BUFFER_CHANNEL_ID or BUFFER_CHANNEL_<PLATFORM>.",
                retryable=False,
            )
        wanted = SERVICE_ALIASES.get(channel_name, channel_name)
        channels = self.list_channels()
        matches = [
            channel
            for channel in channels
            if str((channel or {}).get("service") or "").lower() == wanted
            and not (channel or {}).get("isDisconnected")
        ]
        if not matches:
            available = sorted(
                {
                    f"{str((channel or {}).get('service') or '?')}:{str((channel or {}).get('displayName') or '')}"
                    for channel in channels
                }
            )
            raise PublishError(
                f"No connected Buffer channel for service {wanted!r}. "
                f"Available: {', '.join(available) or 'none'}. Connect it in Buffer or set "
                f"BUFFER_CHANNEL_{channel_name.upper().replace('-', '_')}.",
                retryable=False,
            )
        return str(matches[0].get("id") or "").strip()

    def create_post(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise PublishError("Buffer publisher payload must be an object.", retryable=False)
        self._require_token()

        text = str(payload.get("text") or payload.get("script") or payload.get("title") or "").strip()
        if not text:
            raise PublishError("Nothing to post: the content has no text.", retryable=False)

        # Validate the timestamp before any network call (a bad input costs nothing).
        due_at = _parse_iso(payload.get("due_at"))  # raises on a malformed timestamp

        post_input: dict = {
            "channelId": self._channel_id(payload),
            "text": text,
            "schedulingType": "automatic",
        }

        if due_at is not None and due_at > datetime.now(timezone.utc):
            post_input["mode"] = "customScheduled"
            post_input["dueAt"] = due_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        else:
            post_input["mode"] = "shareNow"

        image_urls = payload.get("image_urls") or []
        if payload.get("media_files") and not image_urls:
            # Approved media lives on the lab's private disk; Buffer can only fetch public URLs.
            # Posting the text alone would publish something the human did not approve.
            raise PublishError(
                "Content has approved media but no public URL for it; Buffer cannot attach "
                "local files, so nothing was posted (text-only would differ from the approval).",
                retryable=False,
            )
        if isinstance(image_urls, (list, tuple)):
            # CreatePostInput.assets is [AssetInput!]: image{url} or video{url}, in post order.
            images = [
                ({"video": {"url": str(url)}} if str(url).lower().split("?")[0].endswith(VIDEO_EXT)
                 else {"image": {"url": str(url)}})
                for url in image_urls
                if str(url or "").strip()
            ]
            if images:
                post_input["assets"] = images

        decoded = self._graphql(CREATE_POST_MUTATION, {"input": post_input}, write=True)
        node = (decoded.get("data") or {}).get("createPost")
        if not isinstance(node, dict):
            raise PublishError(
                "Buffer response carried no createPost result; outcome not determined.",
                unknown=True,
            )
        if node.get("__typename") == "LimitReachedError":
            raise PublishError(
                "Buffer posting limit reached. Check the channel's queue and plan limits in Buffer.",
                owner_retry_safe=True,
            )
        if node.get("message") and not node.get("post"):
            raise PublishError(f"Buffer refused the post: {node['message']}",
                               owner_retry_safe=node.get("__typename") == "LimitReachedError")
        post = node.get("post")
        if not isinstance(post, dict):
            raise PublishError(
                "Buffer response carried no post; outcome not determined.", unknown=True
            )
        provider_id = str(post.get("id") or "").strip()
        if not provider_id:
            raise PublishError(
                "Buffer accepted the post but returned no id; outcome not determined.",
                unknown=True,
            )
        status = str(post.get("status") or "").strip().lower()
        if status in _GRAPHQL_PUBLISHED:
            return {"provider_id": provider_id, "url": post.get("externalLink"), "state": "published"}
        if status in _GRAPHQL_PROCESSING:
            return {"provider_id": provider_id, "url": post.get("externalLink"), "state": "processing"}
        if status in _GRAPHQL_NEEDS_APPROVAL:
            raise PublishError(
                "Buffer requires an approver for this post (status needs_approval); nothing was sent.",
                retryable=False,
            )
        if status in _GRAPHQL_FAILED:
            raise PublishError(
                f"Buffer reported the new post as {status!r}; it was not accepted for publishing.",
                retryable=False,
            )
        raise PublishError(
            f"Buffer returned the new post in unrecognised state {status!r}; outcome not determined.",
            unknown=True,
        )

    def get_status(self, provider_id: str) -> str:
        self._require_token()
        provider_id = str(provider_id or "").strip()
        if not provider_id:
            raise PublishError("get_status: provider id is required.", retryable=False)
        # provider ids are Buffer-issued opaque ids; quote them as JSON (a GraphQL string literal)
        # rather than interpolating raw text, and never use GraphQL string templating elsewhere.
        query_text = GET_POST_QUERY % json.dumps(provider_id)
        try:
            decoded = self._graphql(query_text, None, write=False)
        except PublishError as error:
            if error.unknown:
                return "unknown"
            raise
        post = (decoded.get("data") or {}).get("post")
        if not isinstance(post, dict):
            return "unknown"
        status = str(post.get("status") or "").strip().lower()
        if status in _GRAPHQL_PUBLISHED:
            return "published"
        if status in _GRAPHQL_PROCESSING:
            return "processing"
        if status in _GRAPHQL_FAILED:
            return "failed"
        return "unknown"


# --------------------------------------------------------------------------------------------
# Telegram handoff - posts with media (Buffer only accepts public URLs; the lab has none)
# --------------------------------------------------------------------------------------------

TELEGRAM_API = "https://api.telegram.org"
MAX_TELEGRAM_BYTES = 50 * 1024 * 1024  # Bot API upload limit
_TG_PHOTO = (".png", ".jpg", ".jpeg", ".webp")
_TG_VIDEO = (".mp4",)


class TelegramHandoff:
    """Send an approved media post to the owner's Telegram; the owner taps Share to post it.

    The lab keeps no public URL, so this is the honest last automated step: ``provider_id`` is
    ``telegram:<message_id>`` and the row is stored as ``confirmed`` = delivered to the owner,
    ready to share (not "live on the platform"). One send per call, never retried blindly;
    the bot token is only in Telegram's own API path (outbound), never logged or stored.
    """

    def __init__(self, token: str | None = None, chat_id: str | None = None,
                 timeout: float | None = None):
        self._token = str(token if token is not None else os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
        self._chat = str(chat_id if chat_id is not None else os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
        self._timeout = float(timeout or 60)

    def _send(self, method: str, field: str, path, caption: str) -> dict:
        boundary = uuid.uuid4().hex
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{self._chat}\r\n',
                 f'--{boundary}\r\nContent-Disposition: form-data; name="caption"\r\n\r\n{caption}\r\n']
        head = (f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; '
                f'filename="{path.name}"\r\nContent-Type: application/octet-stream\r\n\r\n')
        body = "".join(parts).encode() + head.encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        request = urllib.request.Request(
            f"{TELEGRAM_API}/bot{self._token}/{method}", data=body, method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                out = json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as e:
            code = int(getattr(e, "code", 0) or 0)
            if code >= 500 or code == 408:
                raise PublishError("Telegram could not confirm delivery; check your chat.", unknown=True) from None
            raise PublishError(f"Telegram rejected the handoff (HTTP {code}).", retryable=code == 429) from None
        except (urllib.error.URLError, OSError):
            raise PublishError("Telegram handoff failed in transit; outcome not determined.",
                               unknown=True) from None
        except ValueError:
            raise PublishError("Telegram returned a non-JSON response.", unknown=True) from None
        if not isinstance(out, dict) or out.get("ok") is not True:
            raise PublishError("Telegram did not accept the handoff.", retryable=False)
        return out.get("result") or {}

    def create_post(self, payload: dict) -> dict:
        import pathlib
        if not self._token or not self._chat:
            raise PublishError("TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID not configured; media "
                               "handoff disabled (fail closed).", retryable=False)
        root = pathlib.Path(os.environ.get("MEDIA_DIR") or "/media").resolve()
        files = []
        for name in payload.get("media_files") or []:
            f = (root / str(name)).resolve()
            if root not in f.parents or not f.is_file():
                raise PublishError(f"media file {name!r} is missing or outside MEDIA_DIR.", retryable=False)
            if f.stat().st_size > MAX_TELEGRAM_BYTES:
                raise PublishError(f"media file {f.name!r} is over Telegram's 50 MB limit.", retryable=False)
            files.append(f)
        if not files:
            raise PublishError("Telegram handoff needs at least one media file.", retryable=False)
        text = str(payload.get("text") or payload.get("title") or "").strip()
        channel = str(payload.get("channel") or "any").strip()
        message_id = ""
        for i, f in enumerate(files):
            caption = (f"Ready to post on {channel} - tap Share.\n\n{text}" if i == 0 else "")[:1024]
            ext = f.suffix.lower()
            method, field = (("sendPhoto", "photo") if ext in _TG_PHOTO else
                             ("sendVideo", "video") if ext in _TG_VIDEO else ("sendDocument", "document"))
            try:
                result = self._send(method, field, f, caption)
            except PublishError:
                if i:
                    raise PublishError("Telegram may have delivered some media. Check your chat.", unknown=True) from None
                raise
            message_id = message_id or str(result.get("message_id") or "")
        if not message_id:
            raise PublishError("Telegram accepted the handoff but returned no message id.", unknown=True)
        return {"provider_id": f"telegram:{message_id}", "url": None, "state": "published"}

    def get_status(self, provider_id: str) -> str:  # noqa: ARG002 - handoff is final
        return "published"


def _parse_iso(value) -> datetime | None:
    """Parse an ISO-8601 timestamp; ``None``/blank means "no due date" (publish now)."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise PublishError(
            "publication due_at is not a valid ISO-8601 timestamp; refusing to guess a schedule.",
            retryable=False,
        ) from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


# --------------------------------------------------------------------------------------------
# State machine
# --------------------------------------------------------------------------------------------


def _claim(publication_id: str, owner_retry: bool = False) -> dict | None:
    """Atomically move ``scheduled`` (or retryable ``failed``) to ``dispatching``."""
    with tx(WS) as cur:
        cur.execute(CLAIM_SQL, (WS, publication_id, RETRYABLE_PREFIX + "%", owner_retry))
        row = cur.fetchone()
    return dict(row) if row else None


def _mark_failed(publication_id: str, error: BaseException, retryable: bool, owner_retry_safe: bool = False) -> None:
    execute(WS, FAIL_SQL, (_error_text(error, retryable), owner_retry_safe, WS, publication_id))


def _mark_unknown(publication_id: str, reason: str) -> None:
    execute(WS, UNKNOWN_SQL, (_error_text(PublishError(reason)), WS, publication_id))


def _apply_result(publication_id: str, result, previous: dict) -> dict:
    """Persist a successful adapter result (``processing`` or ``published``->``confirmed``)."""
    if not isinstance(result, dict):
        _mark_unknown(publication_id, "adapter returned a non-object result; outcome not determined.")
        return {"publication_id": publication_id, "state": "unknown",
                "provider_id": previous.get("provider_id")}
    provider_id = str(result.get("provider_id") or "").strip()
    state = str(result.get("state") or "").strip().lower()
    url = result.get("url")
    if not provider_id:
        _mark_unknown(publication_id, "adapter returned no provider id; outcome not determined.")
        return {"publication_id": publication_id, "state": "unknown",
                "provider_id": previous.get("provider_id")}
    if state == "published":
        execute(WS, SUCCESS_SQL, ("confirmed", provider_id, url, True, WS, publication_id))
        log.info("publish: publication %s confirmed provider_id=%s", publication_id, provider_id)
        return {"publication_id": publication_id, "state": "confirmed", "provider_id": provider_id}
    if state == "processing":
        execute(WS, SUCCESS_SQL, ("processing", provider_id, url, False, WS, publication_id))
        log.info("publish: publication %s processing provider_id=%s", publication_id, provider_id)
        return {"publication_id": publication_id, "state": "processing", "provider_id": provider_id}
    _mark_unknown(
        publication_id,
        f"adapter returned unrecognised state {state!r}; outcome not determined.",
    )
    return {"publication_id": publication_id, "state": "unknown",
            "provider_id": previous.get("provider_id")}


def handle_publish(payload: dict) -> dict | None:
    """Job handler for ``kind='publish'``: move one publication toward ``confirmed``.

    Returns a small status dict (never the content). Raises only when jobs.py should apply
    backoff: retryable adapter failures and non-retryable ones. An unknown outcome is stored
    and returned, never re-raised.
    """
    publication_id = _publication_id(payload)

    rows = query(WS, LOAD_SQL, (WS, publication_id))
    if not rows:
        raise PublishError(
            f"publication {publication_id} does not exist in this workspace.", retryable=False
        )
    row = rows[0]
    state = str(row.get("state") or "")
    if state in _TERMINAL_STATES:
        log.info("publish: publication %s already %s; nothing to do", publication_id, state)
        return {"publication_id": publication_id, "state": state,
                "provider_id": row.get("provider_id")}
    if state in _IN_FLIGHT_STATES:
        # A duplicate job (or an overrun watchdog retry) must not post a second time.
        log.info("publish: publication %s already %s; nothing to do", publication_id, state)
        return {"publication_id": publication_id, "state": state,
                "provider_id": row.get("provider_id")}
    if state == "unknown":
        raise PublishError(
            "publication is in state 'unknown': a human must reconcile it before any retry.",
            retryable=False,
        )
    if state == "failed" and not str(row.get("last_error") or "").startswith(RETRYABLE_PREFIX):
        raise PublishError(
            "publication previously failed permanently; not retrying.", retryable=False
        )
    if state not in ("scheduled", "failed"):
        raise PublishError(f"publication state {state!r} is not publishable.", retryable=False)

    owner_retry = payload.get("owner_retry") is True
    if _claim(publication_id, owner_retry) is None:
        log.info("publish: publication %s was claimed by another worker; skipping", publication_id)
        return None

    adapter = None
    try:
        snapshot = str(row.get("snapshot_sha256") or "")
        if not approval.is_valid(str(row.get("approval_id") or ""), expected_snapshot=snapshot):
            raise PublishError("The approval is no longer valid. Review it again.")
        # The publication due time schedules the job. The approved content date is in meta.
        if row.get("channel") != row.get("content_channel") \
                or not approval.matches_snapshot(dict(row, due_at=None), snapshot):
            raise PublishError("The approval is no longer valid. Review the post again.")
        adapter = get_publisher()
        meta = row.get("meta")
        if isinstance(meta, dict) and meta.get(SELFTEST_DRY_RUN_ONLY) is True \
                and not isinstance(adapter, DryRunPublisher):
            raise PublishError("Self-test publications require the dry-run adapter.", retryable=False)
        adapter_payload = _adapter_payload(row)
        postiz_account = approval.postiz_channel_id(row)
        if postiz_account and not isinstance(adapter, DryRunPublisher):
            if owner_retry:
                raise PublishError("The Buffer publishing route changed. Review the post again.")
            adapter = None
            result = _submit_postiz(adapter_payload, postiz_account)
        else:
            if adapter_payload.get("media_files") and not dry_run_enabled() and isinstance(adapter, BufferPublisher):
                urls = _public_urls(adapter_payload["media_files"], adapter_payload.get("meta"))
                if urls:
                    adapter_payload["image_urls"] = urls
                else:
                    adapter = TelegramHandoff()
            if owner_retry and not isinstance(adapter, BufferPublisher):
                raise PublishError("The Buffer publishing route changed. Review the post again.")
            result = adapter.create_post(adapter_payload)
    except PublishError as error:
        if error.unknown:
            _mark_unknown(publication_id, str(error))
            log.warning(
                "publish: publication %s outcome unknown (%s); left for manual reconciliation",
                publication_id, _error_text(error),
            )
            return {"publication_id": publication_id, "state": "unknown",
                    "provider_id": row.get("provider_id")}
        retryable = bool(error.retryable and not owner_retry)
        owner_retry_safe = not owner_retry and isinstance(adapter, BufferPublisher) and (
            error.retryable or error.owner_retry_safe
        )
        _mark_failed(publication_id, error, retryable, owner_retry_safe)
        log.warning(
            "publish: publication %s failed retryable=%s err=%s",
            publication_id, retryable, _error_text(error),
        )
        if owner_retry and error.retryable:
            raise PublishError(str(error)) from None
        raise
    except Exception as error:  # noqa: BLE001 - an adapter bug must never cause a blind retry
        _mark_unknown(publication_id, f"adapter raised {type(error).__name__}; outcome not determined.")
        log.error(
            "publish: publication %s adapter raised %s; outcome unknown",
            publication_id, type(error).__name__,
        )
        return {"publication_id": publication_id, "state": "unknown",
                "provider_id": row.get("provider_id")}

    return _apply_result(publication_id, result, row)


# Adapter status words (readback side).
_READBACK_PUBLISHED = frozenset({"published", "confirmed", "sent"})
_READBACK_FAILED = frozenset({"failed", "error"})
_READBACK_PROCESSING = frozenset({"processing", "pending", "scheduled", "queued", "sending"})


def published_transition(provider_id: str, new_state: str,
                         external_url: str | None = None) -> dict | None:
    """Apply a readback result to the publication that carries ``provider_id``.

    processing -> published : state ``confirmed``, ``confirmed_at = now()``, URL stored.
    processing -> failed    : state ``failed`` with a readback ``last_error``.
    processing -> processing: no change (still in flight).
    same terminal state again: no change (readback polling is idempotent).
    anything else           : state ``unknown`` - a conflict a human must reconcile.
    No publication row for ``provider_id``: ``None``.
    """
    provider = str(provider_id or "").strip()
    if not provider:
        raise ValueError("published_transition: provider_id is required")
    status = str(new_state or "").strip().lower()

    rows = query(WS, READBACK_LOOKUP_SQL, (WS, provider))
    if not rows:
        return None
    row = rows[0]
    publication_id = str(row.get("id"))
    previous = str(row.get("state") or "")
    outcome = {"publication_id": publication_id, "provider_id": provider,
               "previous_state": previous, "state": previous}

    if status in _READBACK_PUBLISHED:
        if previous == "processing":
            execute(WS, READBACK_CONFIRM_SQL, (external_url, WS, publication_id))
            outcome["state"] = "confirmed"
        elif previous == "confirmed":
            return outcome
        else:
            _readback_unknown(publication_id,
                              f"readback reported 'published' while the row is {previous!r}.")
            outcome["state"] = "unknown"
        return outcome

    if status in _READBACK_FAILED:
        if previous == "processing":
            execute(WS, READBACK_FAIL_SQL,
                    ("provider reported the post failed after dispatch.", WS, publication_id))
            outcome["state"] = "failed"
        elif previous == "failed":
            return outcome
        else:
            _readback_unknown(publication_id,
                              f"readback reported 'failed' while the row is {previous!r}.")
            outcome["state"] = "unknown"
        return outcome

    if status in _READBACK_PROCESSING:
        if previous in ("processing", "confirmed"):
            # Still processing, or a stale read for an already confirmed post: no change.
            return outcome
        _readback_unknown(publication_id,
                          f"readback reported 'processing' while the row is {previous!r}.")
        outcome["state"] = "unknown"
        return outcome

    _readback_unknown(publication_id, f"readback reported unrecognised status {status!r}.")
    outcome["state"] = "unknown"
    return outcome


def _readback_unknown(publication_id: str, reason: str) -> None:
    execute(WS, READBACK_UNKNOWN_SQL, (reason[:ERROR_CHARS], WS, publication_id))
    log.warning("publish: publication %s set to unknown (%s)", publication_id, reason[:200])


# The real handler owns the 'publish' kind; this overrides jobs.publish's placeholder (which only
# raises NotImplementedError) once the integrator imports this module.
jobs.register("publish", handle_publish)


__all__ = [
    "PublishError",
    "Publisher",
    "DryRunPublisher",
    "BufferPublisher",
    "TelegramHandoff",
    "get_publisher",
    "dry_run_enabled",
    "handle_publish",
    "published_transition",
    "DRY_RUN_ENV",
    "BUFFER_TOKEN_ENV",
    "ERROR_CHARS",
    "RETRYABLE_PREFIX",
]
