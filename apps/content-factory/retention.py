"""Media retention and orphan cleanup for CreatorOS Lite (round 8, module B).

``MEDIA`` (``/media`` in the container, ``D:\\lab-data\\media\\content-factory`` on the host) only
grows: every render, upscale, music track, stock import, lipsync/motion output and smoke test
leaves a file behind, and the nightly backup tars the whole directory. This module finds files no
database row mentions any more and deletes them -- *only* those, and only when the operator asks.

The safety rules, in the order they are enforced:

* **Every DB mention keeps the file.** A file is *referenced* when its name appears in
  ``asset.file``, anywhere in ``content_version.meta`` (every string value is parsed recursively
  and matched by basename, plus a filename-like token pass over the text), in any ``jobs.payload``
  JSON text, or in ``publication.external_url`` / ``publication.provider_id`` (basename only). It
  is a *conservative* check: a false "referenced" only costs disk, a false "orphan" destroys a
  user's asset. ``*.srt``/``*.vtt`` are kept while a same-stem video file exists or is referenced
  (the subtitle belongs to a render), even when no row names them.
* **A failed reference scan prunes nothing.** If any reference query fails -- or the reference
  corpus is too large to scan exhaustively -- :class:`ReferenceScanError` is raised instead of
  guessing; a file we cannot classify is never a candidate.
* **Protected patterns are never deleted.** ``.env``, key/certificate and SQLite/database files
  are listed as ``protected`` and skipped even when old. Symlinks and other non-regular files are
  skipped too: only regular files are ever ``unlink``-ed, and **directories are never removed**.
* **Dry-run is the default.** ``apply`` deletes nothing unless ``dry_run=False`` is passed
  explicitly; the environment default (``MEDIA_RETENTION_DRY_RUN=1``) also keeps the weekly
  ``cleanup`` job in report-only mode.
* **At most ``limit`` files per run** (clamped to :data:`MAX_LIMIT`), oldest first, so a misjudged
  run is bounded and visible.
* **No writes to the application tables.** Every statement in this module is a ``SELECT``; the
  only write anywhere is the queue row that re-arms the next weekly cleanup job
  (``jobs.enqueue``, and only from :func:`cleanup_job`).
* **No full paths in logs.** A deletion logs the file *name*, its size and its age; error text is
  credential-scrubbed and bounded.

Wiring is explicit (importing this module has no side effects beyond defining it):

1. ``plan`` for the dashboard/CLI, ``apply(days=..., dry_run=True)`` for a rehearsed pass;
2. or ``register()`` once, then enqueue one ``cleanup`` job; each run calls plan+apply with the
   environment defaults and re-arms itself :data:`CLEANUP_INTERVAL_DAYS` days out.

Environment (names only, never values): ``MEDIA_DIR`` (media root), ``MEDIA_RETENTION_DRY_RUN``
(``"1"`` default), ``MEDIA_RETENTION_DAYS`` (30), ``MEDIA_RETENTION_LIMIT`` (200).
"""

from __future__ import annotations

import datetime as dt
import fnmatch
import json
import logging
import os
import pathlib
import re
import stat
import time
import urllib.parse
from collections.abc import Mapping
from typing import Any

import jobs
from db import WS, query

# --------------------------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------------------------

#: Media root: ``MEDIA_DIR`` (what main.py/compose set), then ``MEDIA``, then /media.
MEDIA_DIR_ENV = "MEDIA_DIR"
MEDIA_ENV = "MEDIA"
DEFAULT_MEDIA_DIR = "/media"

#: Retain orphans younger than this many days (also ``MEDIA_RETENTION_DAYS``).
DEFAULT_DAYS = 30
MAX_DAYS = 3650
DAYS_ENV = "MEDIA_RETENTION_DAYS"
#: Default / maximum deletions in one ``apply`` run (also ``MEDIA_RETENTION_LIMIT``).
DEFAULT_LIMIT = 200
MAX_LIMIT = 500
LIMIT_ENV = "MEDIA_RETENTION_LIMIT"
#: ``apply`` refuses to delete anything unless the caller passes ``dry_run=False``.
DRY_RUN_ENV = "MEDIA_RETENTION_DRY_RUN"

#: Optional weekly job wiring (explicit ``register()`` / first ``enqueue`` only).
CLEANUP_JOB_KIND = "cleanup"
CLEANUP_INTERVAL_DAYS = 7

