"""Read-only JSON for the new web app (apps/factory-web, served at /app/).

Mounted by ``main.py`` with ``app.include_router(webapi.router)``; every route inherits the
``x-api-key`` / ``cf_token`` middleware. Two reads, no writes, no DDL:

    GET /api/home     KPI counts, per-brand autopilot status, recent activity
    GET /api/review   one queue: pending legacy assets + drafts, and content versions in review

Rules kept (same as creator_ui): SQL constants only with bound parameters; every tenant table
read carries ``workspace_id = %s::uuid``; the legacy ``brand``/``asset``/``draft`` tables have no
workspace column and are not filtered by it (db.py). A failed read is ``null`` (the app shows
"not connected"), an empty read is a real 0 / []. Responses carry ids, titles, text, states and
media paths only -- never a key, token, channel secret or provider credential.
"""
from __future__ import annotations

import pathlib
from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

import creator_ui
import dispatch
from db import WS, query
from stage import TELEGRAM_HANDOFF_SQL, awaiting_decision

router = APIRouter()

LIST_LIMIT = 200
ACTIVITY_LIMIT = 12
_VIDEO_EXT = (".mp4", ".webm", ".mov")

_REVIEWABLE_CONTENT = f"""(
    ({awaiting_decision("cv")} AND cv.meta->'dry_run' IS DISTINCT FROM 'true'::jsonb)
    OR (cv.status IN ('ideation', 'review') AND cv.meta->'dry_run' = 'true'::jsonb
        AND cv.meta->'practice_reviewed' IS DISTINCT FROM 'true'::jsonb)
)"""
_REVIEW_CONTENT_SQL = f"""
select cv.id::text as id, cv.title, cv.script, cv.channel, cv.asset_ids, cv.meta, cv.created_at,
       b.name as brand
  from content_version cv
  left join brand b on b.id = cv.brand_id
 where cv.workspace_id = %s::uuid and {_REVIEWABLE_CONTENT}
 order by cv.created_at desc, cv.id
 limit 200
"""
# Assets already attached to a content version are reviewed through that version (its approval
# covers the image), so they are not listed twice.
_REVIEW_ASSETS_SQL = """
select a.id, b.name as brand, a.prompt, a.file, a.width, a.height, a.created_at
  from asset a join brand b on b.id = a.brand_id
 where a.status = 'pending'
   and not exists (select 1 from content_version cv
                    where cv.workspace_id = %s::uuid and a.id = any(cv.asset_ids))
 order by a.id desc
 limit 200
"""
_REVIEW_DRAFTS_SQL = """
select d.id, b.name as brand, d.prompt, d.body, d.created_at
  from draft d join brand b on b.id = d.brand_id
 where d.status = 'pending'
 order by d.id desc
 limit 200
"""
_ASSET_FILES_SQL = "select id, file, width, height from asset where id = any(%s)"
# Whole-queue sizes per source, so the app can say "showing 200 of N".
_REVIEW_ASSETS_COUNT_SQL = """
select count(*)::int as n from asset a
 where a.status = 'pending'
   and not exists (select 1 from content_version cv
                    where cv.workspace_id = %s::uuid and a.id = any(cv.asset_ids))
"""
_REVIEW_DRAFTS_COUNT_SQL = "select count(*)::int as n from draft where status = 'pending'"

_BRANDS_SQL = """
select b.id, b.name, b.plan, b.kit,
       (select count(*)::int from content_version cv
         where cv.workspace_id = %s::uuid and cv.brand_id = b.id and """ + awaiting_decision("cv") + """) as waiting
  from brand b
 order by b.name, b.id
"""
_LEGACY_WAITING_SQL = """
select (select count(*)::int from asset a where a.status = 'pending'
          and not exists (select 1 from content_version cv
                           where cv.workspace_id = %s::uuid and a.id = any(cv.asset_ids)))
     + (select count(*)::int from draft where status = 'pending') as n
"""
_CONTENT_WAITING_SQL = (
    "select count(*)::int as n from content_version cv "
    f"where cv.workspace_id = %s::uuid and {_REVIEWABLE_CONTENT}"
)
_ACTIVITY_RUNS_SQL = """
select r.at, b.name as brand, r.outcome, r.detail
  from autopilot_run r join brand b on b.id = r.brand_id
 order by r.at desc
 limit 12
"""
_ACTIVITY_APPROVALS_SQL = """
select a.updated_at as at, a.status as outcome, cv.title, b.name as brand
  from approval a
  join content_version cv on cv.id = a.content_version_id and cv.workspace_id = a.workspace_id
  left join brand b on b.id = cv.brand_id
 where a.workspace_id = %s::uuid and a.status in ('approved', 'rejected')
 order by a.updated_at desc
 limit 12
"""
_ACTIVITY_PUBLICATIONS_SQL = f"""
select p.updated_at as at, p.state as outcome, p.channel, cv.title, b.name as brand,
       (p.state = 'confirmed' and {TELEGRAM_HANDOFF_SQL}) as handed_off
  from publication p
  join content_version cv on cv.id = p.content_version_id and cv.workspace_id = p.workspace_id
  left join brand b on b.id = cv.brand_id
 where p.workspace_id = %s::uuid and p.state in ('scheduled', 'confirmed', 'failed')
 order by p.updated_at desc
 limit 12
"""


