"""CreatorOS Lite dashboard — read-only, server-rendered.

Mounted by ``main.py`` with ``app.include_router(router)``. Read paths issue
SELECT queries only; the only writes are the two POST approval routes, which
delegate to the ``approval`` module (no raw SQL writes here). No DDL, no
background work, no external assets (no CDN, no JS framework, no build step).
``creator_schema`` is deliberately NOT imported here — applying the migration is
startup work for the integrator, as is the ``approval`` module (its import is
tolerated if absent so the dashboard still renders).

Honesty rules enforced by construction:
* a failed read is ``None`` (rendered as ``not connected``), an empty read is
  ``[]`` (rendered as a real 0 / empty state) — a missing source is never
  replaced by a number or an estimate;
* reach, revenue, inbox and autopilot have no source in this build and are
  rendered in an explicitly greyed "not connected" block;
* every dynamic value is escaped with :func:`html.escape` before it reaches the
  HTML.

Column assumptions live in ``docs/CONTENT-PLAN.md`` + ``creator_schema.py``; see
the SQL constants below, they are the single place the schema touches this file.
"""

import html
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

try:  # Week 2 module: tolerate its absence so the dashboard still renders.
    import approval
except ImportError:  # pragma: no cover - exercised only before approval.py lands
    approval = None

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
    "select count(*)::int as n from publication "
    "where workspace_id = %s::uuid and state = 'confirmed'"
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
# Styling — inline, no external asset, dark shell for /creator only.
# --------------------------------------------------------------------------- #