#: Entries that must never be auto-deleted, whatever their age (matched against the basename and
#: the MEDIA-relative path, case-insensitively). Secrets/config/state, not generated media.
PROTECTED_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.env",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.crt",
    "*.cer",
    "*.sqlite",
    "*.sqlite3",
    "*.db",
)
#: Subtitles are kept while a same-stem video exists (the render they belong to).
COMPANION_EXTENSIONS: tuple[str, ...] = (".srt", ".vtt")
VIDEO_EXTENSIONS: tuple[str, ...] = (".mp4", ".mov", ".webm", ".mkv", ".m4v")

#: Known smoke-test residue: deliberately NOT protected, just ordinary age-gated orphans once a
#: test run is old enough (reported in ``describe()`` so an operator recognises the names).
SMOKE_PATTERNS: tuple[str, ...] = ("tts-smoke*", "music-smoke*")

#: At most this many entries are listed in a report (counts stay exact; lists are bounded).
MAX_REPORTED = 500
#: Stop adding orphan details to ``plan()["orphans"]`` past this many (oldest first).
MAX_PLAN_ORPHANS = 500
#: Refuse to prune when the reference corpus is bigger than this (fail closed, never guess).
MAX_REFERENCE_TEXT_CHARS = 8_000_000
#: ... or when the filename-like token extraction yields more candidates than this (fail closed).
MAX_REFERENCE_TOKENS = 500_000
#: Bounded recursive walk of a JSON value; deeper values are not trusted as references.
MAX_JSON_DEPTH = 20
#: Stored/error text budget (same reasoning as jobs.py/reconcile.py).
ERROR_CHARS = 500

#: Filename-like token inside free text: e.g. ``renders/abc.mp4`` inside a note.
_FILENAME_TOKEN = re.compile(r"[a-z0-9][a-z0-9._/-]{0,300}\.[a-z0-9]{1,12}")

# Self-contained logger (uvicorn configures uvicorn.* only), same reasoning as jobs.py.
log = logging.getLogger("retention")
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s retention: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False

# credential-ish "scheme://user:password@" fragments are scrubbed before anything is logged.
_CREDENTIALS = re.compile(r"(://[^:/@\s]+:)[^@\s]+@")


# --------------------------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------------------------


class RetentionError(Exception):
    """Base class for every retention failure (safe to catch at a route or job boundary)."""


class ReferenceScanError(RetentionError):
    """The reference scan could not be completed, so nothing may be classified as an orphan.

    Raised when a reference query fails or when the reference corpus is too large to scan
    exhaustively. Failing closed is deliberate: a cleanup that cannot prove a file is unreferenced
    must not delete it.
    """


# --------------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------------


def _now() -> float:
    """Clock seam for file ages: tests replace this with a fixed epoch; production uses UTC."""
    return time.time()


def _utcnow() -> dt.datetime:
    """Clock seam for the next-run timestamp; production uses the real UTC clock."""
    return dt.datetime.now(dt.timezone.utc)


def _describe(error: BaseException | str) -> str:
    """Single-line, credential-scrubbed, truncated description safe for a log line."""
    if isinstance(error, BaseException):
        try:
            text = f"{type(error).__name__}: {error}"
        except Exception:  # noqa: BLE001 - a broken __str__ must not break the sweep
            text = type(error).__name__
    else:
        text = str(error)
    text = " ".join(text.split())
    text = _CREDENTIALS.sub(r"\1***@", text)
    return text[:ERROR_CHARS]


def _iso_now() -> str:
    return _utcnow().isoformat()


def media_dir() -> pathlib.Path:
    """Configured MEDIA root (``MEDIA_DIR``, then ``MEDIA``, then /media); never validated."""
    raw = os.environ.get(MEDIA_DIR_ENV) or os.environ.get(MEDIA_ENV) or DEFAULT_MEDIA_DIR
    return pathlib.Path(str(raw).strip() or DEFAULT_MEDIA_DIR)