def _read(sql: str, params=()):
    """Rows, or None when the read failed (missing table, database down)."""
    try:
        return query(WS, sql, params)
    except Exception:
        return None


def _count(sql: str, params=(WS,)):
    rows = _read(sql, params)
    if rows is None:
        return None
    try:
        return int((rows[0] if rows else {}).get("n") or 0)
    except (TypeError, ValueError):
        return None


def _iso(value: Any) -> str | None:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value) if value else None


def _text(value: Any, limit: int = 8000) -> str:
    return ("" if value is None else str(value))[:limit]


def _quality(value: Any) -> dict | None:
    """Autopilot editor score from content meta: {"score": float, "fix": str} or None."""
    if not isinstance(value, dict):
        return None
    try:
        score = float(value.get("score"))
    except (TypeError, ValueError):
        return None
    design = value.get("design")
    out = {"score": round(max(0.0, min(10.0, score)), 1), "fix": _text(value.get("fix"), 200)}
    if isinstance(design, list) and design:
        out["design"] = [_text(x, 40) for x in design[:6]]
    return out


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


def _media_url(file: Any) -> str | None:
    """Only a flat file name under MEDIA is linkable (same rule as GET /media/{name})."""
    name = _text(file, 300)
    if not name or "/" in name or "\\" in name or ".." in name or "\x00" in name:
        return None
    return "/media/" + name


def _media(file: Any, width: Any = None, height: Any = None) -> dict | None:
    url = _media_url(file)
    if not url:
        return None
    kind = "video" if pathlib.PurePosixPath(url).suffix.lower() in _VIDEO_EXT else "image"
    return {"url": url, "kind": kind, "width": _int(width), "height": _int(height)}


def _strip_design_prompt(prompt: str) -> tuple[str, str]:
    """'[design:bold] Headline | body' -> ('Headline', 'body'); other prompts pass through."""
    if prompt.startswith("[design:") and "]" in prompt:
        rest = prompt.split("]", 1)[1].strip()
        head, _, body = rest.partition(" | ")
        return head.strip(), body.strip()
    return "", prompt