_CSS = """
:root{color-scheme:dark;--bg:#0c120e;--panel:#131c16;--panel-2:#18231b;--line:#26362b;
--ink:#f1ead9;--muted:#9aa89e;--dim:#77857b;--accent:#8cc9a3;--warn:#e3b15f;
--danger:#e07a72;--off:#8a958d}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,-apple-system,
"Segoe UI",Roboto,Ubuntu,Cantarell,"Helvetica Neue",Arial,sans-serif;padding:20px 16px 64px}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline;text-underline-offset:3px}
a:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:4px}
.skip{position:absolute;left:-9999px;top:0;background:var(--ink);color:#0c120e;
padding:8px 14px;border-radius:0 0 8px 0;z-index:10;font-size:13px}
.skip:focus{left:0}
.wrap{max-width:1120px;margin:0 auto}
header.site{display:flex;flex-wrap:wrap;gap:12px 20px;align-items:baseline;
justify-content:space-between;border-bottom:1px solid var(--line);padding-bottom:14px;
margin-bottom:20px}
.brand{font-size:18px;font-weight:700;letter-spacing:.01em}
.brand span{color:var(--accent);font-weight:500}
.sub{color:var(--muted);font-size:12.5px;margin:3px 0 0}
nav{display:flex;flex-wrap:wrap;gap:4px}
nav a{padding:6px 10px;border-radius:8px;color:var(--muted);font-size:13px;
border:1px solid transparent}
nav a:hover{color:var(--ink);background:var(--panel);text-decoration:none}
nav a[aria-current="page"]{color:var(--ink);background:var(--panel-2);border-color:var(--line)}
h1{font-size:22px;line-height:1.25;margin:0 0 5px;font-weight:650;letter-spacing:-.01em}
h2{font-size:15px;margin:0 0 10px;font-weight:650}
h3{font-size:13.5px;margin:0 0 4px;font-weight:600}
.lede{color:var(--muted);font-size:13px;margin:0 0 22px;max-width:72ch}
section{margin:0 0 26px}
.kpis{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:0 0 26px;padding:0}
@media(min-width:640px){.kpis{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(min-width:1000px){.kpis{grid-template-columns:repeat(5,minmax(0,1fr))}}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 14px;
margin:0;min-width:0}
.kpi dt{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.07em;
margin:0 0 6px}
.kpi dd{margin:0}
.kpi-num{display:block;font-size:25px;font-weight:650;line-height:1.15;
font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.kpi-note{display:block;color:var(--dim);font-size:11.5px;margin-top:5px}
.kpi.is-off .kpi-num{color:var(--off)}
.kanban{display:grid;grid-template-columns:1fr;gap:12px}
@media(min-width:720px){.kanban{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(min-width:1080px){.kanban{grid-template-columns:repeat(4,minmax(0,1fr))}}
.col{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px;
min-width:0}
.col h2{display:flex;justify-content:space-between;align-items:center;gap:8px;margin:0 0 10px}
.count{color:var(--muted);font-weight:500;font-size:12px;font-variant-numeric:tabular-nums}
.card{background:var(--panel-2);border:1px solid var(--line);border-radius:10px;
padding:10px 11px;margin:0 0 8px}
.card:last-child{margin-bottom:0}
.card .t{font-size:13.5px;font-weight:600;margin:0 0 5px;overflow-wrap:anywhere}
.meta{color:var(--dim);font-size:11.5px;display:flex;flex-wrap:wrap;gap:4px 8px;
align-items:center;margin:0}
.excerpt{color:var(--muted);font-size:12px;margin:7px 0 0;overflow-wrap:anywhere}
.dim{color:var(--dim)}
.badge{display:inline-block;font-size:10.5px;text-transform:uppercase;letter-spacing:.05em;
padding:2px 7px;border-radius:999px;border:1px solid var(--line);color:var(--muted);
background:#0f1712;white-space:nowrap}
.badge.ideation{color:#a9c3b2;border-color:#2f4a3a}
.badge.producing{color:#9cc5e8;border-color:#2f4a5e}
.badge.review,.badge.pending{color:var(--warn);border-color:#5a4a26}
.badge.approved,.badge.scheduled,.badge.dispatching,.badge.processing{color:var(--accent);
border-color:#31543f}
.badge.published,.badge.confirmed,.badge.done{color:#8fd0a0;border-color:#2d5c3c}
.badge.failed,.badge.rejected,.badge.expired,.badge.revoked{color:var(--danger);
border-color:#5e302d}
.badge.unknown,.badge.archived,.badge.queued,.badge.running{color:var(--dim);
border-color:#33413a}
.tablewrap{overflow-x:auto;border:1px solid var(--line);border-radius:12px;
background:var(--panel)}
table{border-collapse:collapse;width:100%;min-width:640px;font-size:13px}
caption{text-align:left;color:var(--muted);font-size:12px;padding:10px 12px 0}
th,td{padding:9px 12px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top}
thead th{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.05em;
font-weight:600;background:#101812}
tbody tr:last-child td{border-bottom:0}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;
font-size:11.5px}
.total td{font-weight:600;border-top:1px solid var(--line);background:#0f1712}
.empty{color:var(--dim);font-size:12.5px;margin:0;padding:6px 2px}
.note{color:var(--dim);font-size:12px;margin:10px 0 0;max-width:78ch}
.notconn{color:#9aa89e;font-size:12.5px;margin:0;padding:12px;border:1px dashed #3a4a40;
border-radius:8px;background:#0f1712;text-align:center}
.off{background:#101812;border:1px dashed #3a4a40;border-radius:12px;padding:16px;
color:var(--off)}
.off h2{color:#c3cec6}
.off p{max-width:80ch}
.off-grid{display:grid;grid-template-columns:1fr;gap:10px;margin-top:12px}
@media(min-width:640px){.off-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(min-width:1000px){.off-grid{grid-template-columns:repeat(4,minmax(0,1fr))}}
.off-tile{border:1px dashed #3a4a40;border-radius:10px;padding:10px 12px;background:#121b15}
.off-state{font-size:10.5px;letter-spacing:.08em;text-transform:uppercase;color:#9aa89e;
margin:0 0 4px;font-weight:700}
.off-why{font-size:12px;margin:0;color:#8b978f}
.banner{border:1px solid #5a4a26;background:#1a1710;color:#e7cd98;border-radius:10px;
padding:10px 14px;margin:0 0 18px;font-size:13px;max-width:90ch}
.banner strong{color:#f0dcae}
.banner.err{border-color:#5e302d;background:#1b1211;color:#e9b3ad}
.banner.err strong{color:#f3c4bf}
.banner.ok{border-color:#31543f;background:#101c14;color:#bfe3ca}
.banner.ok strong{color:#d9f3e2}
.card form{display:inline;margin:0}
.actions{display:flex;flex-wrap:wrap;gap:8px;margin:8px 0 0}
.btn{font:12.5px/1.2 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;padding:6px 12px;
border-radius:8px;border:1px solid var(--line);background:#1d2a21;color:var(--ink);
cursor:pointer}
.btn:hover{border-color:#3f7457;background:#22332a}
.btn:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.btn.ok{background:#2e5b41;border-color:#3f7457;color:#eafff1}
.btn.ok:hover{background:#356a4b}
.btn.no{background:#3a2321;border-color:#5e302d;color:#f4d6d2}
.btn.no:hover{background:#452a27}
.btn:disabled{opacity:.45;cursor:not-allowed}
.btn:disabled:hover{border-color:var(--line);background:#1d2a21}
.formpanel{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px}
.newcontent{display:grid;gap:12px;max-width:720px}
.formgrid{display:grid;gap:12px}
@media(min-width:720px){.formgrid{grid-template-columns:1fr 1fr}.formgrid .wide{grid-column:1/-1}}
.formactions{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.field{display:flex;flex-direction:column;gap:6px;min-width:0}
.field label{font-size:12px;color:var(--muted);letter-spacing:.02em}
input[type="text"],input[type="datetime-local"],textarea,select{
font:14px/1.4 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--ink);
background:#0c140f;border:1px solid var(--line);border-radius:8px;padding:8px 10px;
width:100%;max-width:100%}
textarea{resize:vertical;min-height:88px}
input:focus-visible,textarea:focus-visible,select:focus-visible{
outline:2px solid var(--accent);outline-offset:1px;border-color:#3f7457}
.schedule{display:flex;flex-wrap:wrap;gap:8px;align-items:flex-end;margin:10px 0 0}
.schedule .field{flex:1 1 190px}
.schedule .btn{flex:0 0 auto}
.schedule input{max-width:220px}
footer.site{border-top:1px solid var(--line);margin-top:34px;padding-top:14px;
color:var(--dim);font-size:11.5px;display:flex;flex-wrap:wrap;gap:6px 18px}
.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;
clip:rect(0,0,0,0);white-space:nowrap;border:0}
"""