def _int_in_range(value: Any, name: str, low: int, high: int) -> int:
    """Validate an integer argument in ``[low, high]``; bools are rejected (True is not 1)."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    elif isinstance(value, int):
        number = value
    else:
        raise ValueError(f"{name} must be an integer")
    if number < low:
        raise ValueError(f"{name} must be >= {low}")
    return min(number, high)


def _days_value(value: Any) -> int:
    """Validate ``days``: integer >= 0, clamped to :data:`MAX_DAYS`."""
    return _int_in_range(value, "days", 0, MAX_DAYS)


def _limit_value(value: Any) -> int:
    """Validate ``limit``: integer >= 0, clamped to :data:`MAX_LIMIT`."""
    return _int_in_range(value, "limit", 0, MAX_LIMIT)


def _bool_value(value: Any, name: str = "dry_run") -> bool:
    """Strict boolean parsing; an unrecognised string is an error, not a silent ``True``."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name} must be a boolean")


def _env_days() -> int:
    """``MEDIA_RETENTION_DAYS`` (default :data:`DEFAULT_DAYS`); a bad value uses the default."""
    try:
        return _days_value((os.environ.get(DAYS_ENV) or "").strip() or DEFAULT_DAYS)
    except ValueError:
        return DEFAULT_DAYS


def _env_limit() -> int:
    """``MEDIA_RETENTION_LIMIT`` (default :data:`DEFAULT_LIMIT`); bad values use the default."""
    try:
        return _limit_value((os.environ.get(LIMIT_ENV) or "").strip() or DEFAULT_LIMIT)
    except ValueError:
        return DEFAULT_LIMIT


def _env_dry_run() -> bool:
    """``MEDIA_RETENTION_DRY_RUN``; unset or unrecognised means **dry-run** (fail safe)."""
    raw = (os.environ.get(DRY_RUN_ENV) or "").strip().lower()
    if not raw:
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return True


def _resolve_root(root: str | os.PathLike[str] | None = None) -> pathlib.Path:
    """Resolve and validate the media root; raise ``ValueError`` when it is not a directory."""
    raw = str(root).strip() if root is not None else str(media_dir()).strip()
    if not raw:
        raise ValueError("media root is not configured (MEDIA_DIR is empty)")
    candidate = pathlib.Path(raw).expanduser()
    if not candidate.is_absolute():
        raise ValueError("media root must be an absolute path")
    try:
        resolved = candidate.resolve(strict=False)
    except OSError:
        raise ValueError("media root cannot be resolved") from None
    if not resolved.exists():
        raise ValueError("media root does not exist")
    if not resolved.is_dir():
        raise ValueError("media root is not a directory")
    if resolved.parent == resolved:
        raise ValueError("refusing to scan a filesystem root")
    return resolved


def _relative(root: pathlib.Path, path: pathlib.Path) -> str:
    """MEDIA-relative POSIX path of ``path`` (never an absolute path in a report)."""
    try:
        return path.relative_to(root).as_posix()
    except (TypeError, ValueError):
        try:
            return pathlib.Path(str(path)).name or "<unknown>"
        except Exception:  # noqa: BLE001 - never fail a scan on an exotic path object
            return "<unknown>"


def _basename(value: Any) -> str:
    """Last path segment of a string (backslashes accepted), without trailing slashes."""
    text = str(value or "").strip().replace("\\", "/").rstrip("/")
    if not text:
        return ""
    return text.rsplit("/", 1)[-1].strip()


# --------------------------------------------------------------------------------------------
# Reference collection (the safety core)
# --------------------------------------------------------------------------------------------


