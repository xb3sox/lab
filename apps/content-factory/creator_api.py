"""Content + scheduling HTTP API for CreatorOS Lite (week 3, module A).

Mounted by ``main.py``::

    app.include_router(creator_api.router)

Routes (every one inherits main.py's ``x-api-key`` / ``cf_token`` middleware --
this module adds no auth of its own)::

    POST /creator/content                          create a version in 'review'
    GET  /creator/content                          latest 50 versions
    GET  /creator/content/{content_version_id}     detail + approval + publications
    POST /creator/schedule/{content_version_id}    schedule an approved version

Content negotiation: a request that asks for ``application/json`` (or that posts a
JSON body and expresses no other preference, as ``curl`` and ``httpx`` do) gets
JSON; a browser form post is answered with ``303 See Other`` back to
``/creator?msg=...`` so the dashboard can flash the outcome. No HTML is rendered
here: ``creator_ui`` owns every page.

Rules this module keeps:

* every tenant-owned read/write goes through ``db.query(WS, sql, params)`` and
  carries ``workspace_id = %s::uuid``; the legacy ``brand`` table has no
  workspace column (see ``db.py``) and is only read to resolve the optional
  brand argument, exactly like the existing ``/generate`` route;
* every value is a bound parameter -- no SQL is built from user input;
* UUID path parameters are validated strictly before they reach Postgres (400);
* ``approval`` and ``dispatch`` are imported lazily inside the handler that needs
  them, so this module imports cleanly before ``dispatch.py`` lands: a missing
  module answers ``503`` with a clear message instead of failing the app;
* validation/domain problems are 4xx with a fixed, safe message; storage or
  module failures are 503. A route never returns 500 for bad client input;
* no DDL, no credentials, no content body or script is ever logged or echoed
  back -- responses carry ids, states and timestamps only.

Contract with week-3 module B (``dispatch.py``)::

    create_publication(content_version_id: str, due_at=None) -> dict
        {"publication_id": str, "state": str}

``due_at`` is handed over as a timezone-aware UTC ``datetime`` (or ``None`` when
the caller omitted it, meaning "due now" to the scheduler).
"""

from __future__ import annotations

import importlib
import logging
import os
import re
from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

from db import WS, query
from stage import pipeline_stage_sql

router = APIRouter()
log = logging.getLogger("creator_api")

# Channels the lab publishes to; anything else is refused before storage.
CHANNELS: tuple[str, ...] = (
    "youtube",
    "instagram",
    "tiktok",
    "linkedin",
    "x",
    "threads",
)
TITLE_MAX = 200
SCRIPT_MAX = 8000
# GET /creator/content returns the newest LIST_LIMIT versions (matches the SQL below).
LIST_LIMIT = 50
# A larger body cannot carry a valid title+script; refuse it before parsing.
MAX_BODY_CHARS = 200_000
# A due_at older than this is a stale client clock, not a schedule.
DUE_AT_TOLERANCE = timedelta(seconds=60)
# Only the first N hex chars of an approval snapshot are shown.
SNAPSHOT_PREFIX_CHARS = 12

# Strict UUID shape: canonical 8-4-4-4-12 hex groups only (braces/urn/extra text are refused).
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

# -- SQL: constants only, never built with f-strings. The workspace predicate
# -- leads every tenant statement, and uuid parameters carry ::uuid because a
# -- bound text parameter does not compare implicitly to a uuid column.

INSERT_CONTENT_SQL = """
INSERT INTO content_version (workspace_id, brand_id, title, script, channel, status)
VALUES (%s::uuid, %s, %s, %s, %s, 'review')
RETURNING id
"""

SELECT_CONTENT_SQL = """
SELECT id, brand_id, title, script, channel, status, version, asset_ids,
       created_at, updated_at
FROM content_version
WHERE workspace_id = %s::uuid AND id = %s::uuid
"""

LIST_CONTENT_SQL = f"""
SELECT id, brand_id, title, script, channel, status, version, asset_ids,
       created_at, updated_at, {pipeline_stage_sql()} AS stage
FROM content_version cv
WHERE workspace_id = %s::uuid
ORDER BY created_at DESC, id DESC
LIMIT 50
"""

