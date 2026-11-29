"""CreatorOS Lite dashboard — read-only, server-rendered.

Mounted by ``main.py`` with ``app.include_router(router)``. Read paths issue
SELECT queries only; writes are delegated: the two POST approval routes call the
``approval`` module, and the learning form posts to main.py's
``POST /creator/learning`` route. No SQL writes here, no DDL, no background work,
no external assets (no CDN, no JS framework, no build step).
``creator_schema`` is deliberately NOT imported here — applying the migration is
startup work for the integrator, as is the ``approval``/``report``/``providers``
modules (their imports are tolerated when absent so the dashboard still renders).

Honesty rules enforced by construction:
* a failed read is ``None`` (rendered as ``not connected``), an empty read is
  ``[]`` (rendered as a real 0 / empty state) — a missing source is never
  replaced by a number or an estimate;
* reach, revenue and inbox have no source in this build and are
  rendered in an explicitly greyed "not connected" block;
* every dynamic value is escaped with :func:`html.escape` before it reaches the
  HTML.

Column assumptions live in ``docs/RUNBOOK.md`` + ``creator_schema.py``; see
the SQL constants below, they are the single place the schema touches this file.
"""

import html
import json
import os
from datetime import datetime, timezone
from urllib.parse import quote, urlencode
from uuid import UUID

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

# The one DB seam: every read goes through db.query(WS, sql, params).
# creator_schema is intentionally not imported: this router never runs DDL.
from db import query, WS
from stage import TELEGRAM_HANDOFF_SQL

try:  # Week 2 module: tolerate its absence so the dashboard still renders.
    import approval
except ImportError:  # pragma: no cover - exercised only before approval.py lands
    approval = None

try:  # Weekly report (deployed later); the page says so when absent.
    import report
except ImportError:
    report = None

try:  # Provider registry (deployed later); the page says so when absent.
    import providers
except ImportError:
    providers = None

try:  # Stock adapters (Pexels/Pixabay); the stock page says so when absent.
    import stock
except ImportError:
    stock = None

try:  # Sound effects/music beds (Openverse); the sound page says so when absent.
    import sfx
except ImportError:
    sfx = None

try:  # Beat grid / onset detection; analyze() needs librosa, grid() never does.
    import beat
except ImportError:
    beat = None

try:  # Copy/caption generation (parallel module); the item page still renders.
    import caption as copy_module
    # "copy" is also a stdlib module: only the captions API counts as installed.
    if not (hasattr(copy_module, "generate") and hasattr(copy_module, "describe")):
        copy_module = None
except ImportError:
    copy_module = None

try:  # Local music backend status; forms post to main.py's routes, not this module.
    import music
except ImportError:
    music = None

router = APIRouter()

# --------------------------------------------------------------------------- #
# Reads: one SELECT per panel source, all tenant-scoped through query(WS, ...).
# --------------------------------------------------------------------------- #

_AWAITING = "awaiting migration"
_AWAITING_STATES = {"42P01", "42702", "42703", "42P10", "42883", "42704"}

_WORKSPACE_SQL = "select name, currency, timezone from workspace where id = %s::uuid"

_KPI_PIPELINE_SQL = (
    "select count(*)::int as n from content_version "
    "where workspace_id = %s::uuid "
    "and status in ('ideation','producing','review','approved','scheduled')"
)
_KPI_AWAITING_SQL = (
    "select count(*)::int as n from approval "
    "where workspace_id = %s::uuid and status = 'pending' "
    "and (expires_at is null or expires_at > now())"
)
_KPI_SCHEDULED_SQL = (
    "select count(*)::int as n from publication "
    "where workspace_id = %s::uuid and state = 'scheduled'"
)
_KPI_PUBLISHED_SQL = (
    "select count(*)::int as n from publication p "
    f"where workspace_id = %s::uuid and state = 'confirmed' and not {TELEGRAM_HANDOFF_SQL}"
)
_KPI_SPEND_SQL = (
    "select currency, coalesce(sum(settled_minor), 0)::bigint as minor "
    "from usage_entry where workspace_id = %s::uuid "
    "and occurred_at >= date_trunc('month', now()) "
    "group by currency order by currency"
)

# One query for the kanban: content_version plus the latest approval and
# publication row (lateral subqueries keep "no row" distinguishable from "row
# with nulls" — the card prints "no approval request" / "no publication row").
_PIPELINE_SQL = """
select cv.id, cv.title, cv.status, cv.version, cv.channel, cv.script, cv.created_at,
       a.id as approval_id, a.status as approval_status,
       a.snapshot_sha256 as approval_snapshot, a.expires_at,
       p.state as publication_state, p.due_at
  from content_version cv
  left join lateral (
        select id, status, snapshot_sha256, expires_at
          from approval
         where content_version_id = cv.id and workspace_id = cv.workspace_id
         order by created_at desc
         limit 1) a on true
  left join lateral (
        select state, due_at
          from publication
         where content_version_id = cv.id and workspace_id = cv.workspace_id
         order by created_at desc
         limit 1) p on true
 where cv.workspace_id = %s::uuid
   and cv.status in ('ideation','producing','review','scheduled')
 order by cv.created_at desc nulls last, cv.id
 limit 300
"""

# Approval actions: the POST routes act only on a content_version still in
# review, and reuse a pending approval or an approved-and-still-valid one.
_CONTENT_STATUS_SQL = (
    "select status from content_version "
    "where workspace_id = %s::uuid and id = %s::uuid"
)
_LATEST_APPROVAL_SQL = (
    "select id, status, snapshot_sha256, expires_at from approval "
    "where workspace_id = %s::uuid and content_version_id = %s::uuid "
    "order by created_at desc limit 1"
)
# The history page: approval fields plus the content title. "decided" is
# approved_at (approval has no decided_at column); note is the decision note.
_APPROVALS_SQL = """
select a.id, a.status, a.snapshot_sha256, a.expires_at, a.approved_at, a.note,
       a.content_version_id, cv.title as content_title
  from approval a
  left join content_version cv
         on cv.id = a.content_version_id and cv.workspace_id = a.workspace_id
 where a.workspace_id = %s::uuid
 order by a.created_at desc nulls last, a.id
 limit 100
"""

# Content detail page (/creator/item/{id}): one content_version plus its latest
# approval and every publication; the render block reads content_version.meta.
_ITEM_CONTENT_SQL = (
    "select id, title, script, channel, status, version, created_at, updated_at, meta "
    "from content_version where workspace_id = %s::uuid and id = %s::uuid"
)
_ITEM_APPROVAL_SQL = (
    "select status, snapshot_sha256, expires_at, approved_at from approval "
    "where workspace_id = %s::uuid and content_version_id = %s::uuid "
    "order by created_at desc limit 1"
)
_ITEM_PUBLICATIONS_SQL = (
    "select state, due_at, provider_id, confirmed_at, created_at from publication "
    "where workspace_id = %s::uuid and content_version_id = %s::uuid "
    "order by created_at desc limit 100"
)

# Stock page: optional attach_to targets (latest review/ideation content versions).
_STOCK_CONTENT_SQL = (
    "select id, title, status from content_version "
    "where workspace_id = %s::uuid and status in ('review','ideation') "
    "order by created_at desc limit 20"
)

# Sound page: the audio files already in MEDIA, as beat-analysis candidates. Like _ASSET_SQL
# below, `asset` is the legacy table (serial id, no workspace_id) and is deliberately not
# tenant-filtered; the suffix filter keeps the picker to what beat.py can actually decode.
_AUDIO_ASSET_SQL = (
    "select id, prompt, file, licence, model, created_at from asset "
    "where file ~* '\\.(flac|wav|mp3|ogg|oga|opus|m4a|aac|aif|aiff)$' "
    "order by created_at desc nulls last, id desc limit 50"
)

# The asset table is legacy (pre-CreatorOS): serial id and no workspace_id, so
# it is intentionally not tenant-filtered. creator_schema adds licence,
# source_url, model and prompt_sha256 by ALTER TABLE; if that migration has not
# run, the base query still renders the rest of the table.
_ASSET_SQL = (
    "select id, prompt, file, licence, source_url, model, created_at "
    "from asset order by created_at desc nulls last, id desc limit 100"
)
_ASSET_BASE_SQL = (
    "select id, prompt, file, created_at "
    "from asset order by created_at desc nulls last, id desc limit 100"
)
_ASSET_COUNT_SQL = "select count(*)::int as n from asset"

# usage_entry columns are integer minor units plus an explicit currency; the
# ledger is grouped by kind/unit/currency so a mixed-currency month cannot be
# summed into a fake single total.
_USAGE_MONTH_SQL = """
select kind, unit, currency, count(*)::int as entries,
       coalesce(sum(quantity), 0)::bigint as qty,
       coalesce(sum(reserved_minor), 0)::bigint as reserved,
       coalesce(sum(settled_minor), 0)::bigint as settled
  from usage_entry
 where workspace_id = %s::uuid
   and occurred_at >= date_trunc('month', now())
 group by kind, unit, currency
 order by kind, unit, currency
"""
_USAGE_RECENT_SQL = """
select occurred_at, kind, unit, quantity, reserved_minor, settled_minor,
       currency, provider, model
  from usage_entry
 where workspace_id = %s::uuid
 order by occurred_at desc nulls last, id desc
 limit 40
"""

# /creator/health counts: table name, read-only count SQL, params.
_HEALTH_TABLES = (
    ("workspace", "select count(*)::int as n from workspace where id = %s::uuid", (WS,)),
    ("content_version", "select count(*)::int as n from content_version "
                        "where workspace_id = %s::uuid", (WS,)),
    ("approval", "select count(*)::int as n from approval "
                 "where workspace_id = %s::uuid", (WS,)),
    ("publication", "select count(*)::int as n from publication "
                    "where workspace_id = %s::uuid", (WS,)),
    ("asset", "select count(*)::int as n from asset", ()),
    ("usage_entry", "select count(*)::int as n from usage_entry "
                    "where workspace_id = %s::uuid", (WS,)),
    ("jobs", "select count(*)::int as n from jobs where workspace_id = %s::uuid", (WS,)),
)

# --------------------------------------------------------------------------- #
# Styling — shadcn-style tokens, inline, no external asset, no JS.
# --------------------------------------------------------------------------- #