class _References:
    """Conservative set of file names some database row still mentions.

    ``names`` holds normalised basenames, ``rels`` normalised MEDIA-relative paths. Every string
    value of ``content_version.meta`` / ``jobs.payload`` is collected both *exactly* (its basename
    and, when it looks like a path, its relative form) and as a filename-like token inside the
    text, so a reference embedded in a sentence still protects the file.
    """

    __slots__ = ("names", "rels", "texts", "chars", "tokens")

    def __init__(self) -> None:
        self.names: set[str] = set()
        self.rels: set[str] = set()
        self.texts: list[str] = []
        self.chars = 0
        self.tokens = 0

    # -- adding ---------------------------------------------------------------------------
    def add_path_string(self, value: Any) -> None:
        """Treat ``value`` as a path-like string: record its basename and relative variants."""
        if not isinstance(value, str):
            return
        text = value.strip()
        if not text:
            return
        normal = text.replace("\\", "/")
        if "://" in normal:
            try:
                normal = urllib.parse.urlsplit(normal).path or normal
            except ValueError:
                pass
        base = _basename(normal)
        if not base:
            return
        self.names.add(base.lower())
        rel = normal
        while rel.startswith("./"):
            rel = rel[2:]
        rel = rel.lstrip("/")
        if "/" in rel:
            rel_lower = rel.lower()
            self.rels.add(rel_lower)
            if rel_lower.startswith("media/"):
                self.rels.add(rel_lower[len("media/"):])

    def add_text(self, value: str) -> None:
        """Keep a string value for the token pass, bounded; too much text fails closed."""
        lowered = " ".join(value.split()).lower()
        if not lowered:
            return
        if self.chars + len(lowered) > MAX_REFERENCE_TEXT_CHARS:
            raise ReferenceScanError(
                "reference corpus is too large to scan exhaustively; refusing to classify files"
            )
        self.chars += len(lowered)
        self.texts.append(lowered)

    def add_value(self, value: Any, depth: int = 0) -> None:
        """Walk a decoded JSON value and collect every string it contains."""
        if depth > MAX_JSON_DEPTH:
            return
        if isinstance(value, Mapping):
            for item in value.values():
                self.add_value(item, depth + 1)
        elif isinstance(value, (list, tuple)):
            for item in value:
                self.add_value(item, depth + 1)
        elif isinstance(value, str):
            self.add_path_string(value)
            self.add_text(value)
        # numbers/booleans are not references

    def finalize(self) -> None:
        """Extract filename-like tokens from every collected text (one pass, bounded)."""
        if not self.texts:
            return
        blob = "\n".join(self.texts)
        for match in _FILENAME_TOKEN.finditer(blob):
            self.tokens += 1
            if self.tokens > MAX_REFERENCE_TOKENS:
                raise ReferenceScanError(
                    "reference corpus has too many filename-like tokens to scan; "
                    "refusing to classify files"
                )
            self.add_path_string(match.group(0))

    # -- querying -------------------------------------------------------------------------
    def matches(self, relative: str, basename: str) -> bool:
        """True when any DB row mentions this file (basename or relative path)."""
        base = str(basename or "").lower()
        if base and base in self.names:
            return True
        rel = str(relative or "").strip().lower()
        return bool(rel) and rel in self.rels


#: Read-only SQL. ``asset`` is the legacy table created by main.py and has no ``workspace_id``
#: column (see db.py/provenance.py), so it cannot be tenant-filtered; every other statement is
#: workspace-scoped. Nothing here writes.
SELECT_ASSET_FILES_SQL = """
SELECT id, file
FROM asset
WHERE file IS NOT NULL AND file <> ''
"""

SELECT_CONTENT_META_SQL = """
SELECT id, meta::text AS meta_text
FROM content_version
WHERE workspace_id = %s::uuid
  AND meta IS NOT NULL
"""

SELECT_JOB_PAYLOADS_SQL = """
SELECT id, payload::text AS payload_text
FROM jobs
WHERE workspace_id = %s::uuid
"""

SELECT_PUBLICATION_REFS_SQL = """
SELECT id, provider_id, external_url
FROM publication
WHERE workspace_id = %s::uuid
"""


def _row_value(row: Any, key: str) -> Any:
    """Read one column from a dict row (db.query) or a tuple row (defensive)."""
    if isinstance(row, Mapping):
        return row.get(key)
    try:
        return row[0]
    except (TypeError, IndexError):
        return None


def _decode_json(text: Any, what: str) -> Any:
    """Decode a ``jsonb::text`` column; anything unparsable fails the whole reference scan."""
    if isinstance(text, (dict, list)):
        return text
    if isinstance(text, (bytes, bytearray)):
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError:
            raise ReferenceScanError(f"{what} is not valid UTF-8; refusing to classify files") from None
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        raise ReferenceScanError(f"{what} is not valid JSON; refusing to classify files") from None