LATEST_APPROVAL_SQL = """
SELECT id, status, snapshot_sha256, expires_at, approved_at, decided_by, note, created_at
FROM approval
WHERE workspace_id = %s::uuid AND content_version_id = %s::uuid
ORDER BY created_at DESC, id DESC
LIMIT 1
"""

PUBLICATIONS_SQL = """
SELECT id, state, due_at, provider_id, external_url, confirmed_at, created_at
FROM publication
WHERE workspace_id = %s::uuid AND content_version_id = %s::uuid
ORDER BY created_at DESC, id DESC
LIMIT 100
"""

# Legacy tables: no workspace_id column (db.py: never filter these by workspace).
BRAND_BY_ID_SQL = "SELECT id FROM brand WHERE id = %s"
BRAND_BY_NAME_SQL = "SELECT id FROM brand WHERE name = %s"


# -- request/response negotiation ---------------------------------------------
def _header(request: Any, name: str) -> str:
    """Case-tolerant header read that also works with a plain dict in tests."""
    headers = getattr(request, "headers", None)
    if headers is None:
        return ""
    value = headers.get(name)
    return "" if value is None else str(value)


def _content_type(request: Any) -> str:
    return _header(request, "content-type").split(";", 1)[0].strip().lower()


def _wants_json(request: Any) -> bool:
    """True for an API client, False for a browser form post.

    An explicit ``Accept: application/json`` always wins and an explicit
    ``Accept: text/html`` (a browser) always redirects. With no meaningful
    preference (``*/*``) the submitted content type decides, so a JSON body
    posted by curl/httpx still gets JSON back instead of a redirect.
    """
    accept = _header(request, "accept").lower()
    if "application/json" in accept:
        return True
    if "text/html" in accept:
        return False
    content_type = _content_type(request)
    return content_type == "application/json" or content_type.endswith("+json")


def _redirect(msg: str, detail: str = "") -> RedirectResponse:
    """303 back to the Command Center with a whitelisted flash key."""
    params: dict[str, str] = {"msg": msg}
    if detail:
        params["detail"] = detail[:200]
    return RedirectResponse("/creator?" + urlencode(params), status_code=303)


def _fail(request: Any, status_code: int, message: str) -> JSONResponse | RedirectResponse:
    """Validation/domain failure: JSON detail for APIs, flash redirect for forms."""
    if _wants_json(request):
        return JSONResponse({"detail": message}, status_code=status_code)
    return _redirect("error", message)


def _unavailable(message: str, error: BaseException | None = None) -> JSONResponse:
    """Storage/module failure: always a JSON 503 with a fixed message, never a 500."""
    if error is None:
        log.warning("%s", message)
    else:
        log.warning("%s (%s)", message, type(error).__name__)
    return JSONResponse({"detail": message}, status_code=503)