# --------------------------------------------------------------------------- review
def review_queue() -> dict:
    items: list[dict] = []
    errors: list[str] = []
    fetched: dict[str, int | None] = {}     # rows read per source; None = the read failed

    content = _read(_REVIEW_CONTENT_SQL, (WS,))
    fetched["posts"] = None if content is None else len(content)
    if content is None:
        errors.append("posts")
        content = []
    wanted = sorted({i for row in content for i in (row.get("asset_ids") or []) if _int(i)})
    files: dict[int, dict] = {}
    if wanted:
        rows = _read(_ASSET_FILES_SQL, (wanted,))
        if rows is None:
            errors.append("media")
        for row in rows or []:
            files[_int(row.get("id"))] = row
    for row in content:
        meta = creator_ui._meta_dict(row.get("meta"))
        media = None
        video = creator_ui._render_url(meta.get("render"))
        if video:
            media = {"url": video, "kind": "video", "width": None, "height": None}
        else:
            for aid in row.get("asset_ids") or []:
                f = files.get(_int(aid))
                if f:
                    media = _media(f.get("file"), f.get("width"), f.get("height"))
                    if media:
                        break
        fmt = str(meta.get("format") or "")
        items.append({
            "key": f"content:{row.get('id')}",
            "kind": "content",
            "practice": meta.get("dry_run") is True,
            "id": str(row.get("id") or ""),
            "brand": row.get("brand"),
            "title": _text(row.get("title"), 200),
            "text": _text(row.get("script")),
            "network": _text(row.get("channel"), 40) or None,
            "format": "design" if media else (fmt if fmt in ("reel", "text", "design") else "text"),
            "media": media,
            "autopilot": bool(meta.get("autopilot")),
            "quality": _quality(meta.get("quality")),
            "created_at": _iso(row.get("created_at")),
        })

    assets = _read(_REVIEW_ASSETS_SQL, (WS,))
    fetched["images"] = None if assets is None else len(assets)
    if assets is None:
        errors.append("images")
        assets = []
    for row in assets:
        head, body = _strip_design_prompt(_text(row.get("prompt"), 4000))
        media = _media(row.get("file"), row.get("width"), row.get("height"))
        items.append({
            "key": f"asset:{row.get('id')}",
            "kind": "asset",
            "id": str(row.get("id")),
            "brand": row.get("brand"),
            "title": head or f"Image {row.get('id')}",
            "text": body,
            "network": None,
            "format": "design",
            "media": media,
            "autopilot": False,
            "created_at": _iso(row.get("created_at")),
        })

    drafts = _read(_REVIEW_DRAFTS_SQL, ())
    fetched["texts"] = None if drafts is None else len(drafts)
    if drafts is None:
        errors.append("texts")
        drafts = []
    for row in drafts:
        items.append({
            "key": f"draft:{row.get('id')}",
            "kind": "draft",
            "id": str(row.get("id")),
            "brand": row.get("brand"),
            "title": _text(row.get("prompt"), 200) or f"Text {row.get('id')}",
            "text": _text(row.get("body")),
            "network": None,
            "format": "text",
            "media": None,
            "autopilot": False,
            "created_at": _iso(row.get("created_at")),
        })

    items.sort(key=lambda it: it.get("created_at") or "", reverse=True)
    items = items[:LIST_LIMIT]

    totals = {
        "posts": _count(_CONTENT_WAITING_SQL) if fetched["posts"] is not None else None,
        "images": _count(_REVIEW_ASSETS_COUNT_SQL) if fetched["images"] is not None else None,
        "texts": _count(_REVIEW_DRAFTS_COUNT_SQL) if fetched["texts"] is not None else None,
    }
    shown = {"posts": 0, "images": 0, "texts": 0}
    for it in items:
        shown[{"content": "posts", "asset": "images", "draft": "texts"}[it["kind"]]] += 1
    sources = {}
    for name, total in totals.items():
        if fetched[name] is None:                       # read failed: reported in ``errors``
            more = False
        elif total is None:                             # count failed: a full page means "maybe more"
            more = fetched[name] >= LIST_LIMIT
        else:
            more = total > shown[name]
        sources[name] = {"total": total, "shown": shown[name], "has_more": more}
    known = [t for t in totals.values() if t is not None]
    return {
        "items": items,
        "errors": errors,
        "limit": LIST_LIMIT,
        "total": sum(known) if known else len(items),
        "has_more": any(s["has_more"] for s in sources.values()),
        "sources": sources,
    }


@router.get("/api/review")
def api_review():
    return JSONResponse(review_queue())


# --------------------------------------------------------------------------- home
def _spend(rows) -> dict | None:
    if rows is None:
        return None
    codes = sorted({str(r.get("currency") or "USD") for r in rows})
    if len(codes) > 1:
        return {"minor": None, "currency": None, "multi": True}
    try:
        total = sum(int(r.get("minor") or 0) for r in rows)
    except (TypeError, ValueError):
        return None
    return {"minor": total, "currency": codes[0] if codes else "USD", "multi": False}


def _plan_state(plan: dict) -> str:
    if not plan.get("autopilot"):
        return "off"
    return "dry_run" if plan.get("dry_run", True) else "on"


def _brands(errors: list[str]) -> list[dict] | None:
    rows = _read(_BRANDS_SQL, (WS,))
    if rows is None:
        return None
    runs: dict = {}
    ids = [r.get("id") for r in rows]
    if ids:
        last = _read(creator_ui._AUTOPILOT_LAST_SQL, (ids,))
        if last is None:
            errors.append("last_run")                   # "No run yet" would be a lie
        for r in last or []:
            runs[r.get("brand_id")] = r
    out = []
    for r in rows:
        plan = r.get("plan") if isinstance(r.get("plan"), dict) else {}
        kit = r.get("kit") if isinstance(r.get("kit"), dict) else {}
        last = runs.get(r.get("id"))
        out.append({
            "id": r.get("id"),
            "name": _text(r.get("name"), 200),
            "accent": _text(kit.get("accent"), 9) or None,
            "state": _plan_state(plan),
            "per_day": _int(plan.get("per_day")) or 0,
            "networks": [str(n) for n in (plan.get("networks") or [])][:10],
            "waiting": _int(r.get("waiting")) or 0,
            "last_run": None if not last else {
                "at": _iso(last.get("at")),
                "outcome": _text(last.get("outcome"), 20),
                "detail": _text(last.get("detail"), 300),
            },
        })
    return out