def _load_references() -> _References:
    """Collect every DB reference to a media file; raise :class:`ReferenceScanError` on failure."""
    refs = _References()
    try:
        asset_rows = query(WS, SELECT_ASSET_FILES_SQL)
        content_rows = query(WS, SELECT_CONTENT_META_SQL, (WS,))
        job_rows = query(WS, SELECT_JOB_PAYLOADS_SQL, (WS,))
        publication_rows = query(WS, SELECT_PUBLICATION_REFS_SQL, (WS,))
    except ReferenceScanError:
        raise
    except Exception as error:  # noqa: BLE001 - any DB failure means "cannot prove orphan"
        raise ReferenceScanError(
            "cannot read media references from the database "
            f"({type(error).__name__}); refusing to classify files"
        ) from None

    for row in asset_rows or ():
        refs.add_path_string(_row_value(row, "file"))
    for row in content_rows or ():
        value = _decode_json(_row_value(row, "meta_text"), "content_version.meta")
        refs.add_value(value)
    for row in job_rows or ():
        value = _decode_json(_row_value(row, "payload_text"), "jobs.payload")
        refs.add_value(value)
    for row in publication_rows or ():
        refs.add_path_string(_row_value(row, "provider_id"))
        url = _row_value(row, "external_url")
        refs.add_path_string(url)
        if isinstance(url, str) and "://" in url:
            try:
                path = urllib.parse.urlsplit(url.strip()).path
            except ValueError:
                path = ""
            if path:
                refs.add_path_string(urllib.parse.unquote(path))
    refs.finalize()
    return refs


# --------------------------------------------------------------------------------------------
# File scanning
# --------------------------------------------------------------------------------------------


def _collect_files(root: pathlib.Path) -> tuple[list[pathlib.Path], list[dict]]:
    """Every file under ``root`` (directories are never descended through symlinks)."""
    files: list[pathlib.Path] = []
    unreadable: list[dict] = []

    def _on_error(error: OSError) -> None:
        target = getattr(error, "filename", None) or ""
        unreadable.append(
            {"file": _relative(root, pathlib.Path(str(target))) if target else "<unknown>",
             "error": type(error).__name__}
        )

    for dirpath, dirnames, filenames in os.walk(
        root, topdown=True, onerror=_on_error, followlinks=False
    ):
        dirnames.sort()  # deterministic order
        for name in sorted(filenames):
            files.append(pathlib.Path(dirpath) / name)
    return files, unreadable


def _protected_reason(relative: str, basename: str) -> str | None:
    """Why a file must never be deleted, or ``None`` when it is normal media."""
    lowered = str(basename or "").lower()
    rel_lower = str(relative or "").lower()
    for pattern in PROTECTED_PATTERNS:
        if fnmatch.fnmatchcase(lowered, pattern):
            return f"protected pattern {pattern}"
        if rel_lower and fnmatch.fnmatchcase(rel_lower, pattern):
            return f"protected pattern {pattern}"
    return None


def _companion_video_exists(root: pathlib.Path, path: pathlib.Path, relative: str,
                            refs: _References) -> bool:
    """True when a subtitle file's render (same stem, video extension) is present or referenced."""
    suffix = path.suffix.lower()
    if suffix not in COMPANION_EXTENSIONS:
        return False
    for video_ext in VIDEO_EXTENSIONS:
        sibling = path.with_suffix(video_ext)
        sibling_rel = pathlib.PurePosixPath(relative).with_suffix(video_ext).as_posix()
        if refs.matches(sibling_rel, sibling.name):
            return True
        try:
            if sibling.is_file():
                return True
        except OSError:
            continue
    return False


def _is_smoke_name(basename: str) -> bool:
    """Known test residue (deletable like any orphan once old enough -- never protected)."""
    lowered = str(basename or "").lower()
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in SMOKE_PATTERNS)