# -- value normalisation -------------------------------------------------------
def _text(value: Any) -> str:
    """Scalar -> stripped text. Never raises for odd input from a form/JSON body."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace").strip()
    return str(value).strip()


def _iso(value: Any) -> str | None:
    """Datetime/date -> ISO 8601 text, everything else -> str, None -> None."""
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    text = str(value).strip()
    return text or None


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _int_list(value: Any) -> list[int]:
    """``asset_ids`` as ints; a text/broken value is an empty list, never an error."""
    if value is None or isinstance(value, (str, bytes, bytearray)):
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
            ids.append(int(item))
        except (TypeError, ValueError):
            continue
    return ids


def _uuid_text(value: Any) -> str | None:
    """Canonical lowercase UUID text, or None when the value is not a UUID."""
    text = "" if value is None else str(value).strip()
    if not _UUID_RE.match(text):
        return None
    try:
        return str(UUID(text))
    except (ValueError, AttributeError, TypeError):
        return None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _load_module(name: str):
    """Lazy import of an optional week-3 module; None (-> 503) when unavailable."""
    try:
        return importlib.import_module(name)
    except ImportError:
        log.warning("optional module %r is not installed", name)
        return None
    except Exception as error:  # a broken module must answer 503, not 500
        log.warning("optional module %r failed to import (%s)", name, type(error).__name__)
        return None


# -- body parsing --------------------------------------------------------------
async def _read_body(request: Any) -> tuple[dict | None, str]:
    """Parse a JSON object or an HTML form. Returns ``(payload, "")`` or ``(None, why)``.

    The reason is a fixed, safe sentence -- it never carries parser internals or
    the submitted text.
    """
    length = _header(request, "content-length")
    if length.isdigit() and int(length) > MAX_BODY_CHARS:
        return None, "request body is too large"
    content_type = _content_type(request)
    if content_type in ("application/json",) or content_type.endswith("+json"):
        try:
            data = await request.json()
        except Exception:
            return None, "request body is not valid JSON"
        if not isinstance(data, Mapping):
            return None, "request body must be a JSON object"
        return dict(data), ""
    try:
        form = await request.form()
        return {str(key): form.get(key) for key in form.keys()}, ""
    except Exception:
        return None, "request body must be a JSON object or an HTML form"


# -- validation ----------------------------------------------------------------
def _has_control(text: str) -> bool:
    """True when the text carries C0 control characters other than tab/newline/CR.

    A NUL byte reaches Postgres as a DataError (reported as a 503 outage); rejecting
    it here keeps a client mistake a 422.
    """
    return any(ord(ch) < 32 and ch not in "\t\n\r" for ch in text)


def _content_fields(payload: Mapping[str, Any]) -> tuple[dict | None, str]:
    """Validate the create-content payload; returns ``(fields, "")`` or ``(None, why)``."""
    for field in ("title", "script", "channel"):
        value = payload.get(field)
        if value is not None and not isinstance(value, str):
            return None, f"{field} must be text"
        if isinstance(value, str) and _has_control(value):
            return None, f"{field} contains control characters"
    title = _text(payload.get("title"))
    script = _text(payload.get("script"))
    channel = _text(payload.get("channel")).lower()
    if not title:
        return None, "title is required"
    if len(title) > TITLE_MAX:
        return None, f"title must be at most {TITLE_MAX} characters"
    if not script:
        return None, "script is required"
    if len(script) > SCRIPT_MAX:
        return None, f"script must be at most {SCRIPT_MAX} characters"
    if channel not in CHANNELS:
        return None, "channel must be one of: " + ", ".join(CHANNELS)
    return {"title": title, "script": script, "channel": channel}, ""


def _brand_id(raw: Any) -> tuple[int | None, str]:
    """Resolve the optional brand argument to a legacy ``brand.id``.

    The existing API passes brands by name (``/generate``) and lists ids
    (``/brands``), so both are accepted: an integer (or digit string) is treated
    as an id, any other text as a name. Omitted/blank -> None (no brand).
    Raises nothing: database errors propagate to the caller, which maps them to
    503; an unknown brand is reported as a validation problem.
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None, ""
    if isinstance(raw, bool):
        return None, "brand must be a brand id or brand name"
    if isinstance(raw, (Mapping, list, tuple, set)):
        return None, "brand must be a brand id or brand name"
    brand_name = ""
    raw_id: int | None = None
    if isinstance(raw, int):
        raw_id = raw
    else:
        text = _text(raw)
        if not text:
            return None, ""
        if text.isdigit():
            raw_id = int(text)
        else:
            brand_name = text
    if raw_id is not None:
        rows = query(WS, BRAND_BY_ID_SQL, (raw_id,))
    else:
        rows = query(WS, BRAND_BY_NAME_SQL, (brand_name,))
    if not rows:
        return None, "unknown brand"
    brand_id = _int_or_none(rows[0].get("id") if isinstance(rows[0], Mapping) else None)
    if brand_id is None:
        return None, "unknown brand"
    return brand_id, ""


def _schedule_zone(name: Any = None):
    """tzinfo for naive timestamps: explicit ``tz`` payload field, else SCHEDULE_TZ, else Riyadh.

    Naive browser wall-times (datetime-local) are local to the operator, not UTC; an invalid or
    unknown zone falls back to the lab default instead of failing the schedule. Windows test hosts
    may ship without the IANA database, so a fixed offset from SCHEDULE_UTC_OFFSET_HOURS (default 3,
    Riyadh has no DST) is the last resort.
    """
    candidate = str(name or "").strip() or os.environ.get("SCHEDULE_TZ", "").strip() or "Asia/Riyadh"
    if candidate.upper() in ("UTC", "Z", "ETC/UTC", "GMT"):
        return timezone.utc
    try:
        return ZoneInfo(candidate)
    except Exception:
        try:
            offset = float(os.environ.get("SCHEDULE_UTC_OFFSET_HOURS", "3"))
        except ValueError:
            offset = 3.0
        return timezone(timedelta(hours=offset))