def _activity(errors: list[str]) -> list[dict]:
    events: list[dict] = []
    reads = (
        (_ACTIVITY_RUNS_SQL, (), lambda r: {
            "type": "autopilot", "at": _iso(r.get("at")), "brand": r.get("brand"),
            "outcome": _text(r.get("outcome"), 20), "title": "", "detail": _text(r.get("detail"), 300)}),
        (_ACTIVITY_APPROVALS_SQL, (WS,), lambda r: {
            "type": "approval", "at": _iso(r.get("at")), "brand": r.get("brand"),
            "outcome": _text(r.get("outcome"), 20), "title": _text(r.get("title"), 200), "detail": ""}),
        (_ACTIVITY_PUBLICATIONS_SQL, (WS,), lambda r: {
            "type": "publication", "at": _iso(r.get("at")), "brand": r.get("brand"),
            "outcome": _text(r.get("outcome"), 20), "title": _text(r.get("title"), 200),
            "handed_off": r.get("handed_off") is True,
            "detail": _text(r.get("channel"), 40)}),
    )
    for sql, params, shape in reads:
        rows = _read(sql, params)
        if rows is None:
            if "activity" not in errors:
                errors.append("activity")
            continue
        events.extend(shape(r) for r in rows)
    events.sort(key=lambda e: e.get("at") or "", reverse=True)
    return events[:ACTIVITY_LIMIT]


def _publication_issues(errors: list[str]) -> list[dict]:
    rows = _read(f"""SELECT p.id::text, p.state, p.last_error, cv.title,
            ({dispatch.OWNER_RETRY_ELIGIBLE_SQL}) AS can_retry
        FROM publication p
        JOIN content_version cv ON cv.id = p.content_version_id AND cv.workspace_id = p.workspace_id
        WHERE p.workspace_id = %s::uuid AND p.state IN ('failed', 'unknown') AND NOT p.issue_dismissed
        ORDER BY p.updated_at DESC, p.id
        LIMIT 10""", (WS,))
    if rows is None:
        errors.append("publication issues")
    return [{
        "id": row["id"],
        "state": row["state"],
        "title": _text(row.get("title"), 200),
        "reason": _text(row.get("last_error"), 500).removeprefix("retryable: ").removeprefix("PublishError: ").strip(),
        "can_retry": row.get("can_retry") is True,
    } for row in rows or []]


def home() -> dict:
    content_waiting = _count(_CONTENT_WAITING_SQL)
    legacy_waiting = _count(_LEGACY_WAITING_SQL)
    waiting = (None if content_waiting is None and legacy_waiting is None
               else (content_waiting or 0) + (legacy_waiting or 0))
    ws = _read(creator_ui._WORKSPACE_SQL, (WS,))
    errors: list[str] = []
    brands = _brands(errors)
    activity = _activity(errors)
    issues = _publication_issues(errors)
    return {
        "workspace": _text((ws[0] if ws else {}).get("name"), 120) or None,
        "kpis": {
            "pipeline": _count(creator_ui._KPI_PIPELINE_SQL),
            "waiting": waiting,
            "scheduled": _count(creator_ui._KPI_SCHEDULED_SQL),
            "published": _count(creator_ui._KPI_PUBLISHED_SQL),
            "spend": _spend(_read(creator_ui._KPI_SPEND_SQL, (WS,))),
        },
        "brands": brands,
        "activity": activity,
        "publication_issues": issues,
        "errors": errors,
    }


@router.get("/api/home")
def api_home():
    return JSONResponse(home())


@router.post("/api/publication-issues/{publication_id}/{action}")
def api_publication_issue(publication_id: str, action: str):
    if action not in ("retry", "dismiss"):
        raise HTTPException(404, "Unknown publication issue action.")
    try:
        if action == "retry":
            dispatch.retry_once(publication_id)
        else:
            dispatch.dismiss_issue(publication_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    return JSONResponse({"status": "queued" if action == "retry" else "dismissed"})
