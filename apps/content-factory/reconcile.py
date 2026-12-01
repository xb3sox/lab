"""Publication reconciliation loop for CreatorOS Lite (round 5, module B).

``publisher.handle_publish`` leaves a delivered post in ``publication.state='processing'``; the
only thing that can move it to ``confirmed`` / ``failed`` / ``unknown`` is a *readback* of the
provider. Before this module nothing performed that readback, so a real publication stayed
``processing`` forever. This module is the missing end of the state machine::

    processing --get_status--> published  --published_transition--> confirmed
    processing --get_status--> failed     --published_transition--> failed
    processing --get_status--> unknown    --published_transition--> unknown
    processing --get_status--> processing           (still in flight: no change)
    processing --get_status--> <any other word>     (untrusted: unknown)
    processing --retryable read error-->            (no change: retried next sweep)
    processing --no confirmation after 24 h--------> unknown  (reconcile_stale)

Three rules are load-bearing:

* **The sweep only reads the provider.** ``reconcile_processing`` calls ``Publisher.get_status``
  and nothing else: there is no ``create_post`` anywhere in this module, so a reconciliation
  can never re-upload, re-post or "confirm" a post that was not actually delivered.
* **Dry-run publications are never confirmed and never aged into ``unknown``.** The
  ``DryRunPublisher`` mints ``provider_id='dryrun:<uuid>'`` and answers ``'processing'``
  forever *by design* (it must not lie about a publication). The lab runs with
  ``PUBLISH_DRY_RUN=1``, so these rows accumulate and never leave ``processing``. Every
  candidate query below excludes the ``dryrun:`` prefix in SQL with the same case-insensitive
  predicate, and the count is reported separately (``dryrun`` / ``processing_dryrun``).
  Excluding them in the query rather than only in Python is deliberate: they would otherwise
  fill the ``LIMIT`` window (oldest-``updated_at`` first) and starve real publications forever.
* **A retryable read error is not a state change.** The row stays ``processing`` and the next
  sweep retries; ``reconcile_stale`` is the bound that eventually turns an unconfirmable
  publication into ``unknown`` so it becomes visible in alerts.

Provider ids and status words are treated as untrusted input: the id must look like a plausible
provider id, and the status word is mapped through ``publisher.published_transition`` (its
allowlists), never written to the row directly. Every statement is parameterized and carries
``workspace_id = %s::uuid``; there is no DDL, no network call outside the adapter and no secret
in a log line or in ``last_error`` (credential patterns are scrubbed and text is bounded).

Importing this module has no effects beyond defining it (it does not register a job kind and
does not start anything). Wiring options, in order of preference:

1. call :func:`reconcile_processing` and :func:`reconcile_stale` from the existing 5-minute
   maintenance tick in ``main.py`` (feed the returned counts into the tick payload);
2. or call :func:`register_job` once and enqueue the first ``reconcile`` job; each run calls
   both sweeps and re-arms itself ``RECONCILE_INTERVAL_MINUTES`` out.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
from typing import Any

import jobs
import publisher
import postiz
from db import WS, execute, query

# --------------------------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------------------------

#: ``publication.state`` values (see creator_schema.publication_state_chk).
STATES: tuple[str, ...] = (
    "scheduled", "dispatching", "processing", "confirmed", "failed", "unknown",
)
#: ``DryRunPublisher`` provider-id prefix for the credential-free rehearsals.
DRYRUN_PREFIX = "dryrun:"
#: SQL ``LIKE`` pattern of :data:`DRYRUN_PREFIX` (bound as a parameter, never interpolated).
DRYRUN_LIKE = DRYRUN_PREFIX + "%"
#: A provider id longer than this is corrupt, not something to hand to an adapter.
MAX_PROVIDER_ID_CHARS = 200
#: ``publication.last_error`` budget, same as publisher.py / dispatch.py / jobs.py.
ERROR_CHARS = 500
#: Default and maximum rows one sweep may touch (keeps the maintenance tick short).
DEFAULT_LIMIT = 20
MAX_LIMIT = 500
#: Default staleness bound: a publication in ``processing`` this long without a provider
#: answer becomes ``unknown`` so it shows up in alerts instead of hiding in flight forever.
STALE_HOURS = 24
MAX_STALE_HOURS = 24 * 365
#: Exact ``last_error`` wording written by reconcile_stale (``hours`` substituted).
STALE_ERROR_TEMPLATE = "no provider confirmation within {hours}h"
#: Optional job kind + cadence used by :func:`register_job` / :func:`reconcile_job`.
RECONCILE_JOB_KIND = "reconcile"
RECONCILE_INTERVAL_MINUTES = 5

# Self-contained logger (uvicorn does not configure application loggers), same reasoning as
# jobs.py / publisher.py / dispatch.py. Only ids, states, counts and scrubbed errors are logged.
log = logging.getLogger("reconcile")
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s reconcile: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False

# credential-ish "scheme://user:password@" fragments are scrubbed before anything is stored.
_CREDENTIALS = re.compile(r"(://[^:/@\s]+:)[^@\s]+@")


# --------------------------------------------------------------------------------------------
# SQL (constants only, no f-string building, every statement workspace-scoped)
# --------------------------------------------------------------------------------------------

# Oldest first: a publication that has been waiting longest gets its readback first. Dry-run
# rows are excluded here (not only in Python) so their infinite backlog cannot consume the
# LIMIT window and starve real publications. The matching dry-run count is COUNT_DRYRUN_SQL.
SELECT_PROCESSING_SQL = """
SELECT p.id, p.provider_id, p.state, p.updated_at
FROM publication AS p
WHERE p.workspace_id = %s::uuid
  AND p.state = 'processing'
  AND p.provider_id IS NOT NULL
  AND p.provider_id <> ''
  AND lower(p.provider_id) NOT LIKE %s
