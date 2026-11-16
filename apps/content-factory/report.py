"""Weekly report for CreatorOS Lite (week 4, module B).

What it does
------------
Builds one plain-text weekly report from real rows only, sends it to Telegram
when the owner configured ``TELEGRAM_BOT_TOKEN`` + ``TELEGRAM_CHAT_ID``, and
re-arms itself through the Postgres job queue so the chain survives restarts,
crashes and an unconfigured Telegram.

Rules this module keeps
-----------------------
* every tenant statement is workspace-scoped (``workspace_id = %s::uuid``) and
  every value is a bound parameter; there is no DDL and no f-string SQL;
* the numbers reuse the dashboard definitions on purpose, so report and
  dashboard agree: spend is ``sum(settled_minor)`` (never ``reserved_minor``)
  grouped per currency, and provenance gaps are exactly
  ``provenance.missing_provenance()`` (assets with a NULL licence or model);
* Telegram is optional: without both env vars ``send_telegram`` returns
  ``False`` immediately and the text is still built;
* the bot token and chat id are never logged, stored or put in an error
  message: failures log only the exception class or the HTTP status;
* ``report_job`` arms the next 7-day report *before* it builds anything and only
  then builds/sends. A failed send, a missing env var or a failed summary is
  logged and swallowed (the chain stays armed); only an ``enqueue`` failure
  raises, which is correct because jobs.py then retries and nothing was queued
  twice. Re-raising on a build failure would instead let every retry arm another
  chain, turning one bad week into duplicate weekly reports forever.

Integration (main.py -- the lead owns that file)::

    import report as creator_report  # noqa: F401 - import registers the "report" job handler

    def _ensure_weekly_report() -> None:          # next to _ensure_maintenance
        try:
            rows = creator_db.query(
                creator_db.WS,
                "select 1 from jobs where workspace_id = %s::uuid and kind = 'report' "
                "and status in ('queued','running') limit 1",
                (creator_db.WS,),
            )
            if not rows:
                creator_jobs.enqueue("report", {})
        except Exception:
            pass

    # inside init_db(), after _ensure_maintenance():
    _ensure_weekly_report()

Public interface::

    from report import summary, render_text, send_telegram, report_job, report_payload

    data = summary(7)                 # -> dict, read-only
    text = render_text(data)          # -> str, <= 2000 chars, plain text
    ok   = send_telegram(text)        # -> bool, never raises, no retries
    report_job({})                    # job handler: re-arms, then builds and sends
    payload = report_payload(30)      # same dict as summary(30), no side effects
"""
from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping

import jobs
from db import WS, query

try:  # week-3 module; the report must still import if it is ever absent
    import provenance
except ImportError:  # pragma: no cover - provenance ships in the same image
    provenance = None  # type: ignore[assignment]

log = logging.getLogger("report")

# -- constants ---------------------------------------------------------------
REPORT_KIND = "report"
SOURCE_NAME = "CreatorOS Lite"
DEFAULT_WINDOW_DAYS = 7
MAX_WINDOW_DAYS = 366
REPORT_INTERVAL_DAYS = 7

# Telegram is optional; these are the only two values it needs. Both names are
# logged (never the values) so an operator can see what is missing.
TELEGRAM_TOKEN_ENV = "TELEGRAM_BOT_TOKEN"
TELEGRAM_CHAT_ENV = "TELEGRAM_CHAT_ID"
TELEGRAM_API = "https://api.telegram.org"
TELEGRAM_TIMEOUT_S = 10  # one bounded attempt: the job chain is the retry policy
TELEGRAM_MAX_CHARS = 4096  # Telegram's own sendMessage limit
MAX_REPORT_CHARS = 2000  # our report stays well below the Telegram limit

# Canonical pipeline order for rendering and for the summary dict: a stable
# report across runs, and statuses this deployment does not know yet are kept
# (appended alphabetically) instead of silently dropped.
PIPELINE_ORDER: tuple[str, ...] = (
    "ideation",
    "producing",
    "review",
    "approved",
    "scheduled",
    "published",
    "archived",
)