_NAV = (
    ("/creator", "Command Center"),
    ("/creator/pipeline", "Pipeline"),
    ("/creator/approvals", "Approvals"),
    ("/creator/assets", "Assets"),
    ("/creator/cost", "Cost"),
)

_TZ_LABEL = os.environ.get("TZ", "server local time")

# Source-free panels: rendered greyed, never with sample numbers.
_NOT_CONNECTED = (
    ("Reach &amp; followers", "No analytics readback is connected."),
    ("Revenue", "No commercial feed is connected; the usage ledger is spend, not revenue."),
    ("Inbox replies", "No inbox integration is connected."),
    ("Autopilot", "Publishing stays manual; the approval gate is the only release path."),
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
    css = "banner err" if src.down else "banner"
    return f'<div class="{css}" role="status">{" ".join(parts)}</div>'


# Flash messages accepted from ?msg= after a POST redirect. Query text is never
# trusted: only these keys render, and every substitution is escaped.
_FLASH = {
    "approved": ("ok", "Approved.", "The approval was recorded with its snapshot hash."),
    "rejected": ("ok", "Rejected.", "The rejection was recorded."),
    "created": ("ok", "Created.", "The content version is in the pipeline with status review."),
    "scheduled": ("ok", "Scheduled.",
                  "The publication is scheduled; dispatch re-checks the approval before sending."),
    "error": ("err", "Action failed.", "The approval action could not be completed."),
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
        f'<div class="banner {css}" role="status">'
        f"<strong>{_esc(title)}</strong> {text}</div>"
    )


def _heading(title: str, lede: str) -> str:
    return f'<h1>{_esc(title)}</h1><p class="lede">{_esc(lede)}</p>'


def _page(title: str, active: str, body: str, workspace) -> str:
    name = ""
    if workspace is not None:
        label = str(workspace.get("name") or "").strip()
        if label:
            name = " · " + _esc(label)
    links = []
    for href, label in _NAV:
        current = ' aria-current="page"' if href == active else ""
        links.append(f'<a href="{href}"{current}>{label}</a>')
    nav = '<nav aria-label="CreatorOS pages">' + "".join(links) + "</nav>"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<title>{_esc(title)} · CreatorOS Lite</title>
<style>{_CSS}</style>
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<div class="wrap">
<header class="site">
<div><div class="brand">CreatorOS <span>Lite</span></div>
<p class="sub">dashboard · single workspace{name}</p></div>
{nav}
</header>
<main id="main" tabindex="-1">
{body}
</main>
<footer class="site">
<span>Panels read-only · writes only through the approval module</span>
<span>no external CSS, JS or fonts</span>
<span>times shown in {_esc(_TZ_LABEL)}</span>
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
        _kpi("Posts in pipeline", _num(pipeline), "content_version: ideation → scheduled",
             pipeline is None),
        _kpi("Awaiting approval", _num(awaiting), "approval: pending, unexpired",
             awaiting is None),
        _kpi("Scheduled", _num(scheduled), "publication: scheduled", scheduled is None),
        _kpi("Published", _num(published), "publication: confirmed", published is None),
        _kpi("Spend this month", spend_value, spend_note, spend_off),
    )
    return '<dl class="kpis">' + "".join(cards) + "</dl>"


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
<h2 id="new-content">New content</h2>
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

    creator_api reads a timestamp without an offset as UTC, so the field is
    labelled UTC and the browser hint (min) uses the UTC clock too.
    """
    cv_id = "" if row.get("id") is None else str(row.get("id"))
    if not cv_id:
        return ""
    action_id = _esc(cv_id)
    input_id = f"due-{action_id}"
    floor = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")
    return (
        '<form class="schedule" method="post" '
        f'action="/creator/schedule/{action_id}" '
        'enctype="application/x-www-form-urlencoded">'
        f'<div class="field"><label for="{input_id}">Publish at (UTC — Riyadh is UTC+3)</label>'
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
    lines = [
        f'<h3 class="t">{_esc(_clip(row.get("title") or "Untitled", 120))}</h3>',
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
            "Command Center",
            "Real rows only: content pipeline, approvals, publications and the usage ledger. "
            "Panels without a source are explicitly not connected.",
        )
        + _banner(src)
        + _flash(request)
        + _kpis(src)
        + _new_content_form()
        + '<section aria-labelledby="pipeline">'
          '<h2 id="pipeline">Pipeline snapshot</h2>'
        + _kanban(rows, limit=4)
        + '<p class="note"><a href="/creator/pipeline">Open the full pipeline →</a></p></section>'
        + _not_connected_section()
    )
    return HTMLResponse(_page("Command Center", "/creator", body, workspace))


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
        )
        + _banner(src)
        + _flash(request)
        + '<section aria-labelledby="board"><h2 id="board">Content pipeline</h2>'
        + _kanban(rows, schedule_forms=True)
        + "</section>"
        + (f'<p class="note">{_esc(note)}</p>' if note else "")
        + '<p class="note">A schedule form appears only when the latest approval is still '
          "valid. Publish-at values are UTC (a timestamp without an offset is read as UTC).</p>"
        + '<p class="note">Approval actions post from the review cards; the dispatcher '
          "re-checks the approval hash before publishing.</p>"
    )
    return HTMLResponse(_page("Pipeline", "/creator/pipeline", body, workspace))


# --------------------------------------------------------------------------- #
# Approvals: history page + the two approval action routes.
# --------------------------------------------------------------------------- #


def _approval_row(row) -> str:
    title = _esc(_clip(row.get("content_title") or "", 100)) or "—"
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


async def _decide_route(content_version_id: str, approved: bool, request: Request):
    """Shared body of the approve/reject routes: never 500, always a flash."""
    if approval is None:
        return _redirect_creator("error", "approval module not installed")
    try:
        UUID(content_version_id)
    except (ValueError, AttributeError):
        return _redirect_creator("error", "invalid content version id")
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
        return _redirect_creator("error", str(exc) or "invalid approval state")
    except psycopg.Error as exc:
        return _redirect_creator("error", _failure(exc))
    except Exception as exc:  # never 500 an action route
        return _redirect_creator("error", type(exc).__name__)
    return _redirect_creator("approved" if approved else "rejected")


@router.post("/creator/approve/{content_version_id}")
async def approve_content(content_version_id: str, request: Request):
    """Record an approval; creates a pending request first when none is usable."""
    return await _decide_route(content_version_id, True, request)


@router.post("/creator/reject/{content_version_id}")
async def reject_content(content_version_id: str, request: Request):
    """Record a rejection; creates a pending request first when none is usable."""
    return await _decide_route(content_version_id, False, request)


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