_CSS = """
/* shadcn-style tokens. Dark is the default shell; light follows the OS. Zinc neutrals. */
:root{color-scheme:dark light;--radius:.625rem;
--background:#09090b;--foreground:#fafafa;--card:#0f0f12;--card-foreground:#fafafa;
--muted:#18181b;--muted-foreground:#a1a1aa;--accent:#27272a;--accent-foreground:#fafafa;
--border:#27272a;--input:#3f3f46;--ring:#d9ff3f;
--primary:#d9ff3f;--primary-foreground:#09090b;--secondary:#27272a;--secondary-foreground:#fafafa;
--destructive:#f87171;--destructive-foreground:#09090b;--success:#4ade80;--warning:#fbbf24;
--shadow:0 1px 2px rgba(0,0,0,.4);--shadow-lg:0 12px 32px rgba(0,0,0,.5);
--font:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace}
@media (prefers-color-scheme:light){:root{--background:#fafafa;--foreground:#09090b;--card:#fff;
--card-foreground:#09090b;--muted:#f4f4f5;--muted-foreground:#52525b;--accent:#f4f4f5;
--accent-foreground:#18181b;--border:#e4e4e7;--input:#a1a1aa;--ring:#4b6b00;--primary:#4b6b00;
--primary-foreground:#fff;--secondary:#f4f4f5;--secondary-foreground:#18181b;--destructive:#b91c1c;
--destructive-foreground:#fff;--success:#15803d;--warning:#92400e;--shadow:0 1px 2px rgba(0,0,0,.06);
--shadow-lg:0 12px 32px rgba(0,0,0,.14)}}
*{box-sizing:border-box;border-color:var(--border)}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--background);color:var(--foreground);-webkit-font-smoothing:antialiased;
font:15px/1.55 var(--font);padding:0 16px 64px}
a{color:var(--primary);text-decoration:none}
a:hover{text-decoration:underline;text-underline-offset:3px}
:focus-visible{outline:2px solid var(--ring);outline-offset:2px;border-radius:4px}
.skip{position:absolute;left:-9999px;top:0;background:var(--foreground);color:var(--background);
padding:8px 16px;border-radius:0 0 var(--radius) 0;z-index:20;font-size:14px}
.skip:focus{left:0}
.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;
clip:rect(0,0,0,0);white-space:nowrap;border:0}
.wrap{max-width:1120px;margin:0 auto}
main{display:block;padding-top:24px}
main:focus{outline:0}
section{margin:0 0 32px}
.separator{height:1px;border:0;background:var(--border);margin:24px 0}

/* Shell: top bar + tabs-like nav */
header.site{display:flex;flex-wrap:wrap;gap:8px 24px;align-items:center;justify-content:space-between;
border-bottom:1px solid var(--border);padding:12px 0}
.brand{font-weight:650;font-size:18px;letter-spacing:-.02em;color:var(--foreground)}
.brand:hover{text-decoration:none}
.brand span{color:var(--primary)}
.sub{color:var(--muted-foreground);font-size:12px;margin:0}
nav{display:flex;flex-wrap:wrap;gap:4px;align-items:center}
nav a,.more summary{display:inline-flex;align-items:center;min-height:44px;padding:0 12px;
border-radius:calc(var(--radius) - 2px);color:var(--muted-foreground);font-size:14px;font-weight:500;
border:0;background:none;cursor:pointer}
nav a:hover,.more summary:hover,.more[open] summary{color:var(--foreground);background:var(--accent);
text-decoration:none}
nav a[aria-current="page"],.more.is-active summary{color:var(--foreground);background:var(--accent)}
.more{position:relative}
.more summary{list-style:none}
.more summary::-webkit-details-marker{display:none}
.more summary::after{content:"\\25BE";margin-left:6px;font-size:11px}
.more .menu{position:absolute;right:0;top:calc(100% + 4px);z-index:10;display:flex;flex-direction:column;
min-width:180px;padding:4px;background:var(--card);border:1px solid var(--border);
border-radius:var(--radius);box-shadow:var(--shadow-lg)}
.more .menu a{width:100%}
footer.site{border-top:1px solid var(--border);margin-top:48px;padding-top:16px;color:var(--muted-foreground);
font-size:12px;display:flex;flex-wrap:wrap;gap:8px 24px}
footer.site a{color:var(--muted-foreground);text-decoration:underline;text-underline-offset:3px}

/* Page header: title, one-line description, primary action at right */
.page-head{display:flex;flex-wrap:wrap;gap:16px;align-items:flex-start;justify-content:space-between;
margin:0 0 24px}
.page-head>div:first-child{min-width:0;flex:1 1 320px}
.page-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
h1{font-size:28px;line-height:1.15;font-weight:650;letter-spacing:-.02em;margin:0 0 4px}
h2{font-size:18px;line-height:1.3;font-weight:600;letter-spacing:-.01em;margin:0 0 12px}
h3{font-size:14px;line-height:1.4;font-weight:600;margin:0 0 4px}
.lede{color:var(--muted-foreground);font-size:14px;margin:0;max-width:72ch}
.dim{color:var(--muted-foreground)}
.mono{font-family:var(--mono);font-size:12px}
.note{color:var(--muted-foreground);font-size:13px;margin:8px 0 0;max-width:78ch}
.kbd{font:500 11px/1 var(--mono);padding:3px 6px;border:1px solid var(--border);border-bottom-width:2px;
border-radius:4px;background:var(--muted);color:var(--muted-foreground)}

/* Button */
.btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;min-height:44px;padding:0 16px;
font:500 14px/1 var(--font);white-space:nowrap;cursor:pointer;text-decoration:none;
border-radius:calc(var(--radius) - 2px);border:1px solid var(--input);background:transparent;
color:var(--foreground);transition:background-color .15s,border-color .15s}
.btn:hover{background:var(--accent);color:var(--accent-foreground);text-decoration:none}
.btn-default,.btn.ok{background:var(--primary);border-color:var(--primary);color:var(--primary-foreground)}
.btn-default:hover,.btn.ok:hover{background:var(--primary);color:var(--primary-foreground);filter:brightness(1.1)}
.btn-secondary{background:var(--secondary);border-color:var(--secondary);color:var(--secondary-foreground)}
.btn-secondary:hover{background:var(--secondary);filter:brightness(1.15)}
.btn-outline{background:transparent}
.btn-ghost{background:transparent;border-color:transparent}
.btn-destructive{background:var(--destructive);border-color:var(--destructive);color:var(--destructive-foreground)}
.btn-destructive:hover{background:var(--destructive);color:var(--destructive-foreground);filter:brightness(1.1)}
.btn.no{background:transparent;border-color:var(--destructive);color:var(--destructive)}
.btn.no:hover{background:color-mix(in srgb,var(--destructive) 12%,transparent);color:var(--destructive)}
.btn-sm{min-height:36px;padding:0 12px;font-size:13px}
.btn-lg{min-height:48px;padding:0 24px;font-size:15px}
@media (pointer:coarse){.btn-sm{min-height:44px}}
.btn:disabled{opacity:.5;cursor:not-allowed;pointer-events:none}
.actions{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0 0}
.actions form,.formactions form{margin:0}
.formactions{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center;margin-top:8px}

/* Card */
.card,.formpanel,.actioncard,.stockcard,.soundcard,.rev,.kpi{background:var(--card);
color:var(--card-foreground);border:1px solid var(--border);border-radius:var(--radius);
box-shadow:var(--shadow);min-width:0}
.card,.formpanel,.actioncard{display:flex;flex-direction:column;gap:12px;padding:20px;margin:0 0 12px}
.card:last-child{margin-bottom:0}
.card-header{display:flex;flex-direction:column;gap:4px}
.card-title{font-size:16px;font-weight:600;line-height:1.3;margin:0}
.card-description{color:var(--muted-foreground);font-size:13px;margin:0}
.card-content{display:flex;flex-direction:column;gap:12px}
.card-footer{display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding-top:4px}
.card .t{font-size:14px;font-weight:600;margin:0;overflow-wrap:anywhere}
.card .t a{color:var(--foreground)}
.card .t a:hover{color:var(--primary)}
.card .actions{margin:0}
.formpanel>h2{margin:0}
.meta{color:var(--muted-foreground);font-size:12px;display:flex;flex-wrap:wrap;gap:4px 8px;
align-items:center;margin:0}
.excerpt{color:var(--muted-foreground);font-size:13px;margin:0;overflow-wrap:anywhere}
.actioncard h3{margin:0;font-size:15px}
.actioncard form{display:grid;gap:12px;margin:0}
.actioncard .btn{justify-self:start}

.cardgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}
.cardgrid .card{margin:0}

/* KPI */
.kpis{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:0 0 32px;padding:0}
@media(min-width:640px){.kpis{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(min-width:1000px){.kpis{grid-template-columns:repeat(5,minmax(0,1fr))}}
.kpi{padding:16px;margin:0}
.kpi dt{color:var(--muted-foreground);font-size:13px;font-weight:500;margin:0 0 8px}
.kpi dd{margin:0}
.kpi-num{display:block;font-size:28px;font-weight:650;line-height:1.1;letter-spacing:-.02em;
font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.kpi-note{display:block;color:var(--muted-foreground);font-size:12px;margin-top:8px}
.kpi.is-off .kpi-num{color:var(--muted-foreground)}

/* Kanban */
.kanban{display:grid;grid-template-columns:1fr;gap:12px}
@media(min-width:720px){.kanban{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(min-width:1080px){.kanban{grid-template-columns:repeat(4,minmax(0,1fr))}}
.col{background:var(--muted);border:1px solid var(--border);border-radius:var(--radius);padding:12px;
min-width:0;margin:0}
.col .card{box-shadow:none;padding:12px}
.col h2{display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:14px;margin:0 0 12px}
.count{color:var(--muted-foreground);font-weight:500;font-size:12px;font-variant-numeric:tabular-nums}

/* Badge */
.badge{display:inline-flex;align-items:center;font-size:12px;font-weight:500;line-height:1;padding:4px 8px;
border-radius:999px;border:1px solid var(--border);color:var(--muted-foreground);background:transparent;
white-space:nowrap}
.badge-default,.badge.approved,.badge.scheduled,.badge.dispatching,.badge.processing{
background:color-mix(in srgb,var(--primary) 16%,transparent);color:var(--foreground);
border-color:color-mix(in srgb,var(--primary) 55%,transparent)}
.badge-secondary{background:var(--secondary);color:var(--secondary-foreground);border-color:transparent}
.badge-outline{background:transparent;color:var(--foreground)}
.badge-success,.badge.published,.badge.confirmed,.badge.done,.badge.configured{
color:var(--success);border-color:color-mix(in srgb,var(--success) 50%,transparent);
background:color-mix(in srgb,var(--success) 10%,transparent)}
.badge-warning,.badge.review,.badge.pending{color:var(--warning);
border-color:color-mix(in srgb,var(--warning) 50%,transparent);
background:color-mix(in srgb,var(--warning) 10%,transparent)}
.badge-destructive,.badge.failed,.badge.rejected,.badge.expired,.badge.revoked{color:var(--destructive);
border-color:color-mix(in srgb,var(--destructive) 50%,transparent);
background:color-mix(in srgb,var(--destructive) 10%,transparent)}

/* Table */
.tablewrap{overflow-x:auto;border:1px solid var(--border);border-radius:var(--radius);
background:var(--card);box-shadow:var(--shadow)}
table{border-collapse:collapse;width:100%;min-width:640px;font-size:14px}
caption{text-align:left;color:var(--muted-foreground);font-size:13px;padding:12px 16px 0}
th,td{padding:12px 16px;text-align:left;border-bottom:1px solid var(--border);vertical-align:top}
thead th{color:var(--muted-foreground);font-size:13px;font-weight:500;background:var(--muted);white-space:nowrap}
tbody tr:hover{background:color-mix(in srgb,var(--muted) 60%,transparent)}
tbody tr:last-child td{border-bottom:0}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.total td{font-weight:600;background:var(--muted)}

/* Alert */
.alert{border:1px solid var(--border);background:var(--card);color:var(--foreground);
border-radius:var(--radius);padding:12px 16px;margin:0 0 16px;font-size:14px;max-width:90ch}
.alert strong{font-weight:600}
.alert-success{border-color:color-mix(in srgb,var(--success) 55%,transparent);
background:color-mix(in srgb,var(--success) 8%,var(--card))}
.alert-success strong{color:var(--success)}
.alert-warning{border-color:color-mix(in srgb,var(--warning) 55%,transparent);
background:color-mix(in srgb,var(--warning) 8%,var(--card))}
.alert-warning strong{color:var(--warning)}
.alert-destructive{border-color:color-mix(in srgb,var(--destructive) 55%,transparent);
background:color-mix(in srgb,var(--destructive) 8%,var(--card))}
.alert-destructive strong{color:var(--destructive)}

/* Empty state */
.empty{color:var(--muted-foreground);font-size:14px;margin:0;padding:24px 12px;text-align:center;
border:1px dashed var(--border);border-radius:var(--radius)}
td .empty{border:0;padding:16px}
.col .empty{padding:16px 8px;font-size:13px}
.notconn{color:var(--muted-foreground);font-size:13px;margin:0;padding:12px;border:1px dashed var(--border);
border-radius:var(--radius);text-align:center}
.off{background:var(--muted);border:1px dashed var(--border);border-radius:var(--radius);padding:20px;
color:var(--muted-foreground);margin:0 0 32px}
.off h2{color:var(--foreground)}
.off p{max-width:80ch;margin:0}
.off-grid{display:grid;grid-template-columns:1fr;gap:12px;margin-top:16px}
@media(min-width:640px){.off-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
.off-tile{border:1px dashed var(--border);border-radius:var(--radius);padding:12px 16px}
.off-state{font-size:12px;font-weight:600;color:var(--muted-foreground);margin:0 0 4px}
.off-why{font-size:13px;margin:0;color:var(--muted-foreground)}

/* Form: label above input, help and error text under it */
.formgrid{display:grid;gap:16px}
@media(min-width:720px){.formgrid{grid-template-columns:1fr 1fr}.formgrid .wide{grid-column:1/-1}}
.newcontent{max-width:720px}
form.newcontent:not(.formpanel),.stack{display:grid;gap:16px}
.formpanel .card-header{margin-bottom:4px}
.field{display:flex;flex-direction:column;gap:8px;min-width:0;border:0;padding:0;margin:0}
.field label,.label,legend{font-size:14px;font-weight:500;line-height:1.2;color:var(--foreground);padding:0}
.field .note,.help{font-size:13px;color:var(--muted-foreground);margin:0}
.field-error,.error-text{font-size:13px;color:var(--destructive);margin:0}
.input,input[type="text"],input[type="search"],input[type="number"],input[type="password"],
input[type="datetime-local"],.textarea,textarea,.select,select{font:14px/1.4 var(--font);
color:var(--foreground);background:transparent;border:1px solid var(--input);
border-radius:calc(var(--radius) - 2px);padding:0 12px;min-height:44px;width:100%;max-width:100%;
box-shadow:var(--shadow)}
textarea,.textarea{padding:10px 12px;resize:vertical;min-height:96px}
select option{background:var(--card);color:var(--foreground)}
::placeholder{color:var(--muted-foreground);opacity:.8}
input:focus-visible,textarea:focus-visible,select:focus-visible{outline:2px solid var(--ring);
outline-offset:2px;border-color:var(--ring)}
input[aria-invalid="true"],.is-invalid{border-color:var(--destructive)}
input[type="checkbox"],input[type="radio"]{width:20px;height:20px;margin:0;accent-color:var(--primary);flex:none}
.check{display:flex;align-items:flex-start;gap:12px;min-height:44px;padding:10px 0;font-size:14px;cursor:pointer}
.check input{margin-top:1px}
.check small{display:block;color:var(--muted-foreground);font-size:13px;font-weight:400;margin-top:2px}
.check strong{font-weight:500}
.channels{display:grid;gap:4px}
.channel-row{display:grid;grid-template-columns:minmax(120px,160px) 1fr;gap:8px 12px;align-items:center}
@media(max-width:560px){.channel-row{grid-template-columns:1fr}}
.channel-row .check{padding:0}
.schedule{display:flex;flex-wrap:wrap;gap:8px;align-items:flex-end;margin:0}
.schedule .field{flex:1 1 190px}
.schedule input{max-width:240px}

/* Tabs-like segmented control */
.segmented{display:inline-flex;gap:4px;margin:0 0 16px;background:var(--muted);border-radius:var(--radius);
padding:4px}
.segmented a{display:inline-flex;align-items:center;min-height:36px;padding:0 12px;
border-radius:calc(var(--radius) - 4px);color:var(--muted-foreground);font-size:14px;font-weight:500}
.segmented a:hover{color:var(--foreground);text-decoration:none}
.segmented a[aria-current="page"]{background:var(--card);color:var(--foreground);box-shadow:var(--shadow)}

/* Content detail, media, lists */
.learnings{margin:0;padding-left:20px;color:var(--muted-foreground);font-size:14px;line-height:1.7}
.itemhead{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;margin:0 0 8px}
.itemhead h1{margin:0}
.itemmeta{color:var(--muted-foreground);font-size:13px;margin:0 0 24px}
.script{background:var(--muted);border:1px solid var(--border);border-radius:var(--radius);padding:16px;
white-space:pre-wrap;overflow-wrap:anywhere;font:13px/1.55 var(--mono);color:var(--foreground);
margin:0 0 16px;max-height:420px;overflow:auto}
.videowrap{display:grid;gap:16px;margin:0 0 8px}
@media(min-width:720px){.videowrap{grid-template-columns:minmax(200px,320px) 1fr;align-items:start}}
video.preview{width:100%;max-width:320px;border-radius:var(--radius);border:1px solid var(--border);background:#000}
img.thumb{width:100%;max-width:320px;border-radius:var(--radius);border:1px solid var(--border)}
.preview-img{width:100%;max-width:360px;border-radius:var(--radius);border:1px solid var(--border);display:block}
.stocksearch{display:grid;gap:16px;max-width:720px;margin:0 0 24px}
.stockgrid{display:grid;grid-template-columns:1fr;gap:16px;margin:0 0 8px}
@media(min-width:640px){.stockgrid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(min-width:1000px){.stockgrid{grid-template-columns:repeat(4,minmax(0,1fr))}}
.stockcard,.soundcard{padding:12px}
.stockcard img{width:100%;height:160px;object-fit:cover;border-radius:calc(var(--radius) - 2px);
border:1px solid var(--border);background:var(--muted);display:block;margin-bottom:8px}
.stockcard .photog{font-size:13px;color:var(--muted-foreground);margin:0 0 4px;overflow-wrap:anywhere}
.soundcard .title{font-size:14px;margin:0 0 4px;overflow-wrap:anywhere}
.soundcard .meta{margin:0 0 8px;overflow-wrap:anywhere}
.stockcard form,.soundcard form{margin-top:8px}
.metricrow{display:flex;flex-wrap:wrap;gap:8px 24px;margin:0 0 16px;font-size:14px}
.metricrow span{color:var(--muted-foreground)}
.metricrow strong{font-variant-numeric:tabular-nums}
.beatlist{margin:0 0 12px;padding-left:20px;font:13px var(--mono);columns:1}
@media(min-width:720px){.beatlist{columns:3}}
.actiongrid{display:grid;grid-template-columns:1fr;gap:16px}
@media(min-width:720px){.actiongrid{grid-template-columns:repeat(2,minmax(0,1fr))}}
.facts{display:grid;grid-template-columns:auto 1fr;gap:4px 16px;margin:0 0 12px;font-size:14px}
.facts dt{color:var(--muted-foreground)}
.facts dd{margin:0;overflow-wrap:anywhere}
.copytext{white-space:pre-wrap;overflow-wrap:anywhere;margin:0}
audio{max-width:100%;margin-top:8px}
.swatch{display:inline-block;width:14px;height:14px;border-radius:4px;border:1px solid var(--border);
vertical-align:-2px;margin-right:8px}

/* Review cards: media on top */
.revgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:16px}
.rev{overflow:hidden;display:flex;flex-direction:column}
.rev img,.rev video{width:100%;display:block;background:var(--muted);aspect-ratio:4/5;object-fit:contain;
border-bottom:1px solid var(--border)}
.rev .in{padding:16px;display:flex;flex-direction:column;gap:12px;flex:1}
.rev .txt{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}
.rev .prompt{color:var(--muted-foreground);font-size:13px;margin:0;overflow-wrap:anywhere;display:-webkit-box;
-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.rev .actions{margin-top:auto}

/* Login */
.auth{min-height:60vh;display:grid;place-items:center}
.auth .card{width:100%;max-width:400px;padding:24px;margin:0}
.auth .btn{width:100%}

@media (prefers-reduced-motion:reduce){*,*::before,*::after{transition:none!important;animation:none!important;
scroll-behavior:auto!important}}
"""