ORDER BY p.updated_at ASC, p.id ASC
LIMIT %s::integer
"""

# Dry-run rehearsals are counted, never read back and never confirmed: their adapter answers
# 'processing' forever on purpose. Same predicate as the exclusion above, so the two sets can
# never overlap.
COUNT_DRYRUN_SQL = """
SELECT count(*)::int AS n
FROM publication
WHERE workspace_id = %s::uuid
  AND state = 'processing'
  AND provider_id IS NOT NULL
  AND provider_id <> ''
  AND lower(provider_id) LIKE %s
"""

# Only a row that is still 'processing' may be marked unknown: if another sweep (or a
# readback that raced us) already moved it, this changes nothing.
MARK_UNKNOWN_SQL = """
UPDATE publication
SET state = 'unknown',
    last_error = %s,
    updated_at = now()
WHERE workspace_id = %s::uuid
  AND id = %s::uuid
  AND state = 'processing'
"""

# Staleness bound. FOR UPDATE SKIP LOCKED means two overlapping sweeps split the batch instead
# of both flipping the same rows; the elapsed check and the state predicate are re-applied
# inside the UPDATE so a row confirmed between the sub-select and the write is left alone.
# Dry-run rows are excluded for the same reason as above (their provider never answers, and a
# rehearsal must not turn into an 'unknown' alert 24 h after it was simulated).
STALE_SQL = """
WITH stale AS (
    SELECT p.id
    FROM publication AS p
    WHERE p.workspace_id = %s::uuid
      AND p.state = 'processing'
      AND p.updated_at < %s::timestamptz
      AND p.provider_id IS NOT NULL
      AND p.provider_id <> ''
      AND lower(p.provider_id) NOT LIKE %s
    ORDER BY p.updated_at ASC, p.id ASC
    LIMIT %s::integer
    FOR UPDATE SKIP LOCKED
)
UPDATE publication AS p
SET state = 'unknown',
    last_error = %s,
    updated_at = now()
FROM stale
WHERE p.id = stale.id
  AND p.workspace_id = %s::uuid
  AND p.state = 'processing'