# Small ISO-4217 exponent map. Unknown codes fall back to the lab convention:
# a code ending in "_cents" is 2 decimals, one ending in "_minor" is whole
# units, everything else follows the ISO norm of 2. (The dashboard's own money
# renderer assumes 2; for USD -- the workspace currency -- the two agree.)
CURRENCY_EXPONENTS: dict[str, int] = {
    "USD": 2, "EUR": 2, "GBP": 2, "SAR": 2, "AED": 2, "CAD": 2, "AUD": 2,
    "CHF": 2, "CNY": 2, "INR": 2, "BRL": 2, "MXN": 2, "ZAR": 2, "TRY": 2,
    "EGP": 2, "HUF": 2, "PLN": 2, "RUB": 2, "UAH": 2, "ILS": 2, "SEK": 2,
    "NOK": 2, "DKK": 2, "NZD": 2, "SGD": 2, "HKD": 2, "THB": 2, "IDR": 2,
    "MYR": 2, "PHP": 2, "PKR": 2, "BDT": 2, "NGN": 2, "KES": 2, "GHS": 2,
    "MAD": 2, "QAR": 2,
    "JPY": 0, "KRW": 0, "VND": 0, "CLP": 0, "ISK": 0,
    "BHD": 3, "KWD": 3, "JOD": 3, "OMR": 3, "TND": 3,
}

# -- SQL: constants only, never built with f-strings -------------------------
# Tenant predicates lead every WHERE (RLS-ready) and uuid parameters carry an
# explicit ::uuid cast, matching the rest of the app.
_PIPELINE_SQL = """
SELECT status, count(*)::int AS n
FROM content_version
WHERE workspace_id = %s::uuid
GROUP BY status
ORDER BY status
"""

# Same definition as the dashboard KPI: pending and not past its expiry.
_AWAITING_APPROVAL_SQL = """
SELECT count(*)::int AS n
FROM approval
WHERE workspace_id = %s::uuid
  AND status = 'pending'
  AND (expires_at IS NULL OR expires_at > now())
"""

# Still valid now, lapses within a day: pending + approved is exactly the set
# approval.expire_stale() sweeps, so the alert cannot disagree with the sweep.
_APPROVALS_EXPIRING_SQL = """
SELECT count(*)::int AS n
FROM approval
WHERE workspace_id = %s::uuid
  AND status IN ('pending', 'approved')
  AND expires_at IS NOT NULL
  AND expires_at > now()
  AND expires_at <= now() + interval '24 hours'
"""

_SCHEDULED_SQL = """
SELECT count(*)::int AS n
FROM publication
WHERE workspace_id = %s::uuid AND state = 'scheduled'
"""

_CONFIRMED_SQL = """
SELECT count(*)::int AS n
FROM publication
WHERE workspace_id = %s::uuid AND state = 'confirmed'
"""

_FAILED_UNKNOWN_SQL = """
SELECT count(*)::int AS n
FROM publication
WHERE workspace_id = %s::uuid AND state IN ('failed', 'unknown')
"""

# settled_minor only -- reserved_minor is a hold, not spend. Grouped by
# currency so a mixed-currency window cannot be summed into a fake single total.
_SPEND_SQL = """
SELECT currency, coalesce(sum(settled_minor), 0)::bigint AS minor
FROM usage_entry
WHERE workspace_id = %s::uuid
  AND occurred_at >= now() - make_interval(days => %s::integer)
GROUP BY currency
ORDER BY currency
"""

# Fallback used only if provenance.py is missing: identical predicate to
# provenance.missing_provenance(). The legacy asset table has no workspace_id.
_PROVENANCE_GAPS_SQL = """
SELECT count(*)::int AS n
FROM asset
WHERE licence IS NULL OR model IS NULL
"""

_TOP_LEARNINGS_SQL = """
SELECT title, created_at
FROM learning_note
WHERE workspace_id = %s::uuid
ORDER BY created_at DESC NULLS LAST, id
LIMIT 3
"""


# -- value helpers -----------------------------------------------------------
def _int(value: Any) -> int:
    """Integer count/amount; anything unreadable reads as 0, never raises."""
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    return str(value)