_NAV = (
    ("/creator", "Home"),
    ("/review", "Review"),
    ("/creator/design", "Design"),
    ("/creator/brands", "Brands"),
    ("/creator/pipeline", "Pipeline"),
    ("/creator/assets", "Assets"),
    ("/creator/approvals", "Approvals"),
    ("/creator/stock", "Stock"),
    ("/creator/sound", "Sound"),
    ("/creator/cost", "Cost"),
    ("/creator/report", "Report"),
    ("/creator/provider-status", "Providers"),
)

_TZ_LABEL = os.environ.get("TZ", "server local time")

# Source-free panels: rendered greyed, never with sample numbers.
_NOT_CONNECTED = (
    ("Reach &amp; followers", "No analytics readback is connected."),
    ("Revenue", "No commercial feed is connected; the usage ledger is spend, not revenue."),
    ("Inbox replies", "No inbox integration is connected."),
)


# --------------------------------------------------------------------------- #
# Small rendering helpers. Every helper that emits HTML escapes its dynamic
# input; cell helpers are the only ones allowed to return raw markup, and they
# always escape the value they interpolate.
# --------------------------------------------------------------------------- #


def _esc(value) -> str:
    """Escape one dynamic value for text or attribute context."""
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def _clip(value, limit: int = 160) -> str:
    """Collapse whitespace and clip for a card/table cell."""
    text = " ".join(("" if value is None else str(value)).split())
    if len(text) <= limit:
        return text
    return text[: max(limit - 1, 0)].rstrip() + "…"


def _cell(value, dash: bool = True) -> str:
    """Plain text for a table cell: None/blank becomes an em dash."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return "—" if dash else ""
    return str(value)


def _num(value) -> str:
    """Integer count formatted for a KPI/cell; unreadable input is 'not connected'."""
    if value is None:
        return "—"
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "—"


def _dt(value) -> str:
    """Server-local timestamp (container TZ, e.g. Asia/Riyadh) or an em dash."""
    if value is None:
        return "—"
    if isinstance(value, datetime):
        try:
            value = value.astimezone()
        except (OSError, ValueError):
            pass
        return _esc(value.strftime("%Y-%m-%d %H:%M"))
    return _esc(value)


def _money(minor, currency=None) -> str:
    """Integer minor units -> 'USD 12.34'. Never guesses a currency."""
    if minor is None:
        return "—"
    try:
        units = int(minor)
    except (TypeError, ValueError):
        return "—"
    sign = "-" if units < 0 else ""
    units = abs(units)
    amount = f"{sign}{units // 100:,}.{units % 100:02d}"
    code = _esc(currency) if currency else ""
    return f"{code} {amount}".strip()


def _short_id(value) -> str:
    """8-char id with the full value in a title attribute."""
    text = "" if value is None else str(value)
    if not text:
        return "—"
    short = text[:8] if len(text) > 8 else text
    return f'<span class="mono" title="{_esc(text)}">{_esc(short)}</span>'


def _short_hash(value, width: int = 12) -> str:
    """Short hash prefix (default 12) with the full value in a title attribute."""
    text = "" if value is None else str(value).strip()
    if not text:
        return "—"
    return f'<span class="mono" title="{_esc(text)}">{_esc(text[:width])}</span>'


def _badge(value) -> str:
    """Status pill; the class is sanitised to [a-z0-9] before it reaches HTML."""
    text = "" if value is None else str(value).strip()
    label = text.lower() if text else "unknown"
    css = "".join(ch for ch in label if ch.isalnum()) or "unknown"
    return f'<span class="badge {css}">{_esc(label)}</span>'


def _month_label() -> str:
    try:
        return datetime.now().strftime("%B %Y")
    except (ValueError, OSError):
        return "this month"


def _failure(exc: Exception) -> str:
    """Short failure label; missing tables/columns become 'awaiting migration'."""
    state = getattr(exc, "sqlstate", None)
    if not state:
        diag = getattr(exc, "diag", None)
        state = getattr(diag, "sqlstate", None) if diag is not None else None
    if state in _AWAITING_STATES:
        return _AWAITING
    return type(exc).__name__


def _read(sql: str, params=()):
    """One read via db.query. Returns ``(rows, label, fatal)``; rows is None on failure."""
    try:
        return query(WS, sql, params), "", False
    except psycopg.Error as exc:
        fatal = isinstance(exc, (psycopg.OperationalError, psycopg.InterfaceError))
        return None, _failure(exc), fatal
    except Exception as exc:  # defensive: a broken helper must not 500 the page
        return None, type(exc).__name__, False


class _Source:
    """Per-request read state: None = failed (not connected), [] = real empty.

    After a fatal connection error the remaining reads short-circuit, so a dead
    database costs one timeout per page instead of one per panel.
    """

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.failed: set[str] = set()
        self.down = False

    def rows(self, sql: str, params=(), table: str = ""):
        if self.down:
            if table:
                self.failed.add(table)
            return None
        rows, label, fatal = _read(sql, params)
        if label:
            self.errors.append(label)
            if table:
                self.failed.add(table)
            if fatal:
                self.down = True
            return None
        return rows

    @property
    def awaiting(self) -> bool:
        return _AWAITING in self.errors


def _scalar(src: _Source, sql: str, table: str, params=(WS,)):
    """One integer count; None means the source is unavailable."""
    rows = src.rows(sql, params, table=table)
    if rows is None:
        return None
    if not rows:
        return 0
    value = rows[0].get("n")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _workspace(src: _Source):
    rows = src.rows(_WORKSPACE_SQL, (WS,), table="workspace")
    if not rows:
        return None
    return rows[0]


def _th(label: str, cls: str = "") -> str:
    attr = f' class="{cls}"' if cls else ""
    return f'<th scope="col"{attr}>{_esc(label)}</th>'


def _td_text(value, cls: str = "") -> str:
    attr = f' class="{cls}"' if cls else ""
    return f"<td{attr}>{_esc(_cell(value))}</td>"


def _td_html(inner: str, cls: str = "") -> str:
    """Cell whose markup was built by an escaping helper in this module."""
    attr = f' class="{cls}"' if cls else ""
    return f"<td{attr}>{inner}</td>"


def _table(caption: str, columns, rows_html: str, empty: str, note: str = "") -> str:
    head = "".join(_th(label, cls) for label, cls in columns)
    if rows_html:
        body = f"<tbody>{rows_html}</tbody>"
    else:
        body = (
            f'<tbody><tr><td colspan="{len(columns)}">'
            f'<p class="empty">{_esc(empty)}</p></td></tr></tbody>'
        )
    footer = f'<p class="note">{_esc(note)}</p>' if note else ""
    return (
        '<div class="tablewrap"><table>'
        f"<caption>{_esc(caption)}</caption>"
        f"<thead><tr>{head}</tr></thead>{body}</table></div>{footer}"
    )


def _not_connected(message: str) -> str:
    return (
        '<p class="notconn">not connected</p>'
        f'<p class="note">{_esc(message)}</p>'
    )


def _banner(src: _Source) -> str:
    if not src.errors:
        return ""
    parts = []
    if src.awaiting:
        parts.append(
            "<strong>Awaiting migration.</strong> CreatorOS tables or columns are missing, "
            "so the affected panels are marked <em>not connected</em> — never zero, never an "
            "estimate."
        )
    others = sorted({label for label in src.errors if label != _AWAITING})
    if others:
        if src.down:
            parts.append(
                "<strong>Database unavailable.</strong> The page shell renders; every panel is "
                "<em>not connected</em>."
            )
        else:
            parts.append(
                "<strong>Read failed</strong> (" + _esc(", ".join(others)) + "): the affected "
                "panels are <em>not connected</em>."
            )
    css = "alert alert-destructive" if src.down else "alert alert-warning"
    return f'<div class="{css}" role="status">{" ".join(parts)}</div>'


# Flash messages accepted from ?msg= after a POST redirect. Query text is never
# trusted: only these keys render, and every substitution is escaped.
_FLASH = {
    "approved": ("alert-success", "Approved.", "The approval was recorded with its snapshot hash."),
    "rejected": ("alert-success", "Rejected.", "The rejection was recorded."),
    "created": ("alert-success", "Created.", "The content version is in the pipeline with status review."),
    "scheduled": ("alert-success", "Scheduled.",
                  "The publication is scheduled; dispatch re-checks the approval before sending."),
    "learning": ("alert-success", "Learning recorded.",
                 "The note was saved and attached to the content version."),
    "asset": ("alert-success", "Asset imported.",
              "The stock asset was saved with its licence and source."),
    "sfx": ("alert-success", "Sound imported.",
            "The clip was saved with its licence and source page."),
    "attached": ("alert-success", "Asset attached.",
                 "The asset id was added to the content version."),
    "music": ("alert-success", "Music generated.",
              "The track was saved and recorded in the asset table."),
    "captions": ("alert-success", "Captions generated.",
                 "Caption, hashtags and alt text were stored in meta.copy."),
    "render_queued": ("alert-success", "Render queued.",
                      "The render job is queued; this page updates when it lands."),
    "error": ("alert-destructive", "Action failed.", "The action could not be completed."),
}


def _flash(request: Request) -> str:
    """Top banner for ?msg=approved|rejected|created|scheduled|error (+ escaped detail)."""
    msg = str(request.query_params.get("msg") or "").strip().lower()
    if msg not in _FLASH:
        return ""
    css, title, default = _FLASH[msg]
    detail = _clip(request.query_params.get("detail") or "", 200)
    text = _esc(detail) if (msg == "error" and detail) else _esc(default)
    return (
        f'<div class="alert {css}" role="status">'
        f"<strong>{_esc(title)}</strong> {text}</div>"
    )


def _heading(title: str, lede: str, action: str = "") -> str:
    """Page header on every page: title, one-line description, optional primary action at right.

    ``action`` is trusted markup built by the caller (a ``.btn`` link), never user input.
    """
    actions = f'<div class="page-actions">{action}</div>' if action else ""
    return (f'<div class="page-head"><div><h1>{_esc(title)}</h1>'
            f'<p class="lede">{_esc(lede)}</p></div>{actions}</div>')


def _page(title: str, active: str, body: str, workspace) -> str:
    name = ""
    if workspace is not None:
        label = str(workspace.get("name") or "").strip()
        if label:
            name = " · " + _esc(label)
    def link(href, label):
        current = ' aria-current="page"' if href == active else ""
        return f'<a href="{href}"{current}>{label}</a>'
    main_links = "".join(link(h, l) for h, l in _NAV[:6])
    more = _NAV[6:]
    is_more = " is-active" if any(h == active for h, _ in more) else ""
    nav = ('<nav aria-label="Factory pages">' + main_links
           + f'<details class="more{is_more}"><summary>More</summary><div class="menu">'
           + "".join(link(h, l) for h, l in more) + "</div></details></nav>")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark light">
<meta name="referrer" content="same-origin">
<title>{_esc(title)} · Factory</title>
<style>{_CSS}</style>
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<div class="wrap">
<header class="site">
<div><a class="brand" href="/creator">Factory<span>.</span></a>
<p class="sub">Make it, review it, then it posts{name}</p></div>
{nav}
</header>
<main id="main" tabindex="-1">
{body}
</main>
<footer class="site">
<span>Nothing posts without your approval</span>
<span>Times in {_esc(_TZ_LABEL)}</span>
<a href="https://lab.internal">Lab home</a>
<a href="/creator/health">health JSON</a>
</footer>
</div>
</body>
</html>"""


# --------------------------------------------------------------------------- #
# Panels.
# --------------------------------------------------------------------------- #


def _kpi(label: str, value_html: str, note: str, off: bool) -> str:
    css = "kpi is-off" if off else "kpi"
    return (
        f'<div class="{css}"><dt>{_esc(label)}</dt>'
        f'<dd><span class="kpi-num">{value_html}</span>'
        f'<span class="kpi-note">{_esc(note)}</span></dd></div>'
    )


def _spend_kpi(rows) -> tuple[str, str, bool]:
    if rows is None:
        return "—", "not connected", True
    if not rows:
        return "0", "no ledger entries this month", False
    codes = sorted({str(row.get("currency") or "") for row in rows})
    try:
        total = sum(int(row.get("minor") or 0) for row in rows)
    except (TypeError, ValueError):
        return "—", "unreadable ledger total", True
    if len(codes) > 1:
        return "multi-currency", "see the Cost page for per-currency rows", False
    return _money(total, codes[0] or "USD"), f"settled in {_month_label()}", False


def _kpis(src: _Source) -> str:
    pipeline = _scalar(src, _KPI_PIPELINE_SQL, "content_version")
    awaiting = _scalar(src, _KPI_AWAITING_SQL, "approval")
    scheduled = _scalar(src, _KPI_SCHEDULED_SQL, "publication")
    published = _scalar(src, _KPI_PUBLISHED_SQL, "publication")
    spend_rows = src.rows(_KPI_SPEND_SQL, (WS,), table="usage_entry")
    spend_value, spend_note, spend_off = _spend_kpi(spend_rows)
    cards = (
        _kpi("Posts in pipeline", _num(pipeline), "ideas to scheduled",
             pipeline is None),
        _kpi("Awaiting approval", _num(awaiting), "waiting on you",
             awaiting is None),
        _kpi("Scheduled", _num(scheduled), "queued to post", scheduled is None),
        _kpi("Published", _num(published), "already live", published is None),
        _kpi("Spend this month", spend_value, spend_note, spend_off),
    )
    return '<dl class="kpis">' + "".join(cards) + "</dl>"