"""

# One aggregate row: counts per state (dashboard/report), plus the three numbers an operator
# actually needs to alert on.
SUMMARY_SQL = """
SELECT count(*)::int AS total,
       count(*) FILTER (WHERE state = 'scheduled')::int   AS scheduled,
       count(*) FILTER (WHERE state = 'dispatching')::int AS dispatching,
       count(*) FILTER (WHERE state = 'processing')::int  AS processing,
       count(*) FILTER (WHERE state = 'confirmed')::int   AS confirmed,
       count(*) FILTER (WHERE state = 'failed')::int      AS failed,
       count(*) FILTER (WHERE state = 'unknown')::int     AS unknown,
       count(*) FILTER (
           WHERE state = 'processing'
             AND lower(coalesce(provider_id, '')) LIKE %s
       )::int AS processing_dryrun,
       count(*) FILTER (
           WHERE state = 'processing'
             AND provider_id IS NOT NULL AND provider_id <> ''
             AND lower(provider_id) NOT LIKE %s
             AND updated_at < %s::timestamptz
       )::int AS processing_stale,
       count(*) FILTER (
           WHERE state = 'processing'
             AND (provider_id IS NULL OR provider_id = '')
       )::int AS processing_missing_provider,
       min(updated_at) FILTER (WHERE state = 'processing') AS oldest_processing_at