def _due_at(value: Any, tz: Any = None) -> datetime | None:
    """ISO 8601 (or date/datetime) -> aware UTC datetime; None when omitted.

    Raises ValueError with a fixed message for anything unparseable. Timestamps that already
    carry an offset are converted as-is; naive timestamps (and date-only values) are interpreted
    in the operator's zone (``tz`` / SCHEDULE_TZ / Asia/Riyadh), so a dashboard entry of 09:00
    means 09:00 local rather than 09:00 UTC.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        moment = datetime(value.year, value.month, value.day, tzinfo=_schedule_zone(tz))
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith(("z", "Z")):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            raise ValueError("due_at must be an ISO 8601 timestamp") from None
    else:
        raise ValueError("due_at must be an ISO 8601 timestamp")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_schedule_zone(tz))
    return moment.astimezone(timezone.utc)


# -- JSON projections ----------------------------------------------------------
def _content_json(row: Mapping[str, Any]) -> dict:
    """One content_version row as JSON-ready fields (no script truncation: the
    detail page owns summary text; this module only reports what is stored)."""
    return {
        "content_version_id": str(row.get("id") or ""),
        "brand_id": _int_or_none(row.get("brand_id")),
        "title": _text(row.get("title")),
        "script": _text(row.get("script")),
        "channel": _text(row.get("channel")),
        "status": _text(row.get("status")),
        "version": _int_or_none(row.get("version")),
        "asset_ids": _int_list(row.get("asset_ids")),
        "created_at": _iso(row.get("created_at")),
        "updated_at": _iso(row.get("updated_at")),
    }


def _approval_json(row: Mapping[str, Any]) -> dict:
    snapshot = str(row.get("snapshot_sha256") or "")
    return {
        "approval_id": str(row.get("id") or ""),
        "status": _text(row.get("status")),
        "snapshot_prefix": snapshot[:SNAPSHOT_PREFIX_CHARS],
        "expires_at": _iso(row.get("expires_at")),
        "approved_at": _iso(row.get("approved_at")),
        "decided_by": _text(row.get("decided_by")) or None,
        "note": _text(row.get("note")),
    }


def _publication_json(row: Mapping[str, Any]) -> dict:
    return {
        "publication_id": str(row.get("id") or ""),
        "state": _text(row.get("state")),
        "due_at": _iso(row.get("due_at")),
        "provider_id": _text(row.get("provider_id")) or None,
        "external_url": _text(row.get("external_url")) or None,
        "confirmed_at": _iso(row.get("confirmed_at")),
        "created_at": _iso(row.get("created_at")),
    }


# -- routes --------------------------------------------------------------------
@router.post("/creator/content")
async def create_content(request: Request):
    """Create a content_version in status 'review' from a JSON object or a form."""
    payload, problem = await _read_body(request)
    if payload is None:
        return _fail(request, 400, problem)
    fields, problem = _content_fields(payload)
    if fields is None:
        return _fail(request, 422, problem)
    try:
        brand_id, problem = _brand_id(payload.get("brand"))
    except Exception as error:  # storage failure, not a client error
        return _unavailable("content storage is unavailable", error)
    if problem:
        return _fail(request, 422, problem)
    try:
        rows = query(
            WS,
            INSERT_CONTENT_SQL,
            (WS, brand_id, fields["title"], fields["script"], fields["channel"]),
        )
    except Exception as error:
        return _unavailable("content storage is unavailable", error)
    content_version_id = str((rows[0] or {}).get("id") or "") if rows else ""
    if not content_version_id:
        return _unavailable("content storage is unavailable")
    log.info("content_version %s created", content_version_id)
    if _wants_json(request):
        return JSONResponse({"content_version_id": content_version_id})
    return _redirect("created")


@router.get("/creator/content")
def list_content():
    """Newest 50 content versions of the workspace."""
    try:
        rows = query(WS, LIST_CONTENT_SQL, (WS,))
    except Exception as error:
        return _unavailable("content storage is unavailable", error)
    return JSONResponse([dict(_content_json(row), stage=row.get("stage") or row.get("status")) for row in rows])


@router.get("/creator/content/{content_version_id}")
def content_detail(content_version_id: str):
    """One content version plus its latest approval and every publication."""
    content_id = _uuid_text(content_version_id)
    if content_id is None:
        return JSONResponse(
            {"detail": "content_version_id must be a valid UUID"}, status_code=400
        )
    try:
        rows = query(WS, SELECT_CONTENT_SQL, (WS, content_id))
        if not rows:
            return JSONResponse({"detail": "content_version not found"}, status_code=404)
        content = _content_json(rows[0])
        approvals = query(WS, LATEST_APPROVAL_SQL, (WS, content_id))
        publications = query(WS, PUBLICATIONS_SQL, (WS, content_id))
    except Exception as error:
        return _unavailable("content storage is unavailable", error)
    content["approval"] = _approval_json(approvals[0]) if approvals else None
    content["publications"] = [_publication_json(row) for row in publications]
    return JSONResponse(content)


@router.post("/creator/schedule/{content_version_id}")
async def schedule_content(content_version_id: str, request: Request):
    """Schedule an approved, in-review content version (JSON or form).

    Preconditions, all re-checked by the dispatcher itself:
      * the content version exists and is in status 'review';
      * its latest approval passes ``approval.is_valid`` (approved, unexpired,
        and the snapshot still matches the stored content);
      * ``due_at`` is not more than 60 s in the past.
    """
    content_id = _uuid_text(content_version_id)
    if content_id is None:
        return JSONResponse(
            {"detail": "content_version_id must be a valid UUID"}, status_code=400
        )
    payload, problem = await _read_body(request)
    if payload is None:
        return _fail(request, 400, problem)
    try:
        due_at = _due_at(payload.get("due_at"), payload.get("tz"))
    except ValueError as error:  # fixed message from _due_at only
        return _fail(request, 422, str(error))
    if due_at is not None and due_at < _utcnow() - DUE_AT_TOLERANCE:
        return _fail(request, 422, "due_at is in the past")

    try:
        rows = query(WS, SELECT_CONTENT_SQL, (WS, content_id))
    except Exception as error:
        return _unavailable("content storage is unavailable", error)
    if not rows:
        return JSONResponse({"detail": "content_version not found"}, status_code=404)
    if _text(rows[0].get("status")) != "review":
        return _fail(request, 422, "content_version is not awaiting review")

    approval_module = _load_module("approval")
    if approval_module is None:
        return _unavailable("approval module is not installed")

    try:
        approval_rows = query(WS, LATEST_APPROVAL_SQL, (WS, content_id))
    except Exception as error:
        return _unavailable("content storage is unavailable", error)
    if not approval_rows:
        return _fail(request, 422, "content_version has no approval yet")
    approval_id = str(approval_rows[0].get("id") or "")
    if not approval_id:
        return _fail(request, 422, "content_version has no usable approval")
    try:
        approved = bool(approval_module.is_valid(approval_id))
    except Exception as error:
        return _unavailable("approval check is unavailable", error)
    if not approved:
        return _fail(request, 422, "approval is missing, expired or the content changed")

    dispatch_module = _load_module("dispatch")
    if dispatch_module is None:
        return _unavailable("scheduling module is not installed")
    try:
        created = dispatch_module.create_publication(content_id, due_at)
    except ValueError:  # dispatcher refusal (already scheduled / stale approval)
        return _fail(request, 422, "content_version cannot be scheduled")
    except Exception as error:
        return _unavailable("scheduling is unavailable", error)
    if not isinstance(created, Mapping):
        return _unavailable("scheduling returned an invalid response")
    publication_id = str(created.get("publication_id") or "")
    state = str(created.get("state") or "")
    if not publication_id or not state:
        return _unavailable("scheduling returned an invalid response")
    log.info("publication %s scheduled for content_version %s", publication_id, content_id)
    if _wants_json(request):
        return JSONResponse({"publication_id": publication_id, "state": state})
    return _redirect("scheduled")


__all__ = ["router"]
