"""Postgres-backed job queue worker for CreatorOS Lite (week 1).

The ``jobs`` table *is* the queue: no Redis, no Celery, no Temporal. One daemon
thread polls every ``POLL_SECONDS``, claims exactly one row with
``FOR UPDATE SKIP LOCKED`` (so two containers may share the same database
without running a job twice), runs the handler under a watchdog, then writes the
outcome: ``done``, or a retry with exponential backoff and finally ``failed``.

Rules this module keeps:

* a handler exception, a watchdog timeout, or a database error never kills the
  worker thread - the loop logs and goes back to polling;
* no connection is held between statements: every statement goes through
  ``db.query`` / ``db.execute``, which open and close their own connection, so
  nothing is held while sleeping or while a handler runs;
* ``last_error`` is stored truncated to ``ERROR_CHARS`` (500) characters;
* payloads and connection strings are never logged (a payload may carry a
  token, a DSN carries a password).

Handlers must be idempotent: Python cannot kill a thread, so a handler that
overruns the 300 s watchdog keeps running in the background after the job has
already been marked failed and made eligible for retry.
"""

import json
import logging
import re
import threading
import time
from typing import Callable

from db import execute, query, WS

# Poll cadence of the single worker thread.
POLL_SECONDS = 2.0
# A handler gets this long before the watchdog records a timeout and retries.
HANDLER_TIMEOUT = 300.0
# Attempts that end a job for good (5th failure is terminal).
MAX_ATTEMPTS = 5
# Backoff cap, seconds (1 h).
BACKOFF_CAP_S = 3600
# Stored error text is truncated to this many characters.
ERROR_CHARS = 500

# One statement, no ';' inside, no DO $$ blocks: safe for any SQL splitter. The
# inner SELECT locks the row it picks and skips rows another worker already
# locked, so two containers cannot claim the same job.
CLAIM_SQL = """
UPDATE jobs
SET status = 'running', updated_at = now()
WHERE id = (
    SELECT id
    FROM jobs
    WHERE workspace_id = %s::uuid
      AND status = 'queued'
      AND run_after <= now()
    ORDER BY run_after, created_at
    LIMIT 1
    FOR UPDATE SKIP LOCKED
)
RETURNING id, workspace_id, kind, payload, attempts
"""

# Only a row we still hold as 'running' may be completed (guards against double
# writes from an overrun watchdog thread or an operator edit).
DONE_SQL = """
UPDATE jobs
SET status = 'done', last_error = NULL, updated_at = now()
WHERE id = %s::uuid AND workspace_id = %s::uuid AND status = 'running'
"""

# attempts is incremented in the same statement; run_after = now + backoff is
# ignored for terminal failures (status 'failed' is never claimed again).
FAIL_SQL = """
UPDATE jobs
SET attempts = attempts + 1,
    status = %s,
    run_after = now() + make_interval(secs => %s::double precision),
    last_error = %s,
    updated_at = now()
WHERE id = %s::uuid AND workspace_id = %s::uuid AND status = 'running'
"""

ENQUEUE_SQL = """
INSERT INTO jobs (workspace_id, kind, payload, status, run_after)
VALUES (%s::uuid, %s, %s::jsonb, 'queued', COALESCE(%s::timestamptz, now()))
RETURNING id
"""

# Self-contained logger: uvicorn configures the uvicorn.* loggers, not the app's,
# so a plain module logger would stay silent below WARNING in the container.
log = logging.getLogger("jobs")
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s jobs: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False

_HANDLERS: dict[str, Callable[[dict], None]] = {}
_REGISTRY_LOCK = threading.Lock()
_WORKER_LOCK = threading.Lock()
_WORKER: threading.Thread | None = None

# "scheme://user:password@host" -> "scheme://user:***@host" before anything is
# stored or logged, in case an exception text ever carries a DSN.
_CREDENTIALS = re.compile(r"(://[^:/@\s]+:)[^@\s]+@")