def _scan(days: int, root: str | os.PathLike[str] | None = None
          ) -> tuple[dict, list[dict], _References, pathlib.Path]:
    """Classify every regular file under MEDIA.

    Returns ``(report, eligible, refs, root_path)``: ``report`` is the public ``plan()`` shape,
    ``eligible`` is the uncapped, oldest-first deletion candidate list (internal ``_path`` key
    included) and ``refs`` is the reference set used (re-used by ``apply`` before deleting).
    """
    day_value = _days_value(days)
    root_path = _resolve_root(root)
    refs = _load_references()
    files, unreadable = _collect_files(root_path)
    now = _now()
    threshold_seconds = float(day_value) * 86400.0

    scanned = 0
    referenced = 0
    keep_recent = 0
    protected: list[dict] = []
    eligible: list[dict] = []

    for path in files:
        relative = _relative(root_path, path)
        try:
            info = os.lstat(path)
        except OSError as error:
            unreadable.append({"file": relative, "error": type(error).__name__})
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            # A symlink/device/socket is never deleted: we cannot prove where it points.
            protected.append({"file": relative, "reason": "symlink or non-regular file"})
            continue
        scanned += 1
        basename = path.name
        if refs.matches(relative, basename) or _companion_video_exists(
            root_path, path, relative, refs
        ):
            referenced += 1
            continue
        reason = _protected_reason(relative, basename)
        if reason:
            protected.append({"file": relative, "reason": reason})
            continue
        age_seconds = max(0.0, now - float(info.st_mtime))
        if age_seconds > threshold_seconds:
            eligible.append(
                {
                    "file": relative,
                    "size": int(info.st_size),
                    "age_days": round(age_seconds / 86400.0, 2),
                    "mtime_ns": int(info.st_mtime_ns),
                    "_path": path,
                }
            )
        else:
            keep_recent += 1

    eligible.sort(key=lambda item: (-item["age_days"], item["file"]))
    report = {
        "root": str(root_path),
        "days": day_value,
        "scanned": scanned,
        "referenced": referenced,
        "orphan_older_than": len(eligible),
        "orphan_reclaimable_bytes": sum(int(item["size"]) for item in eligible),
        "keep_recent": keep_recent,
        "protected": protected[:MAX_REPORTED],
        "protected_count": len(protected),
        "unreadable": unreadable[:MAX_REPORTED],
        "unreadable_count": len(unreadable),
        "orphans": [_public_item(item) for item in eligible[:MAX_PLAN_ORPHANS]],
        "orphans_truncated": len(eligible) > MAX_PLAN_ORPHANS,
        "smoke_candidates": sum(1 for item in eligible if _is_smoke_name(pathlib.PurePosixPath(item["file"]).name)),
        "generated_at": _iso_now(),
    }
    return report, eligible, refs, root_path


def _public_item(item: Mapping[str, Any]) -> dict:
    """The report shape of one candidate (no internal path object)."""
    return {"file": item["file"], "size": int(item["size"]), "age_days": item["age_days"]}


# --------------------------------------------------------------------------------------------
# Public API: plan / apply / describe
# --------------------------------------------------------------------------------------------


def plan(days: int = DEFAULT_DAYS, root: str | None = None) -> dict:
    """Scan MEDIA and classify files **without changing anything**.

    Returns ``{"scanned", "referenced", "orphan_older_than", "orphan_reclaimable_bytes",
    "keep_recent", "protected", "orphans", ...}``:

    * ``scanned`` -- regular files examined;
    * ``referenced`` -- files a database row still mentions (plus subtitle companions), kept;
    * ``orphan_older_than`` -- unreferenced, unprotected files older than ``days`` (deletable);
    * ``orphan_reclaimable_bytes`` -- bytes those candidates occupy;
    * ``keep_recent`` -- unreferenced files younger than ``days`` (left alone this run);
    * ``protected`` -- ``[{"file", "reason"}]`` never deletable (secrets/config/symlinks);
    * ``orphans`` -- ``[{"file", "size", "age_days"}]`` oldest first, capped at 500;
    * ``unreadable`` -- entries that could not be inspected; reported, never removed.

    Raises ``ValueError`` when the root is not an existing absolute directory and
    :class:`ReferenceScanError` when the DB references cannot be read (fail closed).
    """
    report, _eligible, _refs, _root = _scan(days, root)
    return report