FROM publication
WHERE workspace_id = %s::uuid
"""


# --------------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------------


def _utcnow() -> dt.datetime:
    """Clock seam: tests replace this to get a fake clock; production uses the real UTC clock."""
    return dt.datetime.now(dt.timezone.utc)


def _describe(error: BaseException | str) -> str:
    """Single-line, credential-scrubbed, truncated text safe for logs and ``last_error``."""
    if isinstance(error, BaseException):
        try:
            text = f"{type(error).__name__}: {error}"
        except Exception:  # noqa: BLE001 - a broken __str__ must not break the sweep
            text = type(error).__name__
    else:
        text = str(error)
    text = " ".join(text.split())
    text = _CREDENTIALS.sub(r"\1***@", text)
    token = (os.environ.get(publisher.BUFFER_TOKEN_ENV) or "").strip()
    if token and token in text:
        text = text.replace(token, "***")
    return text[:ERROR_CHARS]


def _iso(value: Any) -> str | None:
    """Render a DB timestamp (datetime or str) as an ISO-8601 string for JSON."""
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    text = str(value).strip()
    return text or None


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _limit(value: Any) -> int:
    """Validate a sweep ``limit``: integer >= 0, clamped to :data:`MAX_LIMIT`."""
    if isinstance(value, (bool, float)):
        raise ValueError("limit must be an integer >= 0")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError("limit must be an integer >= 0") from None
    if number < 0:
        raise ValueError("limit must be an integer >= 0")
    return min(number, MAX_LIMIT)


def _hours(value: Any) -> int:
    """Validate a staleness window: integer >= 1, clamped to :data:`MAX_STALE_HOURS`."""
    if isinstance(value, (bool, float)):
        raise ValueError("hours must be an integer >= 1")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError("hours must be an integer >= 1") from None
    if number < 1:
        raise ValueError("hours must be an integer >= 1")
    return min(number, MAX_STALE_HOURS)


def _cutoff(hours: int) -> dt.datetime:
    """Aware UTC instant ``hours`` in the past (computed from the seamable app clock)."""
    return _utcnow() - dt.timedelta(hours=hours)


def is_dryrun_provider(provider_id: Any) -> bool:
    """True for the local ``dryrun:<uuid>`` ids minted by ``publisher.DryRunPublisher``.

    Case-insensitive on purpose: the prefix is matched, not parsed, and nothing is ever
    inferred from the rest of the provider id.
    """
    text = "" if provider_id is None else str(provider_id).strip().lower()
    return text.startswith(DRYRUN_PREFIX)


def _mark_unknown(publication_id: str, reason: str) -> None:
    """Store ``state='unknown'`` on one still-``processing`` publication (bounded text)."""
    execute(WS, MARK_UNKNOWN_SQL, (_describe(reason), WS, publication_id))


def _count_dryrun() -> int:
    """How many ``processing`` publications are dry-run rehearsals (workspace-wide)."""
    rows = query(WS, COUNT_DRYRUN_SQL, (WS, DRYRUN_LIKE))
    return _int(rows[0].get("n")) if rows else 0


def _apply_status(publication_id: str, provider_id: str, status: Any) -> str | None:
    """Map one provider status onto the publication row; return the counter key to bump.

    ``publisher.published_transition`` owns the allowlists: ``published/sent/confirmed`` ->
    ``confirmed``, ``failed/error`` -> ``failed``, ``processing/pending/scheduled/queued/
    sending`` -> no change, anything else -> ``unknown``. Returns ``None`` when the row is
    still in flight (nothing to count) and ``"retry_later"`` when the write itself failed.
    """
    try:
        outcome = publisher.published_transition(provider_id, status)
    except Exception as error:  # noqa: BLE001 - one bad row must not abort the sweep
        log.error(
            "reconcile: publication %s readback write failed (%s); row left processing",
            publication_id, _describe(error),
        )
        return "retry_later"
    if not outcome:
        # The readback found no publication for this provider id (deleted/raced). Never guess.
        _mark_unknown(
            publication_id,
            "readback found no publication row for this provider id; outcome not determined.",
        )
        return "unknown"
    state = str(outcome.get("state") or "").strip().lower()
    if state in ("confirmed", "failed", "unknown"):
        return state
    return None


# --------------------------------------------------------------------------------------------
# Reconciliation sweeps
# --------------------------------------------------------------------------------------------


def reconcile_processing(limit: int = DEFAULT_LIMIT) -> dict:
    """Read every live ``processing`` publication back from its provider once.

    Candidates: ``state='processing'``, non-empty ``provider_id``, not a ``dryrun:`` id,
    oldest ``updated_at`` first, at most ``limit`` rows. Each row is read with the configured
    adapter's ``get_status`` and mapped through ``publisher.published_transition``. A retryable
    read error leaves the row ``processing`` for the next sweep; an unknown/unexpected error
    marks it ``unknown`` so a human can reconcile it.

    Returns ``{"checked", "confirmed", "failed", "unknown", "dryrun", "retry_later"}``:

    * ``checked`` -- live candidates examined by this sweep (dry-run rows are *not* included);
    * ``confirmed`` / ``failed`` / ``unknown`` -- transitions this sweep actually applied;
    * ``dryrun`` -- ``processing`` dry-run publications counted separately (workspace-wide);
    * ``retry_later`` -- rows whose status could not be read/applied now, still ``processing``.

    Rows that the provider still reports as in flight are counted only in ``checked``; they are
    not an error. The sweep takes no row locks: ``get_status`` may block on the network and the
    writebacks are guarded by ``state='processing'``, so two overlapping sweeps are harmless.
    """
    max_rows = _limit(limit)
    counts = {"checked": 0, "confirmed": 0, "failed": 0, "unknown": 0,
              "dryrun": 0, "retry_later": 0}

    if max_rows:
        candidates = query(WS, SELECT_PROCESSING_SQL, (WS, DRYRUN_LIKE, max_rows))
        adapter: publisher.Publisher | None = None
        if candidates:
            try:
                adapter = publisher.get_publisher()
            except Exception as error:  # noqa: BLE001 - a broken selection is "retry later"
                log.error(
                    "reconcile: no publisher adapter (%s); %s publication(s) left processing",
                    _describe(error), len(candidates),
                )
                counts["retry_later"] += len(candidates)
                candidates = []

        for candidate in candidates:
            publication_id = str(candidate.get("id") or "").strip()
            provider_id = str(candidate.get("provider_id") or "").strip()
            if not publication_id:
                continue
            # Defence in depth: the query already excludes dry-run ids, and this branch also
            # guarantees no adapter is ever asked about one. Counted, never read, never confirmed.
            if is_dryrun_provider(provider_id):
                counts["dryrun"] += 1
                continue
            counts["checked"] += 1
            if not provider_id or len(provider_id) > MAX_PROVIDER_ID_CHARS:
                _mark_unknown(
                    publication_id,
                    "publication carries no usable provider id; outcome not determined.",
                )
                counts["unknown"] += 1
                continue
            try:
                if provider_id.startswith("postiz:"):
                    try:
                        status = postiz.get_status(provider_id.removeprefix("postiz:"), candidate["updated_at"])
                    except postiz.PostizError as error:
                        raise publisher.PublishError(str(error)) from None
                else:
                    status = adapter.get_status(provider_id)
            except publisher.PublishError as error:
                if error.unknown:
                    # The provider says the read itself is ambiguous: never guess, never retry
                    # silently. A human reconciles 'unknown'.
                    _mark_unknown(publication_id, _describe(error))
                    counts["unknown"] += 1
                    log.warning(
                        "reconcile: publication %s readback unknown (%s)",
                        publication_id, _describe(error),
                    )
                else:
                    # Retryable transport error, or a permanent config error (missing token):
                    # the row is not lost, it just cannot be answered now. Leave it processing;
                    # reconcile_stale bounds how long that may last.
                    counts["retry_later"] += 1
                    log.debug(
                        "reconcile: publication %s readback deferred (%s)",
                        publication_id, _describe(error),
                    )
                continue
            except Exception as error:  # noqa: BLE001 - an adapter bug is an unknown outcome
                _mark_unknown(
                    publication_id,
                    f"provider status read raised {type(error).__name__}; outcome not determined.",
                )
                counts["unknown"] += 1
                log.error(
                    "reconcile: publication %s status read raised %s; set unknown",
                    publication_id, type(error).__name__,
                )
                continue
            outcome = _apply_status(publication_id, provider_id, status)
            if outcome is not None:
                counts[outcome] += 1

    # Dry-run bookkeeping is a separate, workspace-wide count. A failure here must not hide the
    # live readback results the sweep already produced.
    try:
        counts["dryrun"] = _count_dryrun()
    except Exception as error:  # noqa: BLE001 - never fail the live sweep on bookkeeping
        log.warning("reconcile: could not count dry-run publications (%s)", _describe(error))

    log.info(
        "reconcile: checked=%s confirmed=%s failed=%s unknown=%s dryrun=%s retry_later=%s",
        counts["checked"], counts["confirmed"], counts["failed"], counts["unknown"],
        counts["dryrun"], counts["retry_later"],
    )
    return counts


def reconcile_stale(limit: int = DEFAULT_LIMIT, hours: int = STALE_HOURS) -> int:
    """Turn publications stuck in ``processing`` for more than ``hours`` into ``unknown``.

    This is the bound that keeps a publication whose provider will never answer from hiding in
    flight forever: ``last_error`` becomes ``'no provider confirmation within <hours>h'`` and
    the row shows up in ``alert_summary`` / the report. Dry-run rows are excluded: their
    provider is a local simulation that deliberately never answers, so aging them into
    ``unknown`` would be a false alert and would erase them from the dry-run count.

    The batch is selected ``FOR UPDATE SKIP LOCKED`` so overlapping sweeps split the work, and
    the write re-checks ``state='processing'`` so a row confirmed in the meantime is untouched.
    Returns the number of rows changed (0..limit).
    """
    max_rows = _limit(limit)
    span = _hours(hours)
    if max_rows == 0:
        return 0

    cutoff = _cutoff(span)
    reason = STALE_ERROR_TEMPLATE.format(hours=span)
    changed = execute(
        WS, STALE_SQL, (WS, cutoff, DRYRUN_LIKE, max_rows, reason, WS)
    )
    changed = max(0, _int(changed))
    if changed:
        log.warning(
            "reconcile: %s publication(s) had no provider confirmation within %sh; set unknown",
            changed, span,
        )
    return changed


def alert_summary() -> dict:
    """Publication counts by state for the dashboard/report (workspace-scoped, real rows).

    Every state key is present (zero-filled). Beyond the six states, the dict carries the
    numbers an operator alerts on, computed with the same predicates the sweeps use:

    * ``total`` -- publications in this workspace;
    * ``processing_dryrun`` -- in-flight dry-run rehearsals (never confirmed, never staled);
    * ``processing_missing_provider`` -- corrupt in-flight rows with no provider id;
    * ``processing_stale`` -- live rows a :func:`reconcile_stale` pass would age into unknown;
    * ``oldest_processing_at`` -- ISO timestamp of the oldest in-flight row, or ``None``.
    """
    rows = query(
        WS, SUMMARY_SQL,
        (DRYRUN_LIKE, DRYRUN_LIKE, _cutoff(STALE_HOURS), WS),
    )
    row = rows[0] if rows else {}
    summary: dict = {state: _int(row.get(state)) for state in STATES}
    summary.update({
        "total": _int(row.get("total")),
        "processing_dryrun": _int(row.get("processing_dryrun")),
        "processing_missing_provider": _int(row.get("processing_missing_provider")),
        "processing_stale": _int(row.get("processing_stale")),
        "oldest_processing_at": _iso(row.get("oldest_processing_at")),
    })
    return summary


# --------------------------------------------------------------------------------------------
# Optional job wiring (explicit only: importing this module registers nothing)
# --------------------------------------------------------------------------------------------


def reconcile_job(payload: dict | None = None) -> dict:
    """Job handler for kind ``reconcile``: one pass, then re-arm itself 5 minutes out.

    Never raises: a failing sweep is logged and the next pass is still queued, so one bad sweep
    cannot break the chain (same reasoning as ``main.py``'s maintenance tick). The returned dict
    is for logs/tests; ``jobs.py`` ignores a handler's return value.
    """
    counts: dict = {}
    staled = 0
    try:
        counts = reconcile_processing()
    except Exception as error:  # noqa: BLE001 - the chain must survive a failed sweep
        log.error("reconcile: processing sweep failed (%s)", _describe(error))
    try:
        staled = reconcile_stale()
    except Exception as error:  # noqa: BLE001
        log.error("reconcile: stale sweep failed (%s)", _describe(error))

    next_run = _utcnow() + dt.timedelta(minutes=RECONCILE_INTERVAL_MINUTES)
    try:
        jobs.enqueue(RECONCILE_JOB_KIND, {}, run_after=next_run.isoformat())
    except Exception as error:  # noqa: BLE001 - leave the chain down rather than crash the worker
        log.error("reconcile: could not re-arm the next pass (%s)", _describe(error))
    return {"counts": counts, "stale": staled, "next_run": next_run.isoformat()}


def register_job() -> None:
    """Register the optional ``reconcile`` job handler (idempotent; call explicitly).

    Importing this module deliberately registers nothing. Call this once after ``jobs`` is
    imported, then enqueue the first pass with ``jobs.enqueue("reconcile", {})``; each run calls
    both sweeps and re-arms itself. The maintenance-tick wiring needs none of this.
    """
    jobs.register(RECONCILE_JOB_KIND, reconcile_job)


__all__ = [
    "reconcile_processing",
    "reconcile_stale",
    "alert_summary",
    "reconcile_job",
    "register_job",
    "is_dryrun_provider",
    "STATES",
    "DRYRUN_PREFIX",
    "DRYRUN_LIKE",
    "STALE_HOURS",
    "MAX_STALE_HOURS",
    "STALE_ERROR_TEMPLATE",
    "ERROR_CHARS",
    "MAX_LIMIT",
    "DEFAULT_LIMIT",
    "RECONCILE_JOB_KIND",
    "RECONCILE_INTERVAL_MINUTES",
]