# Autopilot cards: brands with plan.autopilot on, plus how many of their items wait in review.
_AUTOPILOT_BRANDS_SQL = (
    "select b.id, b.name, b.plan, "
    "(select count(*)::int from content_version cv "
    "where cv.brand_id = b.id and cv.status = 'review') as waiting "
    "from brand b where b.plan->>'autopilot' = 'true' "
    "order by b.name, b.id"
)
# autopilot_run is created lazily by autopilot.py, so it may not exist yet: it is read with
# _read() directly (not _Source) so a missing table shows no line instead of "awaiting migration".
_AUTOPILOT_LAST_SQL = (
    "select distinct on (brand_id) brand_id, at, outcome, detail "
    "from autopilot_run where brand_id = any(%s) "
    "order by brand_id, at desc"
)
_AUTOPILOT_OUTCOMES = {"made": "Made a post", "skipped": "Skipped", "failed": "Failed"}


def _autopilot_card(brand, last, show_run: bool = True) -> str:
    plan = brand.get("plan") if isinstance(brand.get("plan"), dict) else {}
    try:
        per_day = int(plan.get("per_day") or 0)
    except (TypeError, ValueError):
        per_day = 0
    try:
        waiting = int(brand.get("waiting") or 0)
    except (TypeError, ValueError):
        waiting = 0
    if plan.get("dry_run", True):
        state = '<span class="badge pending">On (dry run)</span>'
    else:
        state = '<span class="badge approved">On</span>'
    lines = [f'<p class="meta">{state}<span>{per_day} posts/day target</span>'
             f"<span>{waiting} waiting in review</span></p>"]
    if show_run and last is None:
        lines.append('<p class="excerpt">No autopilot run yet.</p>')
    elif show_run:
        at, outcome = last.get("at"), str(last.get("outcome") or "")
        detail = _clip(last.get("detail"), 200)
        iso = at.isoformat() if isinstance(at, datetime) else str(at or "")
        words = _AUTOPILOT_OUTCOMES.get(outcome, _clip(outcome, 40))
        text = f'<time datetime="{_esc(iso)}">{_dt(at)}</time>: {_esc(words)}'
        if detail:
            text += f". {_esc(detail)}"
        lines.append(f'<p class="excerpt">Last run {text}</p>')
    return (f'<article class="card"><h3 class="t">{_esc(str(brand.get("name") or "Unnamed brand"))}</h3>'
            + "".join(lines) + "</article>")


def _autopilot_section(src: _Source) -> str:
    """Home: one status card per autopilot brand. Empty or failed reads say so in plain words."""
    head = '<section aria-labelledby="autopilot"><h2 id="autopilot">Autopilot</h2>'
    brands = src.rows(_AUTOPILOT_BRANDS_SQL, (), table="brand")
    if brands is None:
        return head + '<p class="notconn">not connected</p></section>'
    if not brands:
        return (head + '<p class="note">Autopilot is off for every brand. Turn it on in '
                '<a href="/creator/brands">Brands</a>.</p></section>')
    runs: dict = {}
    runs_ok = False
    if not src.down:
        ids = [brand.get("id") for brand in brands]
        rows, _label, _fatal = _read(_AUTOPILOT_LAST_SQL, (ids,))
        if rows is not None:
            runs = {row.get("brand_id"): row for row in rows}
            runs_ok = True
    # runs_ok False: autopilot_run is missing or unreadable, so no run line is shown at all.
    cards = "".join(
        _autopilot_card(brand, runs.get(brand.get("id")), show_run=runs_ok) for brand in brands
    )
    return head + f'<div class="cardgrid">{cards}</div></section>'


_PIPELINE_COLUMNS = (
    ("ideation", "Ideation"),
    ("producing", "Producing"),
    ("review", "Review"),
    ("scheduled", "Scheduled"),
)


def _pipeline_rows(src: _Source):
    return src.rows(_PIPELINE_SQL, (WS,), table="content_version")


_NEW_CHANNELS = (
    ("youtube", "YouTube"),
    ("instagram", "Instagram"),
    ("tiktok", "TikTok"),
    ("linkedin", "LinkedIn"),
    ("x", "X"),
    ("threads", "Threads"),
)


def _new_content_form() -> str:
    """Compact create form; posts urlencoded to creator_api's POST /creator/content."""
    options = "".join(
        f'<option value="{_esc(value)}">{_esc(label)}</option>'
        for value, label in _NEW_CHANNELS
    )
    return f"""<section class="formpanel" aria-labelledby="new-content">
<div class="card-header"><h2 id="new-content" class="card-title">New content</h2>
<p class="card-description">Write a script and it goes to Review. Nothing posts until you approve it.</p></div>
<form class="newcontent" method="post" action="/creator/content"
      enctype="application/x-www-form-urlencoded">
<div class="formgrid">
<div class="field wide"><label for="new-title">Title</label>
<input id="new-title" name="title" type="text" maxlength="200" required
       autocomplete="off"></div>
<div class="field wide"><label for="new-script">Script</label>
<textarea id="new-script" name="script" rows="4" maxlength="8000" required></textarea></div>
<div class="field"><label for="new-channel">Channel</label>
<select id="new-channel" name="channel" required>{options}</select></div>
</div>
<div class="formactions"><button class="btn ok" type="submit">Create for review</button></div>
</form>
<p class="note">Created versions enter the pipeline with status review. Nothing publishes
without an approval.</p>
</section>"""


def _schedule_ready(row) -> bool:
    """Review card may be scheduled only when its latest approval is still valid."""
    if approval is None:
        return False
    if str(row.get("approval_status") or "") != "approved":
        return False
    approval_id = row.get("approval_id")
    if approval_id is None:
        return False
    return _approval_valid(approval_id)


def _schedule_form(row) -> str:
    """Datetime-local schedule form; posts urlencoded to POST /creator/schedule/{id}.

    creator_api reads a naive timestamp in the operator's zone (SCHEDULE_TZ, default
    Asia/Riyadh), so the field is labelled local time and the browser hint (min) uses
    the container's local clock (compose sets TZ=Asia/Riyadh).
    """
    cv_id = "" if row.get("id") is None else str(row.get("id"))
    if not cv_id:
        return ""
    action_id = _esc(cv_id)
    input_id = f"due-{action_id}"
    floor = datetime.now().strftime("%Y-%m-%dT%H:%M")
    return (
        '<form class="schedule" method="post" '
        f'action="/creator/schedule/{action_id}" '
        'enctype="application/x-www-form-urlencoded">'
        f'<div class="field"><label for="{input_id}">Publish at (local time — Asia/Riyadh)</label>'
        f'<input id="{input_id}" name="due_at" type="datetime-local" '
        f'min="{_esc(floor)}" required></div>'
        '<button class="btn" type="submit">Schedule</button>'
        "</form>"
    )


def _card_meta(row) -> str:
    bits = [_badge(row.get("status"))]
    version = row.get("version")
    if version is not None and str(version).strip():
        bits.append(f"<span>v{_esc(version)}</span>")
    channel = row.get("channel")
    if channel is not None and str(channel).strip():
        bits.append(f"<span>{_esc(_clip(channel, 40))}</span>")
    bits.append(f"<span>{_dt(row.get('created_at'))}</span>")
    return '<p class="meta">' + "".join(bits) + "</p>"


def _approval_forms(row) -> str:
    """Approve/reject POST forms for a review card; disabled if the module is absent."""
    cv_id = "" if row.get("id") is None else str(row.get("id"))
    if not cv_id:
        return ""
    action_id = _esc(cv_id)
    disabled = "" if approval is not None else " disabled"
    missing = "" if approval is not None else (
        '<p class="note">approval module not installed — actions disabled.</p>'
    )
    return (
        '<div class="actions">'
        f'<form method="post" action="/creator/approve/{action_id}">'
        '<input type="hidden" name="note" value="">'
        f'<button class="btn ok" type="submit"{disabled}>Approve</button></form>'
        f'<form method="post" action="/creator/reject/{action_id}">'
        '<input type="hidden" name="note" value="">'
        f'<button class="btn no" type="submit"{disabled}>Reject</button></form>'
        "</div>" + missing
    )


def _card(row, allow_schedule: bool = False) -> str:
    title_text = _esc(_clip(row.get("title") or "Untitled", 120))
    cv_id = "" if row.get("id") is None else str(row.get("id"))
    if cv_id:
        title_html = f'<a href="/creator/item/{_esc(cv_id)}">{title_text}</a>'
    else:
        title_html = title_text
    lines = [
        f'<h3 class="t">{title_html}</h3>',
        _card_meta(row),
    ]
    script = _clip(row.get("script"), 170)
    if script:
        lines.append(f'<p class="excerpt">{_esc(script)}</p>')
    status = str(row.get("status") or "")
    if status == "review":
        if row.get("approval_status") is not None:
            lines.append(
                f'<p class="excerpt">{_badge(row.get("approval_status"))} approval'
                f" · snapshot {_short_hash(row.get('approval_snapshot'))}"
                f" · expires {_dt(row.get('expires_at'))}</p>"
            )
        else:
            lines.append('<p class="excerpt"><span class="dim">no approval request</span></p>')
        lines.append(_approval_forms(row))
        if allow_schedule and str(row.get("approval_status") or "") == "approved":
            if _schedule_ready(row):
                lines.append(_schedule_form(row))
            else:
                lines.append(
                    '<p class="note">The latest approval is no longer valid (expired or the '
                    "content changed) — approve it again before scheduling.</p>"
                )
    elif status == "scheduled":
        if row.get("publication_state") is not None:
            lines.append(
                f'<p class="excerpt">{_badge(row.get("publication_state"))} publication'
                f" · due {_dt(row.get('due_at'))}</p>"
            )
        else:
            lines.append('<p class="excerpt"><span class="dim">no publication row</span></p>')
    return '<article class="card">' + "".join(lines) + "</article>"


def _column(status: str, label: str, rows, limit, schedule_forms: bool = False) -> str:
    if rows is None:
        count = "—"
        body = _not_connected("This column reads content_version, approval and publication.")
    else:
        matching = [row for row in rows if str(row.get("status") or "") == status]
        count = f"{len(matching):,}"
        if not matching:
            body = '<p class="empty">No cards in this column.</p>'
        else:
            shown = matching[:limit] if limit else matching
            body = "".join(_card(row, schedule_forms) for row in shown)
            if limit and len(matching) > limit:
                body += (
                    f'<p class="empty">+{len(matching) - limit:,} more — '
                    '<a href="/creator/pipeline">open the pipeline</a></p>'
                )
    return (
        f'<section class="col" aria-labelledby="col-{status}">'
        f'<h2 id="col-{status}">{_esc(label)}<span class="count">{count}</span></h2>'
        f"{body}</section>"
    )


def _kanban(rows, limit=None, schedule_forms: bool = False) -> str:
    columns = "".join(
        _column(status, label, rows, limit, schedule_forms)
        for status, label in _PIPELINE_COLUMNS
    )
    return '<div class="kanban">' + columns + "</div>"


def _not_connected_section() -> str:
    tiles = "".join(
        f'<div class="off-tile"><h3>{label}</h3>'
        '<p class="off-state">not connected</p>'
        f'<p class="off-why">{why}</p></div>'
        for label, why in _NOT_CONNECTED
    )
    return f"""<section class="off" aria-labelledby="notconnected">
<h2 id="notconnected">Not connected</h2>
<p class="off-why">These panels have no data source in this build. They stay dark on purpose:
no sample charts, no estimates, no placeholder numbers.</p>
<div class="off-grid">{tiles}</div>
</section>"""


def _asset_file(value) -> str:
    if value is None or not str(value).strip():
        return "—"
    name = str(value)
    if "/" in name or "\\" in name or ".." in name:
        return _esc(name)
    return f'<a href="/media/{_esc(quote(name, safe=""))}">{_esc(name)}</a>'


def _licence_cell(value, provenance: bool) -> str:
    if not provenance:
        return '<span class="badge unknown">awaiting migration</span>'
    if value is None or not str(value).strip():
        return '<span class="badge review">not recorded</span>'
    return _esc(_clip(value, 80))


def _provenance_cell(value, provenance: bool) -> str:
    if not provenance:
        return '<span class="badge unknown">awaiting migration</span>'
    return _esc(_clip(value, 60)) if value is not None and str(value).strip() else "—"


def _source_cell(value, provenance: bool) -> str:
    if not provenance:
        return '<span class="badge unknown">awaiting migration</span>'
    if value is None or not str(value).strip():
        return "—"
    text = str(value).strip()
    if text.lower().startswith(("http://", "https://")):
        return f'<a href="{_esc(text)}" rel="noreferrer noopener">{_esc(_clip(text, 56))}</a>'
    return _esc(_clip(text, 60))


def _asset_row(row, provenance: bool) -> str:
    cells = (
        _td_html(_short_id(row.get("id")), "num"),
        _td_html(_asset_file(row.get("file"))),
        _td_html(_esc(_clip(row.get("prompt") or "", 140)) or "—"),
        _td_html(_provenance_cell(row.get("model"), provenance)),
        _td_html(_licence_cell(row.get("licence"), provenance)),
        _td_html(_source_cell(row.get("source_url"), provenance)),
        _td_html(_dt(row.get("created_at"))),
    )
    return "<tr>" + "".join(cells) + "</tr>"


def _usage_month_table(rows) -> str:
    if rows is None:
        return _not_connected(
            "The cost aggregate reads usage_entry; without the migration there is no ledger."
        )
    body = "".join(
        "<tr>"
        + _td_text(row.get("kind"))
        + _td_text(row.get("unit"))
        + _td_text(_num(row.get("entries")), "num")
        + _td_text(_num(row.get("qty")), "num")
        + _td_html(_money(row.get("reserved"), row.get("currency")), "num")
        + _td_html(_money(row.get("settled"), row.get("currency")), "num")
        + _td_text(row.get("currency") or "—")
        + "</tr>"
        for row in rows
    )
    if rows:
        totals: dict[str, dict[str, int]] = {}
        for row in rows:
            code = str(row.get("currency") or "")
            bucket = totals.setdefault(
                code, {"entries": 0, "qty": 0, "reserved": 0, "settled": 0}
            )
            for key in ("entries", "qty", "reserved", "settled"):
                try:
                    bucket[key] += int(row.get(key) or 0)
                except (TypeError, ValueError):
                    pass
        for code, bucket in sorted(totals.items()):
            label = f"Total {code}" if code else "Total"
            body += (
                '<tr class="total">'
                + _td_text(label)
                + _td_text("")
                + _td_text(_num(bucket["entries"]), "num")
                + _td_text(_num(bucket["qty"]), "num")
                + _td_html(_money(bucket["reserved"], code), "num")
                + _td_html(_money(bucket["settled"], code), "num")
                + _td_text(code or "—")
                + "</tr>"
            )
    columns = (
        ("Kind", ""), ("Unit", ""), ("Entries", "num"), ("Quantity", "num"),
        ("Reserved", "num"), ("Settled", "num"), ("Currency", ""),
    )
    return _table(
        f"Usage ledger — {_month_label()} (integer minor units)",
        columns,
        body,
        "No usage entries this month.",
        note="settled_minor is the amount actually consumed; reserved_minor is a hold.",
    )