def apply(days: int = DEFAULT_DAYS, dry_run: bool = True, limit: int = DEFAULT_LIMIT,
          root: str | None = None) -> dict:
    """Delete at most ``limit`` orphan files older than ``days`` -- only when asked to.

    ``dry_run=True`` (the default, and the environment default) changes nothing and reports what
    would happen. With ``dry_run=False`` each candidate is re-checked immediately before it is
    unlinked: still a regular non-symlink file, unchanged size/mtime since the scan, still
    unreferenced (the reference set is reloaded once more before the loop) and not protected.
    Directories are never removed. Returns ``{"deleted", "freed_bytes", "skipped", ...}`` and logs
    one line per deleted file (name, size, age -- never the full path).
    """
    day_value = _days_value(days)
    dry = _bool_value(dry_run)
    max_deletes = _limit_value(limit)

    report, eligible, refs, root_path = _scan(day_value, root)
    deferred = max(0, len(eligible) - max_deletes)
    candidates = eligible[:max_deletes]
    result: dict[str, Any] = {
        "dry_run": dry,
        "root": str(root_path),
        "days": day_value,
        "limit": max_deletes,
        "scanned": report["scanned"],
        "referenced": report["referenced"],
        "protected_count": report["protected_count"],
        "eligible": len(eligible),
        "deferred": deferred,
        "deleted": 0,
        "freed_bytes": 0,
        "skipped": len(eligible),
        "errors": [],
        "candidates": [_public_item(item) for item in candidates[:MAX_PLAN_ORPHANS]],
        "generated_at": _iso_now(),
    }
    if dry:
        # Report-only: nothing is touched, every eligible candidate is "skipped" by design.
        result["would_delete"] = len(candidates)
        result["would_free_bytes"] = sum(int(item["size"]) for item in candidates)
        log.info(
            "retention: dry-run days=%s eligible=%s would_delete=%s would_free=%s bytes "
            "deferred=%s (nothing deleted)",
            day_value, len(eligible), result["would_delete"], result["would_free_bytes"],
            deferred,
        )
        return result

    if max_deletes == 0:
        log.info("retention: limit=0 days=%s; nothing deleted (%s eligible)", day_value, len(eligible))
        return result

    # Reload the references immediately before deleting: rows written since the scan (a re-attach)
    # must keep their files. Combined with the mtime/size re-check this closes the practical race.
    fresh_refs = _load_references()
    deleted = freed = skipped = 0
    for item in candidates:
        path: pathlib.Path = item["_path"]
        relative = str(item["file"])
        basename = path.name
        try:
            info = os.lstat(path)
        except OSError as error:
            skipped += 1
            result["errors"].append({"file": relative, "error": type(error).__name__})
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            skipped += 1
            continue
        if int(info.st_size) != int(item["size"]) or int(info.st_mtime_ns) != int(item["mtime_ns"]):
            # Changed while scanning: it is being written or was replaced. Never delete it.
            skipped += 1
            log.debug("retention: skipped %s (changed during scan)", basename)
            continue
        if fresh_refs.matches(relative, basename) or _companion_video_exists(
            root_path, path, relative, fresh_refs
        ):
            skipped += 1
            log.debug("retention: skipped %s (referenced by a database row)", basename)
            continue
        if _protected_reason(relative, basename):
            skipped += 1
            log.debug("retention: skipped %s (protected pattern)", basename)
            continue
        try:
            path.unlink()
        except OSError as error:
            skipped += 1
            result["errors"].append({"file": relative, "error": type(error).__name__})
            log.warning("retention: could not delete %s (%s)", basename, type(error).__name__)
            continue
        deleted += 1
        freed += int(item["size"])
        log.info(
            "retention: deleted %s (%s bytes, %s days old)",
            basename, int(item["size"]), item["age_days"],
        )

    skipped += deferred
    result.update(
        {
            "deleted": deleted,
            "freed_bytes": freed,
            "skipped": skipped,
        }
    )
    log.info(
        "retention: apply days=%s deleted=%s freed=%s bytes skipped=%s deferred=%s",
        day_value, deleted, freed, skipped, deferred,
    )
    return result


def describe() -> dict:
    """Configuration snapshot for the dashboard/provider registry (no file is touched).

    ``root`` is the configured MEDIA path (may not exist on a dev host), ``days_default`` /
    ``dry_run_default`` / ``limit_default`` are the environment values, and ``notes`` explains the
    safety rules to an operator.
    """
    return {
        "module": "retention",
        "root": str(media_dir()),
        "days_default": _env_days(),
        "dry_run_default": _env_dry_run(),
        "limit_default": _env_limit(),
        "protected_patterns": list(PROTECTED_PATTERNS),
        "companion_rule": "*.srt/*.vtt are kept while a same-stem video file exists or is referenced",
        "smoke_patterns": list(SMOKE_PATTERNS),
        "env": {
            "media_dir": MEDIA_DIR_ENV,
            "dry_run": DRY_RUN_ENV,
            "days": DAYS_ENV,
            "limit": LIMIT_ENV,
        },
        "cleanup_job_kind": CLEANUP_JOB_KIND,
        "cleanup_interval_days": CLEANUP_INTERVAL_DAYS,
        "max_limit": MAX_LIMIT,
        "max_plan_orphans": MAX_PLAN_ORPHANS,
        "notes": (
            "Dry-run is the default (MEDIA_RETENTION_DRY_RUN=1). A file is only deleted when no "
            "asset.content_version.meta/jobs.payload/publication row mentions its name, it is not "
            "a .env/key/db file, it is older than the retention window and the per-run limit is "
            "not exhausted. Directories are never deleted; a failed reference scan deletes nothing."
        ),
    }