def _iso(value: Any) -> str | None:
    """JSON-safe timestamp for report_payload consumers; None stays None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _window_days(days: Any) -> int:
    """Validate the look-back window; a bad value is a caller error (ValueError)."""
    if isinstance(days, bool) or days is None:
        raise ValueError("days must be a positive integer")
    try:
        value = int(days)
    except (TypeError, ValueError):
        raise ValueError("days must be a positive integer") from None
    if value < 1 or value > MAX_WINDOW_DAYS:
        raise ValueError(f"days must be between 1 and {MAX_WINDOW_DAYS}")
    return value


def _scalar(sql: str, params: tuple) -> int:
    rows = query(WS, sql, params)
    if not rows:
        return 0
    return _int(rows[0].get("n"))


# -- reader helpers ----------------------------------------------------------
def _pipeline() -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in query(WS, _PIPELINE_SQL, (WS,)):
        status = _text(row.get("status")).strip()
        if not status:
            continue
        counts[status] = _int(row.get("n"))
    ordered: dict[str, int] = {}
    for status in PIPELINE_ORDER:
        if status in counts:
            ordered[status] = counts.pop(status)
    for status in sorted(counts):  # statuses this build does not know yet
        ordered[status] = counts[status]
    return ordered


def _spend(window: int) -> dict[str, int]:
    spend: dict[str, int] = {}
    for row in query(WS, _SPEND_SQL, (WS, window)):
        code = _text(row.get("currency")).strip() or "?"
        spend[code] = spend.get(code, 0) + _int(row.get("minor"))
    return spend


def _provenance_gaps() -> int:
    """Count assets missing rights metadata, reusing the week-3 definition."""
    if provenance is not None:
        return len(provenance.missing_provenance())
    return _scalar(_PROVENANCE_GAPS_SQL, (WS,))


def _top_learnings() -> list[dict]:
    learnings: list[dict] = []
    for row in query(WS, _TOP_LEARNINGS_SQL, (WS,))[:3]:
        learnings.append(
            {
                "title": _text(row.get("title")),
                "created_at": _iso(row.get("created_at")),
            }
        )
    return learnings


# -- public interface --------------------------------------------------------
def summary(days: int = DEFAULT_WINDOW_DAYS) -> dict:
    """Real-row weekly summary for the whole workspace, no side effects.

    Shape::

        {
          "window_days": 7,
          "pipeline": {"review": 2, "scheduled": 1},     # content_version status counts
          "awaiting_approval": 3,                        # pending, not expired
          "scheduled": 4, "confirmed": 2, "failed_or_unknown": 1,   # publications
          "spend_minor_by_currency": {"USD": 1234},      # settled_minor in the window
          "provenance_gaps": 3,                          # assets with NULL licence/model
          "approvals_expiring_24h": 1,                   # pending+approved, lapsing today
          "top_learnings": [{"title": "...", "created_at": "2026-11-14T..."}],
        }

    A missing table or an unavailable database raises: the weekly job logs it and
    keeps the chain armed rather than reporting invented zeros.
    """
    window = _window_days(days)
    return {
        "window_days": window,
        "pipeline": _pipeline(),
        "awaiting_approval": _scalar(_AWAITING_APPROVAL_SQL, (WS,)),
        "scheduled": _scalar(_SCHEDULED_SQL, (WS,)),
        "confirmed": _scalar(_CONFIRMED_SQL, (WS,)),
        "failed_or_unknown": _scalar(_FAILED_UNKNOWN_SQL, (WS,)),
        "spend_minor_by_currency": _spend(window),
        "provenance_gaps": _provenance_gaps(),
        "approvals_expiring_24h": _scalar(_APPROVALS_EXPIRING_SQL, (WS,)),
        "top_learnings": _top_learnings(),
    }


def currency_exponent(currency: str) -> int:
    """Decimal digits stored for one minor unit of ``currency``.

    Known ISO codes use CURRENCY_EXPONENTS; unknown codes fall back to the lab
    convention (``*_cents`` -> 2, ``*_minor`` -> 0, otherwise 2, the ISO norm).
    """
    code = _text(currency).strip().upper()
    if code in CURRENCY_EXPONENTS:
        return CURRENCY_EXPONENTS[code]
    lowered = code.lower()
    if lowered.endswith("_cents"):
        return 2
    if lowered.endswith("_minor"):
        return 0
    return 2


def format_minor(minor: Any, currency: Any = "") -> str:
    """Integer minor units -> ``"USD 12.34"`` using the currency's exponent.

    Never guesses a currency for the code, and returns ``"?"`` (not 0) when the
    amount is unreadable, so a missing value cannot masquerade as real spend.
    """
    code = _text(currency).strip()
    try:
        units = int(minor)
    except (TypeError, ValueError):
        return f"{code} ?".strip() if code else "?"
    exponent = currency_exponent(code)
    sign = "-" if units < 0 else ""
    units = abs(units)
    if exponent == 0:
        amount = f"{units:,}"
    else:
        scale = 10 ** exponent
        whole, fraction = divmod(units, scale)
        amount = f"{whole:,}.{fraction:0{exponent}d}"
    return f"{code} {sign}{amount}".strip()


def _plural(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def _pipeline_line(pipeline: Any) -> str:
    if not isinstance(pipeline, Mapping) or not pipeline:
        return "none"
    return " · ".join(
        f"{_text(status).strip()} {_int(count)}" for status, count in pipeline.items()
    )


def _spend_line(spend: Any) -> str:
    if not isinstance(spend, Mapping) or not spend:
        return "none recorded"
    return " · ".join(format_minor(minor, code) for code, minor in spend.items())


def _gap_line(gaps: int) -> str:
    return f"{_plural(gaps, 'asset', 'assets')} missing licence/model"


def _short_date(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = _text(value).strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return text[:16]


def _learnings_block(learnings: Any) -> list[str]:
    lines = ["Latest learnings:"]
    items = []
    if isinstance(learnings, (list, tuple)):
        items = [item for item in learnings[:3] if isinstance(item, Mapping)]
    if not items:
        lines.append("- none recorded")
        return lines
    for item in items:
        title = " ".join(_text(item.get("title")).split()) or "(untitled)"
        if len(title) > 96:
            title = title[:95].rstrip() + "..."
        when = _short_date(item.get("created_at"))
        lines.append(f"- {title}" + (f" ({when})" if when else ""))
    return lines


def _clip(text: str, limit: int = MAX_REPORT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)] + "..."


def render_text(s: Mapping[str, Any]) -> str:
    """Plain-text, Telegram-friendly report (no markdown, never over 2000 chars).

    Reads the summary dict defensively: absent keys render as honest zeros /
    "none recorded", never as invented numbers. Same input -> same text.
    """
    if not isinstance(s, Mapping):
        raise TypeError("render_text: summary must be a mapping")

    days = _int(s.get("window_days"))
    if days < 1:
        days = DEFAULT_WINDOW_DAYS
    window = f"last {_plural(days, 'day', 'days')}"
    gaps = _int(s.get("provenance_gaps"))

    lines = [
        f"{SOURCE_NAME} - weekly report - {window}",
        "",
        "Pipeline: " + _pipeline_line(s.get("pipeline")),
        "Approvals: "
        + f"{_int(s.get('awaiting_approval'))} awaiting decision · "
        + f"{_int(s.get('approvals_expiring_24h'))} expiring within 24 hours",
        "Publishing: "
        + f"{_int(s.get('scheduled'))} scheduled · "
        + f"{_int(s.get('confirmed'))} confirmed · "
        + f"{_int(s.get('failed_or_unknown'))} failed or unknown",
        "Spend (settled): " + _spend_line(s.get("spend_minor_by_currency")),
        "Provenance: " + _gap_line(gaps),
        "",
    ]
    lines.extend(_learnings_block(s.get("top_learnings")))
    return _clip("\n".join(lines).rstrip() + "\n")


def _telegram_config() -> tuple[str, str] | None:
    """(token, chat_id) only when both are configured; values are never logged."""
    token = (os.environ.get(TELEGRAM_TOKEN_ENV) or "").strip()
    chat_id = (os.environ.get(TELEGRAM_CHAT_ENV) or "").strip()
    if not token or not chat_id:
        return None
    return token, chat_id


def send_telegram(text: str) -> bool:
    """POST one message to the Telegram Bot API; True only when it was accepted.

    Returns False without touching the network when either env var is missing,
    never raises, never retries (the job chain is the retry policy), and logs
    nothing that could contain the bot token or the chat id.
    """
    if not isinstance(text, str) or not text.strip():
        return False
    config = _telegram_config()
    if config is None:
        log.info(
            "telegram: %s/%s not configured; report text built but not sent",
            TELEGRAM_TOKEN_ENV,
            TELEGRAM_CHAT_ENV,
        )
        return False

    token, chat_id = config
    body = json.dumps(
        {
            "chat_id": chat_id,
            "text": text[:TELEGRAM_MAX_CHARS],
            "disable_web_page_preview": True,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{TELEGRAM_API}/bot{token}/sendMessage",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TELEGRAM_TIMEOUT_S) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        log.warning("telegram: send failed with http %s", getattr(error, "code", "?"))
        return False
    except Exception as error:  # noqa: BLE001 - a report must never crash the worker
        log.warning("telegram: send failed (%s)", type(error).__name__)
        return False

    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        log.warning("telegram: send failed (non-JSON response)")
        return False
    if not isinstance(payload, Mapping) or payload.get("ok") is not True:
        log.warning("telegram: send rejected by the Telegram API")
        return False
    log.info("telegram: weekly report delivered (%s chars)", len(text))
    return True


def _next_run_at() -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=REPORT_INTERVAL_DAYS)


def _payload_days(payload: Any) -> int:
    if not isinstance(payload, Mapping):
        return DEFAULT_WINDOW_DAYS
    value = payload.get("days", payload.get("window_days", DEFAULT_WINDOW_DAYS))
    try:
        return _window_days(value)
    except ValueError:
        return DEFAULT_WINDOW_DAYS


def report_job(payload: dict) -> None:
    """Job handler for kind ``report``: arm next week's run, then build and send.

    The re-arm happens first and unconditionally, so the chain cannot die:
    a failed send, a missing Telegram config or a failed summary is logged and
    swallowed (raising would make jobs.py retry and arm duplicate chains), while
    an ``enqueue`` failure propagates so jobs.py retries -- nothing was queued
    in that case, so the retry cannot duplicate the chain.
    """
    days = _payload_days(payload)
    next_run = _next_run_at()
    jobs.enqueue(REPORT_KIND, {}, run_after=next_run.isoformat())

    text = ""
    sent = False
    try:
        data = summary(days)
        text = render_text(data)
        sent = send_telegram(text)
    except Exception as error:  # noqa: BLE001 - see docstring: chain > one retry
        log.error(
            "report: could not build the weekly report (%s); next report is armed for %s",
            type(error).__name__,
            next_run.date(),
        )
        return
    if sent:
        log.info("report: delivered; next report queued for %s", next_run.date())
    else:
        # Telegram is optional; producing the text was never conditional on it.
        # With both env vars absent the container log is the delivery channel, so
        # the report is still emitted (bounded: render_text is <= 2000 chars).
        log.info("report: not delivered; text follows\n%s", text)
        log.warning("report: next report queued for %s", next_run.date())


def report_payload(days: int = DEFAULT_WINDOW_DAYS) -> dict:
    """The weekly summary as JSON-safe data; sends nothing and queues nothing."""
    return summary(days)


# Import side effect, same contract as publisher.py: importing the module binds
# the real handler, so main.py only needs to import it.
jobs.register(REPORT_KIND, report_job)

__all__ = [
    "summary",
    "render_text",
    "send_telegram",
    "report_job",
    "report_payload",
    "currency_exponent",
    "format_minor",
    "DEFAULT_WINDOW_DAYS",
    "MAX_WINDOW_DAYS",
    "MAX_REPORT_CHARS",
    "REPORT_INTERVAL_DAYS",
    "REPORT_KIND",
    "TELEGRAM_TIMEOUT_S",
    "TELEGRAM_MAX_CHARS",
    "CURRENCY_EXPONENTS",
    "PIPELINE_ORDER",
]