def _usage_recent_table(rows) -> str:
    if rows is None:
        return _not_connected("Recent entries read usage_entry.")
    body = "".join(
        "<tr>"
        + _td_html(_dt(row.get("occurred_at")))
        + _td_text(row.get("kind"))
        + _td_text(row.get("unit"))
        + _td_text(_num(row.get("quantity")), "num")
        + _td_html(_money(row.get("reserved_minor"), row.get("currency")), "num")
        + _td_html(_money(row.get("settled_minor"), row.get("currency")), "num")
        + _td_text(row.get("currency") or "—")
        + _td_text(
            " / ".join(
                part for part in (
                    _clip(row.get("provider"), 40) if row.get("provider") else "",
                    _clip(row.get("model"), 40) if row.get("model") else "",
                ) if part
            ) or "—"
        )
        + "</tr>"
        for row in rows
    )
    columns = (
        ("Time", ""), ("Kind", ""), ("Unit", ""), ("Quantity", "num"),
        ("Reserved", "num"), ("Settled", "num"), ("Currency", ""), ("Provider / model", ""),
    )
    return _table(
        "Recent ledger entries (latest 40)",
        columns,
        body,
        "No ledger entries yet.",
        note="Provider invoices are not connected; this table is our own ledger.",
    )


# --------------------------------------------------------------------------- #
# Report, providers and content-detail helpers.
# --------------------------------------------------------------------------- #

_PIPELINE_ORDER = (
    "ideation", "producing", "review", "approved", "scheduled", "published", "archived",
)


def _dt_iso(value) -> str:
    """ISO string (report.summary) -> the same display shape as _dt."""
    if isinstance(value, str):
        try:
            return _dt(datetime.fromisoformat(value.replace("Z", "+00:00")))
        except (TypeError, ValueError):
            return _esc(_clip(value, 40))
    return _dt(value)


def _summary_int(data, key):
    """One integer from report.summary; None stays '—' (never a made-up 0)."""
    if not isinstance(data, dict):
        return None
    value = data.get(key)
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _format_minor(minor, currency) -> str:
    """Use report.format_minor (currency exponent aware) when the module is present."""
    formatter = getattr(report, "format_minor", None) if report is not None else None
    if callable(formatter):
        try:
            return _esc(str(formatter(minor, currency)))
        except Exception:
            pass
    return _money(minor, currency)


def _pipeline_counts_table(pipeline) -> str:
    if not isinstance(pipeline, dict):
        return _not_connected("report.summary() did not return pipeline counts.")
    ordered = [status for status in _PIPELINE_ORDER if status in pipeline]
    ordered += sorted(status for status in pipeline if status not in _PIPELINE_ORDER)
    if not ordered:
        return '<p class="empty">No content versions in this workspace.</p>'
    rows, total = [], 0
    for status in ordered:
        try:
            count = int(pipeline.get(status))
        except (TypeError, ValueError):
            count = None
        if count is not None:
            total += count
        rows.append(
            "<tr>" + _td_html(_badge(status)) + _td_text(_num(count), "num") + "</tr>"
        )
    rows.append(
        '<tr class="total">' + _td_text("Total") + _td_text(_num(total), "num") + "</tr>"
    )
    return _table(
        "content_version by status (current rows, not windowed)",
        (("Status", ""), ("Count", "num")),
        "".join(rows),
        "No content versions in this workspace.",
    )


def _spend_table(spend) -> str:
    if not isinstance(spend, dict):
        return _not_connected("report.summary() did not return spend by currency.")
    if not spend:
        return '<p class="empty">No settled usage in this window.</p>'
    rows = "".join(
        "<tr>"
        + _td_text(currency or "—")
        + _td_html(_format_minor(minor, currency), "num")
        + "</tr>"
        for currency, minor in sorted(spend.items(), key=lambda item: str(item[0]))
    )
    return _table(
        "Settled spend by currency (window, minor units)",
        (("Currency", ""), ("Settled", "num")),
        rows,
        "No settled usage in this window.",
    )


def _learnings_list(learnings) -> str:
    if not isinstance(learnings, list):
        return _not_connected("report.summary() did not return learnings.")
    items = []
    for entry in learnings:
        if not isinstance(entry, dict):
            continue
        title = _esc(_clip(entry.get("title") or "", 160)) or "—"
        items.append(f'<li>{title} <span class="dim">· {_dt_iso(entry.get("created_at"))}</span></li>')
    if not items:
        return '<p class="empty">No learning notes yet.</p>'
    return '<ul class="learnings">' + "".join(items) + "</ul>"


_PROVIDER_JOB_LABELS = {
    "tts": "TTS",
    "music": "Music",
    "image": "Image",
    "video": "Video",
    "stock_image": "Stock image",
    "stock_video": "Stock video",
    "publish": "Publish",
}


def _configured_badge(value) -> str:
    if value is True:
        return '<span class="badge configured">configured</span>'
    return '<span class="badge unconfigured">not configured</span>'


def _provider_row(entry) -> str:
    env_required = entry.get("env_required")
    if isinstance(env_required, (list, tuple)):
        names = ", ".join(f'<span class="mono">{_esc(name)}</span>' for name in env_required)
        env_html = names or "—"
    else:
        env_html = "—"
    provider_cell = f'<div>{_esc(entry.get("id") or "—")}</div>'
    notes = _clip(entry.get("notes") or "", 140)
    if notes:
        provider_cell += f'<div class="dim">{_esc(notes)}</div>'
    return (
        "<tr>"
        + _td_html(provider_cell)
        + _td_text(entry.get("kind"))
        + _td_html(_configured_badge(entry.get("configured")))
        + _td_text(entry.get("licence"))
        + _td_text(entry.get("cost_hint"))
        + _td_html(env_html)
        + "</tr>"
    )


def _provider_sections(entries) -> str:
    jobs_order = tuple(getattr(providers, "JOBS", ()) or ()) if providers is not None else ()
    grouped: dict[str, list] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        grouped.setdefault(str(entry.get("job") or "other"), []).append(entry)
    ordered = [job for job in jobs_order if job in grouped]
    ordered += sorted(job for job in grouped if job not in ordered)
    sections = []
    for index, job in enumerate(ordered):
        rows = grouped[job]
        configured = sum(1 for row in rows if row.get("configured") is True)
        label = _PROVIDER_JOB_LABELS.get(job, job)
        section_id = f"providers-job-{index}"
        sections.append(
            f'<section aria-labelledby="{section_id}">'
            f'<h2 id="{section_id}">{_esc(label)}'
            f'<span class="count">{configured} of {len(rows)} configured</span></h2>'
            + _table(
                f"{label} providers ({len(rows)})",
                (("Provider", ""), ("Kind", ""), ("Configured", ""), ("Licence", ""),
                 ("Cost", ""), ("Env names", "")),
                "".join(_provider_row(row) for row in rows),
                "No providers registered for this job.",
            )
            + "</section>"
        )
    return "".join(sections)


def _meta_dict(value) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _render_url(relpath):
    """Only a flat ``renders/<file>`` path under MEDIA is linkable; else None."""
    text = "" if relpath is None else str(relpath).strip()
    if not text.startswith("renders/"):
        return None
    name = text[len("renders/"):]
    if not name or "/" in name or "\\" in name or ".." in name:
        return None
    if not all(ch.isalnum() or ch in "._-" for ch in name):
        return None
    return "/media/renders/" + name


def _render_block(content) -> str:
    meta = _meta_dict(content.get("meta"))
    stored = meta.get("render")
    render_meta = _meta_dict(meta.get("render_meta"))
    status = str(meta.get("render_status") or "").strip()
    music_html = _music_meta_block(render_meta)
    if not stored:
        note = (
            '<p class="empty">No render yet.</p>'
            '<p class="note">A render job writes <span class="mono">renders/&lt;id&gt;.mp4</span> '
            "and records it under content_version.meta.render; nothing is shown until that key "
            "exists.</p>"
        )
        if status:
            note += f'<p class="note">render status: {_esc(status)}</p>'
        return note + music_html
    video_url = _render_url(stored)
    fallback = ""
    if video_url is None:
        content_id = str(content.get("id") or "")
        video_url = "/media/renders/" + quote(content_id, safe="") + ".mp4"
        fallback = (
            '<p class="note">The stored render path is not servable under /media/renders; the '
            "player below uses the canonical file name.</p>"
        )
    thumbnail_url = _render_url(render_meta.get("thumbnail"))
    info = []
    if status:
        info.append(_badge(status))
    seconds = render_meta.get("audio_seconds")
    if isinstance(seconds, (int, float)) and not isinstance(seconds, bool):
        info.append(f"<span>{_esc(seconds)}s audio</span>")
    slides = render_meta.get("slides")
    if isinstance(slides, int) and not isinstance(slides, bool):
        info.append(f"<span>{_esc(slides)} slides</span>")
    info_html = ('<p class="meta">' + "".join(info) + "</p>") if info else ""
    thumb_html = (
        f'<a href="{_esc(video_url)}"><img class="thumb" src="{_esc(thumbnail_url)}" '
        'alt="Render thumbnail"></a>'
        if thumbnail_url
        else '<p class="note">No thumbnail recorded for this render.</p>'
    )
    return (
        '<div class="videowrap">'
        f'<video controls src="{_esc(video_url)}" preload="metadata" class="preview"></video>'
        f"<div>{info_html}{thumb_html}</div>"
        "</div>" + fallback + music_html
    )


def _item_approval_table(row, connected: bool = True) -> str:
    if not connected:
        return _not_connected("The approval panel reads the approval table.")
    if not row:
        return '<p class="empty">No approval request yet.</p>'
    rows = (
        "<tr>" + _td_text("Status") + _td_html(_badge(row.get("status"))) + "</tr>"
        + "<tr>" + _td_text("Snapshot")
        + _td_html(_short_hash(row.get("snapshot_sha256"), 12)) + "</tr>"
        + "<tr>" + _td_text("Expires") + _td_html(_dt(row.get("expires_at"))) + "</tr>"
        + "<tr>" + _td_text("Decided") + _td_html(_dt(row.get("approved_at"))) + "</tr>"
    )
    return _table(
        "Latest approval", (("Field", ""), ("Value", "")), rows, "No approval request yet."
    )


def _item_publications_table(rows, connected: bool = True) -> str:
    if not connected:
        return _not_connected("The publications panel reads the publication table.")
    if not rows:
        return '<p class="empty">No publication scheduled yet.</p>'
    body = "".join(
        "<tr>"
        + _td_html(_badge(row.get("state")))
        + _td_html(_dt(row.get("due_at")))
        + _td_text(row.get("provider_id") or "—")
        + _td_html(_dt(row.get("confirmed_at")))
        + "</tr>"
        for row in rows
    )
    return _table(
        "Publications (latest 100)",
        (("State", ""), ("Due", ""), ("Provider id", ""), ("Confirmed", "")),
        body,
        "No publication scheduled yet.",
    )


def _learning_form(content_id: str) -> str:
    cid = _esc(content_id)
    return f"""<section class="formpanel" aria-labelledby="learning">
<h2 id="learning">Record a learning</h2>
<form class="newcontent" method="post" action="/creator/learning"
      enctype="application/x-www-form-urlencoded">
<input type="hidden" name="content_version_id" value="{cid}">
<div class="formgrid">
<div class="field wide"><label for="learning-title">Title</label>
<input id="learning-title" name="title" type="text" maxlength="200" required
       autocomplete="off"></div>
<div class="field wide"><label for="learning-body">What worked</label>
<textarea id="learning-body" name="body" rows="4" maxlength="4000"></textarea></div>
</div>
<div class="formactions"><button class="btn" type="submit">Save learning</button></div>
</form>
<p class="note">The note is stored with this content version by the learning-notes API.</p>
</section>"""


def _error_page(title: str, message: str, status_code: int = 404) -> HTMLResponse:
    body = (
        _heading(title, message)
        + '<p class="note"><a href="/creator/pipeline">Back to the pipeline →</a></p>'
    )
    return HTMLResponse(_page(title, "/creator/pipeline", body, None), status_code=status_code)


# --------------------------------------------------------------------------- #
# Stock, copy and item-action helpers.
# --------------------------------------------------------------------------- #


def _safe_http_url(value):
    """Only http(s) URLs are rendered as links/images; anything else is plain text."""
    text = "" if value is None else str(value).strip()
    if not text.lower().startswith(("http://", "https://")):
        return None
    return text


def _media_file_url(value):
    """Flat file under MEDIA -> /media/<name>; None for any path traversal or subdir."""
    text = "" if value is None else str(value).strip()
    if not text or "/" in text or "\\" in text or ".." in text:
        return None
    if not all(ch.isalnum() or ch in "._-" for ch in text):
        return None
    return "/media/" + text


def _stock_problem(exc) -> str:
    """Safe banner text for a stock failure: env names for a missing key, else the message."""
    env_names = getattr(exc, "env_names", None)
    if env_names:
        return "not configured — set " + "/".join(str(name) for name in env_names)
    text = str(exc).strip()
    return _clip(text, 200) if text else type(exc).__name__


def _stock_status_line(status_table) -> str:
    if not isinstance(status_table, dict):
        return ""
    parts = []
    for provider_name in ("pexels", "pixabay"):
        info = status_table.get(provider_name)
        info = info if isinstance(info, dict) else {}
        if info.get("configured") is True:
            parts.append(f"{provider_name.capitalize()}: configured")
        else:
            env_names = [str(name) for name in (info.get("env_required") or [])]
            suffix = f" (set {', '.join(env_names)})" if env_names else ""
            parts.append(f"{provider_name.capitalize()}: not configured{suffix}")
    return " · ".join(parts)


def _content_options(rows) -> str:
    """Attach-to options for the latest review/ideation content versions."""
    if rows is None:
        return '<option value="">content list unavailable</option>'
    if not rows:
        return '<option value="">— no review/ideation content —</option>'
    options = ['<option value="">— do not attach —</option>']
    for row in rows:
        content_id = row.get("id")
        if content_id is None:
            continue
        label = _clip(row.get("title") or "Untitled", 80)
        status = str(row.get("status") or "")
        options.append(
            f'<option value="{_esc(content_id)}">{_esc(label)} ({_esc(status)})</option>'
        )
    return "".join(options)


def _stock_search_form(provider: str, query: str) -> str:
    def selected(value: str) -> str:
        return " selected" if provider == value else ""

    return (
        '<form class="stocksearch" method="get" action="/creator/stock">'
        '<div class="formgrid">'
        '<div class="field"><label for="stock-provider">Provider</label>'
        '<select id="stock-provider" name="provider">'
        f'<option value="pexels"{selected("pexels")}>Pexels</option>'
        f'<option value="pixabay"{selected("pixabay")}>Pixabay</option>'
        "</select></div>"
        '<div class="field"><label for="stock-q">Search</label>'
        f'<input id="stock-q" name="q" type="text" maxlength="200" value="{_esc(query)}" '
        "required></div></div>"
        '<div class="formactions"><button class="btn" type="submit">Search</button></div>'
        "</form>"
    )