def _describe(error, limit: int = ERROR_CHARS) -> str:
    """Single-line, credential-scrubbed, truncated description of an error."""
    if isinstance(error, BaseException):
        try:
            text = f"{type(error).__name__}: {error}"
        except Exception:  # a broken __str__ must not break the worker
            text = type(error).__name__
    else:
        text = str(error)
    text = " ".join(text.split())  # collapse newlines: one log line, one stored value
    text = _CREDENTIALS.sub(r"\1***@", text)
    return text[:limit]


def _as_dict(raw) -> dict:
    """jsonb normally arrives as dict; be tolerant of a text/json-encoded one."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}
    return {}


def _backoff_seconds(attempts: int) -> int:
    """2^attempts minutes, capped at 1 h. 0 for a terminal failure."""
    if attempts >= MAX_ATTEMPTS:
        return 0
    return min(BACKOFF_CAP_S, 60 * (2 ** attempts))


def _handler(kind: str) -> Callable[[dict], None] | None:
    with _REGISTRY_LOCK:
        return _HANDLERS.get(kind)


def register(kind: str, fn: Callable[[dict], None]) -> None:
    """Bind ``kind`` to ``fn``. The handler receives the decoded payload dict and
    signals failure by raising."""
    if not isinstance(kind, str) or not kind.strip():
        raise ValueError("register: kind must be a non-empty string")
    if not callable(fn):
        raise TypeError("register: handler must be callable")
    with _REGISTRY_LOCK:
        _HANDLERS[kind] = fn


def enqueue(kind: str, payload: dict, run_after=None) -> str:
    """Queue one job and return its id. ``run_after`` (datetime or ISO string)
    delays the first attempt; None means "now"."""
    if not isinstance(kind, str) or not kind.strip():
        raise ValueError("enqueue: kind must be a non-empty string")
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise TypeError("enqueue: payload must be a dict")
    body = json.dumps(payload, separators=(",", ":"))  # fails loudly, never stored lossy
    rows = query(WS, ENQUEUE_SQL, (WS, kind, body, run_after))
    if not rows:
        raise RuntimeError("enqueue: insert returned no id")
    return str(rows[0]["id"])


def noop(payload: dict) -> None:
    """Registered by default so the worker can be smoke-tested end to end."""
    return None


def render(payload: dict) -> None:
    """Week 2 replaces this with the real render step; for now it only logs."""
    log.info("render: stub handler, nothing rendered yet (week 2)")


def publish(payload: dict) -> None:
    """Week 2 replaces this with the real publisher. Until then it fails loudly,
    which exercises the retry/backoff path instead of dropping jobs silently."""
    raise NotImplementedError("publish: real publisher lands in week 2")


register("noop", noop)
register("render", render)
register("publish", publish)


def _claim() -> dict | None:
    rows = query(WS, CLAIM_SQL, (WS,))
    return rows[0] if rows else None


def _record_done(row: dict, started: float) -> None:
    job_id, kind = str(row.get("id")), str(row.get("kind"))
    attempt, elapsed = int(row.get("attempts") or 0) + 1, time.monotonic() - started
    try:
        changed = execute(WS, DONE_SQL, (job_id, WS))
    except Exception as e:
        log.error("job %s done kind=%s attempt=%s in %.2fs but the DB write failed (%s)",
                  job_id, kind, attempt, elapsed, _describe(e, 200))
        return
    if changed:
        log.info("job %s done kind=%s attempt=%s in %.2fs", job_id, kind, attempt, elapsed)
    else:
        log.warning("job %s done kind=%s attempt=%s in %.2fs; row was no longer 'running'",
                    job_id, kind, attempt, elapsed)


def _record_failure(row: dict, error, started: float) -> None:
    job_id, kind = str(row.get("id")), str(row.get("kind"))
    attempt, elapsed = int(row.get("attempts") or 0) + 1, time.monotonic() - started
    reason = _describe(error)  # truncated to ERROR_CHARS (500), credentials scrubbed
    terminal = attempt >= MAX_ATTEMPTS
    delay = _backoff_seconds(attempt)
    try:
        changed = execute(WS, FAIL_SQL, ("failed" if terminal else "queued", delay, reason, job_id, WS))
    except Exception as e:
        log.error("job %s failed kind=%s attempt=%s but the DB write failed (%s); row stays 'running'",
                  job_id, kind, attempt, _describe(e, 200))
        return
    if not changed:
        log.warning("job %s failed kind=%s attempt=%s in %.2fs; row was no longer 'running'",
                    job_id, kind, attempt, elapsed)
        return
    if terminal:
        log.warning("job %s failed kind=%s attempt=%s/%s in %.2fs giving up err=%s",
                    job_id, kind, attempt, MAX_ATTEMPTS, elapsed, _describe(error, 200))
    else:
        log.warning("job %s failed kind=%s attempt=%s/%s in %.2fs retry_in=%ss err=%s",
                    job_id, kind, attempt, MAX_ATTEMPTS, elapsed, delay, _describe(error, 200))


def _run(row: dict) -> None:
    """Run one claimed job and record the outcome. Never raises: a job may not
    take the worker down with it."""
    kind = str(row.get("kind"))
    payload = _as_dict(row.get("payload"))
    fn = _handler(kind)
    started = time.monotonic()
    if fn is None:
        _record_failure(row, f"no handler registered for kind={kind!r}", started)
        return

    outcome: dict[str, BaseException] = {}

    def _call() -> None:
        try:
            fn(payload)
        except BaseException as e:  # noqa: BLE001 - a handler may raise anything
            outcome["error"] = e

    # Watchdog: a daemon thread we join with a timeout. Python cannot kill the
    # thread, so an overrunning handler is marked failed and retried while the
    # old call may still finish - hence: handlers must be idempotent.
    runner = threading.Thread(target=_call, name=f"job-{kind[:20]}", daemon=True)
    runner.start()
    runner.join(HANDLER_TIMEOUT)
    if runner.is_alive():
        _record_failure(row, f"timeout: handler exceeded {HANDLER_TIMEOUT:g}s", started)
    elif "error" in outcome:
        _record_failure(row, outcome["error"], started)
    else:
        _record_done(row, started)


def _loop() -> None:
    """Poll forever. DB errors and job errors are logged and slept off; no
    connection is open while sleeping."""
    while True:
        try:
            row = _claim()
            if row is not None:
                _run(row)
        except BaseException as e:  # noqa: BLE001 - the worker thread must not die
            log.error("worker: %s; retrying in %.1fs", _describe(e, 200), POLL_SECONDS)
            time.sleep(POLL_SECONDS)
            continue
        time.sleep(POLL_SECONDS)


def start_worker() -> threading.Thread:
    """Start the single worker thread (idempotent: a second call, e.g. from a
    reloaded app, returns the running thread instead of starting another)."""
    global _WORKER
    with _WORKER_LOCK:
        if _WORKER is not None and _WORKER.is_alive():
            return _WORKER
        worker = threading.Thread(target=_loop, name="jobs-worker", daemon=True)
        worker.start()
        _WORKER = worker
        log.info("worker started (poll=%.1fs handler_timeout=%.0fs max_attempts=%s)",
                 POLL_SECONDS, HANDLER_TIMEOUT, MAX_ATTEMPTS)
        return worker


__all__ = [
    "enqueue", "register", "start_worker",
    "noop", "render", "publish",
    "CLAIM_SQL", "DONE_SQL", "FAIL_SQL", "ENQUEUE_SQL",
    "POLL_SECONDS", "HANDLER_TIMEOUT", "MAX_ATTEMPTS", "BACKOFF_CAP_S", "ERROR_CHARS",
]