# --------------------------------------------------------------------------------------------
# Optional job wiring (explicit only: importing this module registers nothing)
# --------------------------------------------------------------------------------------------


def cleanup_job(payload: dict | None = None) -> dict:
    """Job handler for kind ``cleanup``: one plan+apply pass, then re-arm itself 7 days out.

    Uses the environment defaults unless the payload overrides ``days`` / ``dry_run`` / ``limit``
    (``{"reason": ..., "days": 30, "dry_run": false, "limit": 100}``). Never raises: a failed pass
    is logged and the next weekly pass is still queued, so one bad run cannot break the chain
    (same reasoning as ``reconcile.reconcile_job``). Returns a summary for logs/tests; ``jobs.py``
    ignores a handler's return value.
    """
    data = payload if isinstance(payload, dict) else {}
    try:
        days = (
            _days_value(data["days"]) if data.get("days") is not None else _env_days()
        )
        dry = (
            _bool_value(data["dry_run"]) if "dry_run" in data else _env_dry_run()
        )
        limit = (
            _limit_value(data["limit"]) if data.get("limit") is not None else _env_limit()
        )
    except (KeyError, ValueError) as error:
        log.error(
            "retention: unusable cleanup payload (%s); using the environment defaults",
            _describe(error),
        )
        days, dry, limit = _env_days(), _env_dry_run(), _env_limit()

    result: dict = {}
    try:
        result = apply(days=days, dry_run=dry, limit=limit)
    except Exception as error:  # noqa: BLE001 - the chain must survive a failed sweep
        log.error("retention: cleanup pass failed (%s)", _describe(error))

    next_run = _utcnow() + dt.timedelta(days=CLEANUP_INTERVAL_DAYS)
    try:
        jobs.enqueue(CLEANUP_JOB_KIND, {}, run_after=next_run.isoformat())
    except Exception as error:  # noqa: BLE001 - leave the chain down rather than crash the worker
        log.error("retention: could not re-arm the weekly cleanup (%s)", _describe(error))

    summary = {
        "days": days,
        "dry_run": dry,
        "limit": limit,
        "deleted": int(result.get("deleted") or 0),
        "freed_bytes": int(result.get("freed_bytes") or 0),
        "skipped": int(result.get("skipped") or 0),
        "next_run": next_run.isoformat(),
    }
    log.info(
        "retention: cleanup dry_run=%s days=%s deleted=%s freed=%s bytes next_run=%s",
        summary["dry_run"], days, summary["deleted"], summary["freed_bytes"],
        summary["next_run"],
    )
    return summary


def register() -> None:
    """Register the optional ``cleanup`` job handler (idempotent; call explicitly).

    Importing this module deliberately registers nothing. Call this once after ``jobs`` is
    imported, then enqueue the first pass with ``jobs.enqueue("cleanup", {})``; each run calls
    plan+apply with the environment defaults and re-arms itself. The dashboard/route wiring
    needs none of this.
    """
    jobs.register(CLEANUP_JOB_KIND, cleanup_job)


__all__ = [
    "plan",
    "apply",
    "describe",
    "cleanup_job",
    "register",
    "media_dir",
    "RetentionError",
    "ReferenceScanError",
    "MEDIA_DIR_ENV",
    "MEDIA_ENV",
    "DEFAULT_MEDIA_DIR",
    "DEFAULT_DAYS",
    "MAX_DAYS",
    "DAYS_ENV",
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "LIMIT_ENV",
    "DRY_RUN_ENV",
    "PROTECTED_PATTERNS",
    "COMPANION_EXTENSIONS",
    "VIDEO_EXTENSIONS",
    "SMOKE_PATTERNS",
    "CLEANUP_JOB_KIND",
    "CLEANUP_INTERVAL_DAYS",
    "MAX_PLAN_ORPHANS",
    "MAX_REPORTED",
    "MAX_REFERENCE_TEXT_CHARS",
    "MAX_REFERENCE_TOKENS",
    "SELECT_ASSET_FILES_SQL",
    "SELECT_CONTENT_META_SQL",
    "SELECT_JOB_PAYLOADS_SQL",
    "SELECT_PUBLICATION_REFS_SQL",
]