def _stock_card(result, index: int, options_html: str, provider: str) -> str:
    preview = _safe_http_url(result.get("preview_url")) or _safe_http_url(result.get("url"))
    image_html = (
        f'<img src="{_esc(preview)}" alt="Stock photo preview" loading="lazy" '
        'referrerpolicy="no-referrer">'
        if preview
        else '<p class="empty">No preview image.</p>'
    )
    photographer = _esc(_clip(result.get("photographer") or "unknown photographer", 80))
    width, height = result.get("width"), result.get("height")
    dimension_html = ""
    if (isinstance(width, int) and not isinstance(width, bool)
            and isinstance(height, int) and not isinstance(height, bool)):
        dimension_html = f" · {_esc(width)}×{_esc(height)}"
    source = _safe_http_url(result.get("source_page"))
    source_html = (
        f' · <a href="{_esc(source)}" rel="noreferrer noopener">source page</a>'
        if source else ""
    )
    try:
        payload = json.dumps(result, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        payload = "{}"
    select_id = f"attach-{provider}-{index}"
    return (
        f'<article class="stockcard">{image_html}'
        f'<p class="photog">{photographer}{dimension_html}</p>'
        f'<p class="meta">{_badge(result.get("licence"))}{source_html}</p>'
        '<form method="post" action="/creator/stock/import-form" '
        'enctype="application/x-www-form-urlencoded">'
        f'<input type="hidden" name="provider" value="{_esc(provider)}">'
        f'<input type="hidden" name="result" value="{_esc(payload)}">'
        f'<div class="field"><label for="{select_id}">Attach to</label>'
        f'<select id="{select_id}" name="attach_to">{options_html}</select></div>'
        '<button class="btn" type="submit">Import</button></form></article>'
    )


# --------------------------------------------------------------------------- #
# Sound lane helpers (Openverse clips + beat grid). Same rule as stock: the
# adapter decides (licence, host, filetype), this layer only renders what it
# returned — including its typed, already-scrubbed error text.

def _sound_problem(exc) -> str:
    """Safe banner text for a sound failure; the adapters never emit a credential."""
    text = str(exc).strip()
    return _clip(text, 200) if text else type(exc).__name__


def _int_param(raw, default: int, low: int, high: int) -> int:
    """A bounded integer query param; anything unparseable falls back to the default."""
    text = str(raw or "").strip()
    if not text.isdigit():
        return default
    return min(max(int(text), low), high)


def _sound_status_line(info) -> str:
    """One line from sfx.describe(): booleans, licence ids and host count only."""
    if not isinstance(info, dict):
        return ""
    auth = "client credentials" if info.get("auth") == "client_credentials" else "anonymous"
    parts = [f"Openverse: {auth}"]
    licences = info.get("licences")
    if isinstance(licences, dict) and licences:
        recorded = sorted({str(value) for value in licences.values() if value})
        if recorded:
            parts.append("records " + ", ".join(recorded))
    domains = info.get("download_domains")
    if isinstance(domains, list) and domains:
        parts.append(f"{len(domains)} allowed CDN host(s)")
    return " · ".join(parts)


def _sound_seconds(duration_ms) -> str:
    """``duration_ms`` -> ``m:ss`` / ``s`` text; empty when the API omitted it."""
    if isinstance(duration_ms, bool) or not isinstance(duration_ms, int):
        return ""
    if duration_ms <= 0:
        return ""
    total = round(duration_ms / 1000)
    if total < 60:
        return f"{total}s"
    return f"{total // 60}:{total % 60:02d}"


def _sound_search_form(query: str, per_page: int) -> str:
    return (
        '<form class="stocksearch" method="get" action="/creator/sound">'
        '<div class="formgrid">'
        '<div class="field"><label for="sfx-q">Search Openverse audio</label>'
        f'<input id="sfx-q" name="q" type="text" maxlength="200" value="{_esc(query)}" '
        'placeholder="rain on a window" required></div>'
        '<div class="field"><label for="sfx-per-page">Results</label>'
        '<input id="sfx-per-page" name="per_page" type="number" min="1" max="20" '
        f'value="{_esc(per_page)}"></div>'
        "</div>"
        '<div class="formactions"><button class="btn" type="submit">Search</button></div>'
        "</form>"
    )


def _sound_card(result, index: int, options_html: str) -> str:
    """One Openverse clip: preview player, licence, source, and an import form."""
    title = _esc(_clip(result.get("title") or "Untitled clip", 120))
    creator = _esc(_clip(result.get("creator") or "unknown creator", 80))
    provider = _esc(_clip(result.get("provider") or "openverse", 40))
    duration = _esc(_sound_seconds(result.get("duration_ms")))
    filetype = _esc(_clip(result.get("filetype") or "", 10))
    preview = _safe_http_url(result.get("preview_url")) or _safe_http_url(result.get("url"))
    audio_html = (
        f'<audio controls preload="none" src="{_esc(preview)}"></audio>'
        if preview else '<p class="empty">No preview URL.</p>'
    )
    source = _safe_http_url(result.get("source_page"))
    source_html = (
        f' · <a href="{_esc(source)}" rel="noreferrer noopener">source page</a>'
        if source else ""
    )
    facts = " · ".join(part for part in (duration, filetype, provider) if part)
    # Only the id travels: the import re-fetches licence/provider/URL from the API.
    payload = json.dumps({"id": result.get("id")}, ensure_ascii=False, sort_keys=True)
    select_id = f"attach-sfx-{index}"
    return (
        f'<article class="soundcard"><p class="title">{title}</p>'
        f'<p class="meta">{creator} · {facts}</p>'
        f'<p class="meta">{_badge(result.get("licence"))}{source_html}</p>'
        f"{audio_html}"
        '<form method="post" action="/creator/sfx/import-form" '
        'enctype="application/x-www-form-urlencoded">'
        f'<input type="hidden" name="result" value="{_esc(payload)}">'
        f'<div class="field"><label for="{select_id}">Attach to</label>'
        f'<select id="{select_id}" name="attach_to">{options_html}</select></div>'
        '<button class="btn" type="submit">Import</button></form></article>'
    )


def _audio_options(rows) -> str:
    """``<datalist>`` entries for the beat file picker (MEDIA name + readable label)."""
    if not rows:
        return ""
    options = []
    for row in rows:
        name = row.get("file")
        if not isinstance(name, str) or not name.strip():
            continue
        label = _clip(row.get("prompt") or "clip", 80)
        licence = row.get("licence") or ""
        suffix = f" ({licence})" if licence else ""
        options.append(f'<option value="{_esc(name)}">{_esc(label)}{_esc(suffix)}</option>')
    return "".join(options)


def _beat_form(file_value: str, bpm_value: str, seconds_value: str, files_html: str) -> str:
    return (
        '<form class="stocksearch" method="get" action="/creator/sound">'
        '<div class="formgrid">'
        '<div class="field"><label for="beat-file">Audio file under MEDIA</label>'
        f'<input id="beat-file" name="file" type="text" maxlength="200" '
        f'value="{_esc(file_value)}" list="beat-files" placeholder="music_ab12.flac">'
        f'<datalist id="beat-files">{files_html}</datalist></div>'
        '<div class="field"><label for="beat-bpm">…or a known tempo (BPM)</label>'
        f'<input id="beat-bpm" name="bpm" type="number" min="30" max="300" step="0.1" '
        f'value="{_esc(bpm_value)}"></div>'
        '<div class="field"><label for="beat-seconds">Span (seconds)</label>'
        f'<input id="beat-seconds" name="seconds" type="number" min="0" max="900" '
        f'step="0.1" value="{_esc(seconds_value)}"></div>'
        "</div>"
        '<div class="formactions"><button class="btn" type="submit">Read the grid</button></div>'
        "</form>"
    )


def _beat_metric(label: str, value) -> str:
    return f'<span>{_esc(label)}</span><strong>{_esc(value)}</strong>'


def _beat_result_html(result) -> str:
    """Render a ``beat.grid`` or ``beat.analyze`` result; never invent a missing value."""
    if not isinstance(result, dict):
        return ""
    metrics = [
        _beat_metric("bpm", result.get("bpm")),
        _beat_metric("beats", result.get("beat_count")),
    ]
    if result.get("interval") is not None:
        metrics.append(_beat_metric("interval (s)", result.get("interval")))
        metrics.append(_beat_metric("bars", result.get("bars")))
    if result.get("duration") is not None:
        metrics.append(_beat_metric("analysed (s)", result.get("duration")))
    if result.get("sample_rate") is not None:
        metrics.append(_beat_metric("sample rate", result.get("sample_rate")))
    if result.get("file"):
        metrics.append(_beat_metric("file", result.get("file")))
    marks = result.get("bar_starts")
    if not isinstance(marks, list) or not marks:
        beats = result.get("beats")
        marks = beats if isinstance(beats, list) else []
    shown = [value for value in marks if isinstance(value, (int, float)) and not isinstance(value, bool)]
    items = "".join(f"<li>{_esc(value)}</li>" for value in shown[:32])
    more = (
        f'<p class="note">Showing the first 32 of {len(shown):,}.</p>'
        if len(shown) > 32 else ""
    )
    truncated = (
        '<p class="note">The grid stopped at the 2048-beat cap.</p>'
        if result.get("truncated") else ""
    )
    return (
        '<div class="metricrow">' + "".join(metrics) + "</div>"
        + truncated
        + (f'<ol class="beatlist">{items}</ol>' if items else "")
        + more
    )


def _hashtag_text(value) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(str(tag).strip() for tag in value if str(tag).strip())
    return str(value or "").strip()


def _copy_block(meta) -> str:
    """meta.copy (caption/hashtags/alt_text) exactly as stored; nothing invented."""
    copy_meta = _meta_dict(meta.get("copy"))
    caption = _clip(copy_meta.get("caption") or "", 4000)
    hashtags = _clip(_hashtag_text(copy_meta.get("hashtags")), 1000)
    alt_text = _clip(copy_meta.get("alt_text") or "", 1000)
    if not (caption or hashtags or alt_text):
        return '<p class="empty">No generated copy yet.</p>'
    rows = (
        '<dt>Caption</dt><dd class="copytext">'
        + (_esc(caption) if caption else "—") + "</dd>"
        '<dt>Hashtags</dt><dd class="copytext">'
        + (_esc(hashtags) if hashtags else "—") + "</dd>"
        '<dt>Alt text</dt><dd>'
        + (_esc(alt_text) if alt_text else "—") + "</dd>"
    )
    return '<dl class="facts">' + rows + "</dl>"


def _music_meta_block(render_meta) -> str:
    """meta.render_meta.music, rendered generically (the shape lands with the render job)."""
    music_meta = render_meta.get("music")
    if not music_meta:
        return ""
    rows = []
    file_value = None
    if isinstance(music_meta, dict):
        for key in sorted(music_meta):
            value = music_meta[key]
            if key in ("file", "path", "url") and value and file_value is None:
                file_value = str(value)
            if isinstance(value, (dict, list)):
                text = _clip(json.dumps(value, ensure_ascii=False, sort_keys=True), 200)
            else:
                text = "" if value is None else str(value)
            rows.append(f"<dt>{_esc(key)}</dt><dd>{_esc(text)}</dd>")
    else:
        file_value = str(music_meta)
        rows.append(f"<dt>music</dt><dd>{_esc(_clip(music_meta, 300))}</dd>")
    audio_url = _media_file_url(file_value) or _safe_http_url(file_value)
    audio_html = (
        f'<audio controls preload="metadata" src="{_esc(audio_url)}"></audio>'
        if audio_url else ""
    )
    # Only a flat MEDIA file can be analysed by beat.py (it resolves names under MEDIA).
    beat_link = ""
    local_name = _media_file_url(file_value)
    if local_name:
        beat_link = (
            f'<p class="note"><a href="/creator/sound?file={quote(local_name[7:])}">'
            "Beat-check this bed →</a></p>"
        )
    return (
        '<div class="musicblock"><h3>Music</h3>'
        '<dl class="facts">' + "".join(rows) + "</dl>" + audio_html + beat_link + "</div>"
    )


def _item_actions(content_id: str) -> str:
    """The four item action forms; every POST target is owned by main.py, not this module."""
    cid = _esc(content_id)
    captions_note = "" if copy_module is not None else (
        '<p class="note">copy module not installed — caption generation unavailable.</p>'
    )
    music_note = ""
    if music is not None:
        try:
            state = music.describe()
        except Exception:
            state = {}
        if not isinstance(state, dict) or state.get("configured") is not True:
            music_note = (
                '<p class="note">Music backend is not configured — set MUSIC_URL or '
                "COMFY_URL before generating.</p>"
            )
    return f"""<div class="actiongrid">
<div class="actioncard"><h3>Generate music</h3>
<form method="post" action="/creator/music-form"
      enctype="application/x-www-form-urlencoded">
<input type="hidden" name="content_version_id" value="{cid}">
<div class="field"><label for="music-brief">Brief</label>
<input id="music-brief" name="brief" type="text" maxlength="2000" required></div>
<div class="field"><label for="music-seconds">Seconds</label>
<input id="music-seconds" name="seconds" type="number" min="1" max="300" step="1"
       value="30" required></div>
<button class="btn" type="submit">Generate music</button></form>{music_note}</div>
<div class="actioncard"><h3>Attach an asset</h3>
<form method="post" action="/creator/asset-attach"
      enctype="application/x-www-form-urlencoded">
<input type="hidden" name="content_version_id" value="{cid}">
<div class="field"><label for="attach-asset-id">Asset id</label>
<input id="attach-asset-id" name="asset_id" type="number" min="1" step="1" required></div>
<button class="btn" type="submit">Attach asset</button></form></div>
<div class="actioncard"><h3>Generate captions</h3>
<form method="post" action="/creator/caption-form"
      enctype="application/x-www-form-urlencoded">
<input type="hidden" name="content_version_id" value="{cid}">
<button class="btn" type="submit">Generate captions</button></form>{captions_note}</div>
<div class="actioncard"><h3>Render</h3>
<form method="post" action="/creator/render-form/{cid}"
      enctype="application/x-www-form-urlencoded">
<div class="field"><label for="render-music-id">Music asset id (optional)</label>
<input id="render-music-id" name="music_asset_id" type="number" min="1" step="1"></div>
<button class="btn" type="submit">Queue render</button></form>
<p class="note">Queues the TTS + ffmpeg render job. The render block above updates when it
lands.</p></div>
</div>"""


# --------------------------------------------------------------------------- #
# Routes.
# --------------------------------------------------------------------------- #


@router.get("/creator", response_class=HTMLResponse)
def command_center(request: Request):
    """Command Center: real KPI counts, a pipeline snapshot, and the grey block."""
    src = _Source()
    workspace = _workspace(src)
    rows = _pipeline_rows(src)
    body = (
        _heading(
            "Home",
            "What is in progress, what waits for you, and what has gone out. "
            "Numbers come from real records only.",
            '<a class="btn btn-outline" href="/app/">Try the new app</a>'
            '<a class="btn btn-default" href="#new-content">New content</a>',
        )
        + _banner(src)
        + _flash(request)
        + _kpis(src)
        + _autopilot_section(src)
        + _new_content_form()
        + '<section aria-labelledby="pipeline">'
          '<h2 id="pipeline">Pipeline snapshot</h2>'
        + _kanban(rows, limit=4)
        + '<p class="note"><a href="/creator/pipeline">Open the full pipeline →</a></p></section>'
        + _not_connected_section()
    )
    return HTMLResponse(_page("Home", "/creator", body, workspace))


@router.get("/creator/pipeline", response_class=HTMLResponse)
def pipeline_page(request: Request):
    """Full kanban by content_version.status, with latest approval/publication."""
    src = _Source()
    workspace = _workspace(src)
    rows = _pipeline_rows(src)
    if rows is None:
        note = ""
    elif len(rows) >= 300:
        note = "Showing the 300 most recent cards; older cards are not rendered."
    elif rows:
        note = f"{len(rows):,} card(s) across the four pipeline columns."
    else:
        note = "No content versions are in the pipeline yet."
    body = (
        _heading(
            "Pipeline",
            "Kanban by content_version.status. Review cards show the latest approval row and "
            "approve/reject actions; an approved card also gets a schedule form. Scheduled "
            "cards show the latest publication row.",
            '<a class="btn btn-default" href="/creator#new-content">New content</a>',
        )
        + _banner(src)
        + _flash(request)
        + '<section aria-labelledby="board"><h2 id="board">Content pipeline</h2>'
        + _kanban(rows, schedule_forms=True)
        + "</section>"
        + (f'<p class="note">{_esc(note)}</p>' if note else "")
        + '<p class="note">A schedule form appears only when the latest approval is still '
          "valid. Publish-at values are local time (Asia/Riyadh; SCHEDULE_TZ overrides).</p>"
        + '<p class="note">Approval actions post from the review cards; the dispatcher '
          "re-checks the approval hash before publishing.</p>"
    )
    return HTMLResponse(_page("Pipeline", "/creator/pipeline", body, workspace))


# --------------------------------------------------------------------------- #
# Approvals: history page + the two approval action routes.
# --------------------------------------------------------------------------- #


def _approval_row(row) -> str:
    title = _esc(_clip(row.get("content_title") or "", 100)) or "—"
    cv_id = "" if row.get("content_version_id") is None else str(row.get("content_version_id"))
    if cv_id:
        title = f'<a href="/creator/item/{_esc(cv_id)}">{title}</a>'
    note = _esc(_clip(row.get("note") or "", 120)) or "—"
    return (
        "<tr>"
        + _td_html(
            f'<div>{title}</div>'
            f'<div class="mono dim">{_short_id(row.get("content_version_id"))}</div>'
        )
        + _td_html(_badge(row.get("status")))
        + _td_html(_short_hash(row.get("snapshot_sha256"), 12))
        + _td_html(_dt(row.get("expires_at")))
        + _td_html(_dt(row.get("approved_at")))
        + _td_html(note)
        + "</tr>"
    )


@router.get("/creator/approvals", response_class=HTMLResponse)
def approvals_page(request: Request):
    """Approval history: status, snapshot prefix, expiry, decision and note."""
    src = _Source()
    workspace = _workspace(src)
    rows = src.rows(_APPROVALS_SQL, (WS,), table="approval")
    if rows is None:
        panel = _not_connected("The approvals page reads the approval table.")
        showing = ""
    else:
        table_rows = "".join(_approval_row(row) for row in rows)
        columns = (
            ("Content", ""), ("Status", ""), ("Snapshot", ""),
            ("Expires", ""), ("Decided", ""), ("Note", ""),
        )
        panel = _table(
            f"Approvals (latest {len(rows):,})",
            columns,
            table_rows,
            "No approval requests yet.",
            note="Snapshot = first 12 chars of approval.snapshot_sha256; "
                 "Decided = approval.approved_at.",
        )
        showing = "Newest 100 approval rows."
    module_note = "" if approval is not None else (
        '<p class="note">approval module not installed — approval actions are disabled.</p>'
    )
    body = (
        _heading(
            "Approvals",
            "Approve or reject from the review cards on the Command Center or Pipeline. "
            "This page is the history: every decision stays bound to a snapshot hash.",
        )
        + _banner(src)
        + _flash(request)
        + '<section aria-labelledby="approvals"><h2 id="approvals">Approval history</h2>'
        + panel
        + "</section>"
        + (f'<p class="note">{_esc(showing)}</p>' if showing else "")
        + module_note
        + '<p class="note">Expired approvals cannot be decided: the action reports the refusal '
          "instead of acting on stale content.</p>"
    )
    return HTMLResponse(_page("Approvals", "/creator/approvals", body, workspace))


def _redirect_creator(msg: str, detail: str = "") -> RedirectResponse:
    """303 back to the Command Center with a whitelisted flash message."""
    params = {"msg": msg}
    if detail:
        params["detail"] = _clip(detail, 200)
    return RedirectResponse("/creator?" + urlencode(params), status_code=303)


def _approval_valid(approval_id) -> bool:
    """approval.is_valid must never break the action route."""
    checker = getattr(approval, "is_valid", None)
    if checker is None:
        return False
    try:
        return bool(checker(str(approval_id)))
    except Exception:
        return False


def _approval_id_for(content_version_id: str, approved: bool) -> str:
    """Pick the approval row to decide; request a new one only when required.

    Returns "" when the version is already approved and that approval is still
    valid (approve is idempotent), otherwise the approval id to decide.
    """
    rows = query(WS, _CONTENT_STATUS_SQL, (WS, content_version_id))
    if not rows:
        raise ValueError("unknown content version")
    status = str(rows[0].get("status") or "")
    if status != "review":
        raise ValueError(f"content version is {status or 'unstatused'}, not in review")

    latest_rows = query(WS, _LATEST_APPROVAL_SQL, (WS, content_version_id))
    if latest_rows:
        latest = latest_rows[0]
        latest_status = str(latest.get("status") or "")
        latest_id = latest.get("id")
        if latest_status == "pending":
            if latest_id is None:
                raise ValueError("approval row has no id")
            return str(latest_id)
        if latest_status == "approved" and _approval_valid(latest_id):
            if approved:
                return ""  # already approved and still valid: no second decision
            raise ValueError("content version is already approved")

    created = approval.request_approval(content_version_id)
    approval_id = str((created or {}).get("approval_id") or "")
    if not approval_id:
        raise ValueError("approval module returned no approval id")
    return approval_id


def _wants_json(request: Request) -> bool:
    """The new web app asks for JSON; a browser form post keeps the 303 + flash."""
    try:
        return "application/json" in str(request.headers.get("accept") or "")
    except Exception:
        return False


async def _decide_route(content_version_id: str, approved: bool, request: Request):
    """Shared body of the approve/reject routes: never 500, always a flash (or JSON)."""
    as_json = _wants_json(request)

    def fail(detail: str, code: int = 422):
        if as_json:
            return JSONResponse({"detail": _clip(detail, 200)}, status_code=code)
        return _redirect_creator("error", detail)

    if approval is None:
        return fail("approval module not installed", 503)
    try:
        UUID(content_version_id)
    except (ValueError, AttributeError):
        return fail("invalid content version id", 400)
    note = ""
    try:
        form = await request.form()
        note = _clip(form.get("note") or "", 500)
    except Exception:  # a malformed body must not fail the action
        note = ""
    try:
        approval_id = _approval_id_for(content_version_id, approved)
        if approval_id:
            approval.decide(approval_id, approved, note=note)
    except ValueError as exc:  # e.g. expired approval: surface it in the banner
        return fail(str(exc) or "invalid approval state")
    except psycopg.Error as exc:
        return fail(_failure(exc), 503)
    except Exception as exc:  # never 500 an action route
        return fail(type(exc).__name__, 503)
    if as_json:
        return JSONResponse({"content_version_id": content_version_id,
                             "status": "approved" if approved else "rejected"})
    return _redirect_creator("approved" if approved else "rejected")


@router.post("/creator/approve/{content_version_id}")
async def approve_content(content_version_id: str, request: Request):
    """Record an approval; creates a pending request first when none is usable."""
    return await _decide_route(content_version_id, True, request)


@router.post("/creator/reject/{content_version_id}")
async def reject_content(content_version_id: str, request: Request):
    """Record a rejection; creates a pending request first when none is usable."""
    return await _decide_route(content_version_id, False, request)


@router.get("/creator/report", response_class=HTMLResponse)
def report_page(request: Request):
    """Weekly report from report.summary(); the window is 7 or 30 days only."""
    raw_days = str(request.query_params.get("days") or "")
    window = 30 if raw_days == "30" else 7
    src = _Source()
    workspace = _workspace(src)
    data = None
    problem = ""
    if report is None:
        problem = "report module not installed"
    else:
        try:
            data = report.summary(days=window)
        except psycopg.Error as exc:
            problem = _failure(exc)
        except Exception as exc:
            problem = type(exc).__name__
        if problem == "" and not isinstance(data, dict):
            data, problem = None, "report.summary() returned no report object"
    if problem:
        content_html = (
            _banner(src)
            + _flash(request)
            + '<div class="alert alert-destructive" role="status"><strong>Report unavailable.</strong> '
            + _esc(problem) + " — no values are estimated.</div>"
            + _not_connected(
                "The report is built from content_version, approval, publication, "
                "usage_entry, learning_note and asset."
            )
        )
    else:
        window_value = _summary_int(data, "window_days")
        shown_window = window_value if window_value in (7, 30) else window
        awaiting = _summary_int(data, "awaiting_approval")
        scheduled = _summary_int(data, "scheduled")
        confirmed = _summary_int(data, "confirmed")
        failed = _summary_int(data, "failed_or_unknown")
        gaps = _summary_int(data, "provenance_gaps")
        expiring = _summary_int(data, "approvals_expiring_24h")
        cards = "".join((
            _kpi("Awaiting approval", _num(awaiting), "pending, unexpired", awaiting is None),
            _kpi("Scheduled", _num(scheduled), "publication: scheduled", scheduled is None),
            _kpi("Confirmed", _num(confirmed), "publication: confirmed", confirmed is None),
            _kpi("Failed / unknown", _num(failed), "publication: failed or unknown",
                 failed is None),
            _kpi("Provenance gaps", _num(gaps), "assets without licence/model", gaps is None),
            _kpi("Approvals expiring 24h", _num(expiring), "pending or approved, lapsing today",
                 expiring is None),
        ))
        content_html = (
            _banner(src)
            + _flash(request)
            + f'<dl class="kpis">{cards}</dl>'
            + '<section aria-labelledby="report-pipeline"><h2 id="report-pipeline">Pipeline</h2>'
            + _pipeline_counts_table(data.get("pipeline")) + "</section>"
            + '<section aria-labelledby="report-spend"><h2 id="report-spend">Spend</h2>'
            + _spend_table(data.get("spend_minor_by_currency")) + "</section>"
            + '<section aria-labelledby="report-learnings"><h2 id="report-learnings">'
              "Top learnings</h2>"
            + _learnings_list(data.get("top_learnings")) + "</section>"
            + f'<p class="note">Window: last {_esc(shown_window)} days. The window applies to '
              "settled spend; pipeline, publication and approval counts are current rows.</p>"
        )
    active_seven = ' aria-current="page"' if window == 7 else ""
    active_thirty = ' aria-current="page"' if window == 30 else ""
    toggle = (
        '<div class="segmented" role="group" aria-label="Report window">'
        f'<a href="/creator/report?days=7"{active_seven}>7 days</a>'
        f'<a href="/creator/report?days=30"{active_thirty}>30 days</a>'
        "</div>"
    )
    body = (
        _heading(
            "Report",
            "Real rows only: pipelines, approvals, publications, settled spend and learnings. "
            "Nothing is estimated.",
        )
        + toggle
        + content_html
    )
    return HTMLResponse(_page("Report", "/creator/report", body, workspace))


@router.get("/creator/provider-status", response_class=HTMLResponse)
def provider_status_page(request: Request):
    """Provider registry grouped by job: configured state, licence, env names only.

    HTML lives at /creator/provider-status because GET /creator/providers is the
    JSON API route owned by main.py; shadowing it would break the live endpoint.
    """
    src = _Source()
    workspace = _workspace(src)
    entries = None
    problem = ""
    if providers is None:
        problem = "providers module not installed"
    else:
        try:
            entries = providers.describe()
        except Exception as exc:
            problem = type(exc).__name__
        if entries is not None and not isinstance(entries, list):
            entries, problem = None, "providers.describe() returned no provider list"
    if problem:
        content_html = (
            _banner(src)
            + _flash(request)
            + '<div class="alert alert-destructive" role="status"><strong>Providers unavailable.</strong> '
            + _esc(problem) + " — no provider state is invented.</div>"
            + _not_connected("The provider registry is read from providers.describe().")
        )
    else:
        entries = [entry for entry in entries if isinstance(entry, dict)]
        configured = sum(1 for entry in entries if entry.get("configured") is True)
        summary = (
            f'<p class="note"><strong>{configured} of {len(entries)} configured.</strong> '
            "Environment variable names only; values never leave the process.</p>"
        )
        content_html = (
            _banner(src) + _flash(request) + summary
            + (
                _provider_sections(entries)
                if entries
                else '<p class="empty">No providers registered.</p>'
            )
            + '<p class="note">A provider that is not configured fails closed: nothing here '
              "pretends a service is available.</p>"
        )
    body = (
        _heading(
            "Providers",
            "Which free/OSS service can do each job right now, grouped by job. Configured means "
            "every required variable is set.",
        )
        + content_html
    )
    return HTMLResponse(_page("Providers", "/creator/provider-status", body, workspace))


@router.get("/creator/stock", response_class=HTMLResponse)
def stock_page(request: Request):
    """Stock search (Pexels/Pixabay) with one import form per result."""
    src = _Source()
    workspace = _workspace(src)
    raw_provider = str(request.query_params.get("provider") or "").strip().lower()
    provider = raw_provider if raw_provider in ("pexels", "pixabay") else "pexels"
    query = _clip(request.query_params.get("q") or "", 200)
    content_rows = src.rows(_STOCK_CONTENT_SQL, (WS,), table="content_version")
    options_html = _content_options(content_rows)

    status_table = None
    problem = ""
    config_problem = False
    if stock is None:
        problem = "stock module not installed — search and import are unavailable"
    else:
        try:
            status_table = stock.describe()
        except Exception as exc:
            problem = type(exc).__name__
        if status_table is not None and not isinstance(status_table, dict):
            status_table, problem = None, "stock.describe() returned no provider table"

    info = status_table.get(provider) if isinstance(status_table, dict) else None
    info = info if isinstance(info, dict) else {}
    configured = info.get("configured") is True
    results = None
    if problem == "":
        if not configured:
            config_problem = True
            env_names = [str(name) for name in (info.get("env_required") or [])]
            problem = "not configured — set " + (
                "/".join(env_names) if env_names else "PEXELS_API_KEY/PIXABAY_API_KEY"
            )
        elif query:
            try:
                results = stock.search(provider, query)
            except Exception as exc:  # stock.py messages are typed and scrubbed
                problem = _stock_problem(exc)
            if results is not None and not isinstance(results, list):
                problem, results = "stock.search() returned no result list", None

    banner_html = ""
    if problem:
        css = "banner" if config_problem else "banner err"
        banner_html = (
            f'<div class="{css}" role="status"><strong>Stock search</strong> — '
            + _esc(problem) + "</div>"
        )

    if results is not None:
        items = [item for item in results if isinstance(item, dict)]
        if items:
            cards = "".join(
                _stock_card(item, index, options_html, provider)
                for index, item in enumerate(items)
            )
            results_html = (
                '<section aria-labelledby="stock-results">'
                f'<h2 id="stock-results">Results ({len(items):,})</h2>'
                f'<div class="stockgrid">{cards}</div>'
                '<p class="note">Import downloads the chosen image into MEDIA and records its '
                "provider, licence and source page.</p></section>"
            )
        else:
            results_html = '<p class="empty">No results. Try another query.</p>'
    elif problem == "" and not query:
        results_html = (
            '<p class="note">Enter a query and search — results are fetched live, never cached.'
            "</p>"
        )
    else:
        results_html = ""

    status_line = _stock_status_line(status_table)
    body = (
        _heading(
            "Stock",
            "Search Pexels or Pixabay, then import a result with its licence and source page "
            "attached. Imports write an asset row with provenance.",
        )
        + _banner(src)
        + _flash(request)
        + _stock_search_form(provider, query)
        + (f'<p class="note">{_esc(status_line)}</p>' if status_line else "")
        + banner_html
        + results_html
    )
    return HTMLResponse(_page("Stock", "/creator/stock", body, workspace))


@router.get("/creator/sound", response_class=HTMLResponse)
def sound_page(request: Request):
    """Openverse clips (search + import) and the beat grid, in one lane page.

    Read-only like every other GET here: the only write is the import POST, which main.py owns.
    Both halves compute only when their own query params are present, so a cold page does no
    network I/O and no decode.
    """
    src = _Source()
    workspace = _workspace(src)

    query = _clip(request.query_params.get("q") or "", 200)
    per_page = _int_param(request.query_params.get("per_page"), 10, 1, 20)
    file_value = _clip(request.query_params.get("file") or "", 200)
    bpm_value = _clip(request.query_params.get("bpm") or "", 20)
    seconds_value = _clip(request.query_params.get("seconds") or "", 20)
    offset_value = _clip(request.query_params.get("offset") or "", 20)

    content_rows = src.rows(_STOCK_CONTENT_SQL, (WS,), table="content_version")
    options_html = _content_options(content_rows)
    audio_rows = src.rows(_AUDIO_ASSET_SQL, (), table="asset")

    # -- Openverse clips ---------------------------------------------------
    sfx_problem = ""
    sfx_results = None
    status_line = ""
    if sfx is None:
        sfx_problem = "sfx module not installed — search and import are unavailable"
    else:
        try:
            status_line = _sound_status_line(sfx.describe())
        except Exception as exc:  # defensive: a broken status table must not 500 the page
            sfx_problem = type(exc).__name__
        if not sfx_problem and query:
            try:
                sfx_results = sfx.search(query, per_page=per_page)
            except Exception as exc:  # sfx.py messages are typed and already scrubbed
                sfx_problem = _sound_problem(exc)
            if sfx_results is not None and not isinstance(sfx_results, list):
                sfx_problem, sfx_results = "sfx.search() returned no result list", None

    if sfx_results is not None:
        items = [item for item in sfx_results if isinstance(item, dict)]
        if items:
            cards = "".join(
                _sound_card(item, index, options_html) for index, item in enumerate(items)
            )
            sfx_results_html = (
                '<section aria-labelledby="sfx-results">'
                f'<h3 id="sfx-results">Results ({len(items):,})</h3>'
                f'<div class="stockgrid">{cards}</div>'
                '<p class="note">Import downloads the chosen clip into MEDIA and records its '
                "provider, licence and source page.</p></section>"
            )
        else:
            sfx_results_html = '<p class="empty">No results. Try another query.</p>'
    elif not sfx_problem and not query:
        sfx_results_html = (
            '<p class="note">Enter a query — results are fetched live, never cached. Only CC0, '
            "PDM and BY clips are offered: anything the licence ledger cannot record is dropped "
            "before it reaches this page.</p>"
        )
    else:
        sfx_results_html = ""

    # -- Beat grid ---------------------------------------------------------
    beat_problem = ""
    beat_result = None
    if beat is None:
        beat_problem = "beat module not installed — the grid is unavailable"
    else:
        try:
            if file_value:
                beat_result = beat.analyze(file_value)
            elif bpm_value or seconds_value:
                # beat validates the numbers and raises typed errors we render verbatim.
                beat_result = beat.grid(
                    bpm_value or 120, seconds_value or 30, offset_value or 0.0
                )
        except Exception as exc:  # typed, single-line, no secret
            beat_problem = _sound_problem(exc)

    if beat_result is not None:
        beat_help = ""
    elif beat_problem:
        beat_help = ""
    else:
        beat_help = (
            '<p class="note">Name a file under MEDIA to detect its tempo (librosa decodes one '
            "file at a time), or type a tempo you already know for an exact grid. If both are "
            "filled, the file wins. Nothing is stored.</p>"
        )

    def problem_banner(text: str) -> str:
        return (
            f'<div class="alert alert-destructive" role="status">{_esc(text)}</div>' if text else ""
        )

    body = (
        _heading(
            "Sound",
            "Search free Openverse clips (CC0/PDM/BY), import one with its licence and source "
            "page, and read the beat grid of any audio file under MEDIA. Imports write an asset "
            "row with provenance; nothing is downloaded until you press Import.",
        )
        + _banner(src)
        + _flash(request)
        + '<section aria-labelledby="sfx"><h2 id="sfx">Sound effects &amp; music beds</h2>'
        + _sound_search_form(query, per_page)
        + (f'<p class="note">{_esc(status_line)}</p>' if status_line else "")
        + problem_banner(sfx_problem)
        + sfx_results_html
        + "</section>"
        + '<section aria-labelledby="beat"><h2 id="beat">Beat grid</h2>'
        + _beat_form(file_value, bpm_value, seconds_value, _audio_options(audio_rows))
        + problem_banner(beat_problem)
        + beat_help
        + (_beat_result_html(beat_result) if beat_result is not None else "")
        + "</section>"
    )
    return HTMLResponse(_page("Sound", "/creator/sound", body, workspace))


@router.get("/creator/item/{content_version_id}", response_class=HTMLResponse)
def content_item_page(content_version_id: str, request: Request):
    """HTML content detail: script, approval, publications, render and learning form."""
    try:
        content_id = str(UUID(content_version_id))
    except (ValueError, AttributeError):
        return _error_page("Content not found", "The content id is not a valid UUID.", 404)
    src = _Source()
    workspace = _workspace(src)
    content_rows = src.rows(_ITEM_CONTENT_SQL, (WS, content_id), table="content_version")
    approval_rows = src.rows(_ITEM_APPROVAL_SQL, (WS, content_id), table="approval")
    publication_rows = src.rows(_ITEM_PUBLICATIONS_SQL, (WS, content_id), table="publication")
    if content_rows is None:
        body = (
            _heading(
                "Content detail",
                "This page reads content_version, approval and publication.",
            )
            + _banner(src)
            + _flash(request)
            + _not_connected("The content row could not be read.")
            + '<p class="note"><a href="/creator/pipeline">Back to the pipeline →</a></p>'
        )
        return HTMLResponse(_page("Content detail", "/creator/pipeline", body, workspace))
    if not content_rows:
        return _error_page(
            "Content not found",
            "No content version with that id exists in this workspace.",
            404,
        )
    content = content_rows[0]
    title = _esc(content.get("title") or "Untitled")
    bits = [_badge(content.get("status"))]
    channel = str(content.get("channel") or "").strip()
    if channel:
        bits.append(f'<span class="badge">{_esc(channel)}</span>')
    version = content.get("version")
    if version is not None and str(version).strip():
        bits.append(f"<span>v{_esc(version)}</span>")
    script = str(content.get("script") or "")
    meta = _meta_dict(content.get("meta"))
    body = (
        f'<div class="itemhead"><h1>{title}</h1>{"".join(bits)}</div>'
        f'<p class="itemmeta">content version <span class="mono">{_esc(content_id)}</span>'
        f' · created {_dt(content.get("created_at"))}'
        f' · updated {_dt(content.get("updated_at"))}</p>'
        + _banner(src)
        + _flash(request)
        + '<section aria-labelledby="script"><h2 id="script">Script</h2>'
        + (
            f'<pre class="script">{_esc(script)}</pre>'
            if script.strip()
            else '<p class="empty">No script stored.</p>'
        )
        + "</section>"
        + '<section aria-labelledby="approval"><h2 id="approval">Approval</h2>'
        + _item_approval_table(
            approval_rows[0] if approval_rows else None,
            connected=approval_rows is not None,
        )
        + "</section>"
        + '<section aria-labelledby="publications"><h2 id="publications">Publications</h2>'
        + _item_publications_table(publication_rows, connected=publication_rows is not None)
        + "</section>"
        + '<section aria-labelledby="item-render"><h2 id="item-render">Render</h2>'
        + _render_block(content)
        + "</section>"
        + '<section aria-labelledby="item-copy"><h2 id="item-copy">Copy</h2>'
        + _copy_block(meta)
        + "</section>"
        + '<section aria-labelledby="item-actions"><h2 id="item-actions">Actions</h2>'
        + _item_actions(content_id)
        + "</section>"
        + _learning_form(content_id)
        + '<p class="note"><a href="/creator/pipeline">Back to the pipeline →</a></p>'
    )
    return HTMLResponse(_page("Content detail", "/creator/pipeline", body, workspace))


@router.get("/creator/assets", response_class=HTMLResponse)
def assets_page():
    """Assets + rights: the legacy asset table with licence/provenance columns."""
    src = _Source()
    workspace = _workspace(src)
    rows = src.rows(_ASSET_SQL, (), table="asset")
    provenance = rows is not None
    if rows is None:
        # Pre-migration fallback: the table exists but the provenance columns do not.
        rows = src.rows(_ASSET_BASE_SQL, (), table="asset")
    total = _scalar(src, _ASSET_COUNT_SQL, "asset", params=())
    if rows is None:
        panel = _not_connected("The assets panel reads the legacy asset table.")
        showing = ""
    else:
        table_rows = "".join(_asset_row(row, provenance) for row in rows)
        columns = (
            ("ID", "num"), ("File", ""), ("Prompt", ""), ("Model", ""),
            ("Licence", ""), ("Source", ""), ("Created", ""),
        )
        panel = _table(
            f"Assets and rights (latest {len(rows):,} of {total:,})"
            if total is not None
            else f"Assets and rights (latest {len(rows):,})",
            columns,
            table_rows,
            "No assets recorded yet.",
            note=None if provenance else (
                "licence/source_url/model columns are missing — apply creator_schema."
            ),
        )
        if total is None:
            showing = f"Showing the latest {len(rows):,} rows; total count unavailable."
        else:
            showing = f"Showing {len(rows):,} of {total:,} rows (latest 100)."
        if not rows:
            showing = "No rows."
    body = (
        _heading(
            "Assets & rights",
            "Provenance first: model, licence and source URL are shown exactly as recorded, "
            "and a missing licence is labelled not recorded.",
        )
        + _banner(src)
        + '<section aria-labelledby="assets"><h2 id="assets">Assets</h2>'
        + panel
        + "</section>"
        + (f'<p class="note">{_esc(showing)}</p>' if showing else "")
        + '<p class="note">The asset table is legacy (serial id, no workspace_id); '
          "creator_schema adds the provenance columns by migration.</p>"
    )
    return HTMLResponse(_page("Assets", "/creator/assets", body, workspace))


@router.get("/creator/cost", response_class=HTMLResponse)
def cost_page():
    """Cost ledger: this month by kind/unit/currency plus the latest entries."""
    src = _Source()
    workspace = _workspace(src)
    month_rows = src.rows(_USAGE_MONTH_SQL, (WS,), table="usage_entry")
    recent_rows = src.rows(_USAGE_RECENT_SQL, (WS,), table="usage_entry")
    body = (
        _heading(
            "Cost ledger",
            "Amounts are the integer minor units stored in usage_entry, grouped by currency. "
            "This is our own ledger: provider invoices and revenue are not connected.",
        )
        + _banner(src)
        + '<section aria-labelledby="month">'
          f'<h2 id="month">This month — {_esc(_month_label())}</h2>'
        + _usage_month_table(month_rows)
        + "</section>"
        + '<section aria-labelledby="recent"><h2 id="recent">Recent entries</h2>'
        + _usage_recent_table(recent_rows)
        + "</section>"
        + '<p class="note">No estimates: a kind/unit with no rows is absent, not zero-filled '
          "across providers.</p>"
    )
    return HTMLResponse(_page("Cost", "/creator/cost", body, workspace))


@router.get("/creator/health")
def creator_health():
    """JSON health: database reachability, schema state and real row counts."""
    try:
        query(WS, "select 1 as ok")
    except Exception as exc:  # config or connection failure: report, never raise
        return JSONResponse(
            {
                "ok": False,
                "db": "unavailable",
                "db_ok": False,
                "workspace_id": str(WS),
                "schema": "unknown",
                "counts": {name: None for name, _sql, _params in _HEALTH_TABLES},
                "missing": [],
                "errors": [type(exc).__name__],
            },
            status_code=503,
        )

    counts: dict[str, int | None] = {}
    missing: list[str] = []
    errors: list[str] = []
    fatal = False
    for table, sql, params in _HEALTH_TABLES:
        if fatal:
            counts[table] = None
            continue
        rows, label, fatal = _read(sql, params)
        if rows is None:
            counts[table] = None
            errors.append(label)
            if label == _AWAITING:
                missing.append(table)
            continue
        value = rows[0].get("n") if rows else 0
        try:
            counts[table] = int(value) if value is not None else None
        except (TypeError, ValueError):
            counts[table] = None

    if not errors:
        schema = "ready"
    elif missing:
        schema = _AWAITING
    else:
        schema = "partial"
    return JSONResponse(
        {
            "ok": schema == "ready",
            "db": "ok",
            "db_ok": True,
            "workspace_id": str(WS),
            "schema": schema,
            "counts": counts,
            "missing": missing,
            "errors": sorted(set(errors)),
        }
    )

