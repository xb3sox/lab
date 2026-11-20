"""Beat grid for CreatorOS Lite -- cut and slide on the music, not on a guess.

Two verbs, only one of which needs a dependency:

* :func:`grid` is **pure arithmetic**: given a BPM (from ACE-Step's own tempo, a brief, or a
  human), it returns the even beat times of a track. No import, no GPU, no file read. This is
  what a render wants when it already knows the tempo.
* :func:`analyze` reads one existing audio file from ``MEDIA`` and detects the tempo and the
  beat onsets with **librosa**. ``librosa`` is *not* in the image yet (it needs numpy/scipy/
  numba), so the import is lazy and its absence raises :class:`BeatUnavailable` naming the
  package and the rebuild command. Nothing else in this module imports it, so the lane stays
  inert-but-honest until the image is rebuilt.

Everything is CPU and local: one 30 s mono decode at 22.05 kHz, no network, no API, no key.

Path rules (the caller passes a *name* under MEDIA, never a path): absolute paths, ``..``
segments, blank names and any suffix outside :data:`AUDIO_SUFFIXES` are refused; the resolved
file must stay inside the MEDIA root and be at most :data:`MAX_FILE_BYTES`.

Integration (``main.py``)::

    import beat as creator_beat
    creator_beat.grid(120, 30)              # -> [0.0, 0.5, 1.0, ...]
    creator_beat.analyze("music_ab12.flac")  # -> {"bpm": 92.3, "beats": [0.02, ...]}

``analyze`` raises, never guesses: an unreadable/oversized file is
:class:`BeatRequestError`, and a missing ``librosa`` is :class:`BeatUnavailable`.
"""
from __future__ import annotations

import importlib.util
import math
import os
import pathlib
import threading
from typing import Any

# --------------------------------------------------------------------------- constants
#: Media root env vars, in the order ``main.py``/compose use them.
MEDIA_DIR_ENV = "MEDIA_DIR"
MEDIA_ENV = "MEDIA"
DEFAULT_MEDIA_DIR = "/media"

#: Optional override of the decode sample rate (mono, 22.05 kHz is plenty for onsets).
SAMPLE_RATE_ENV = "BEAT_SAMPLE_RATE"
DEFAULT_SAMPLE_RATE = 22050
MIN_SAMPLE_RATE = 8000
MAX_SAMPLE_RATE = 48000

#: Analyse at most this many seconds (a beat grid past 15 min is not a cut list).
MAX_SECONDS = 900.0
#: Refuse to decode anything larger than this (bytes) -- libsndfile would rather not.
MAX_FILE_BYTES = 200 * 1024 * 1024

#: Suffixes librosa/soundfile are expected to decode here.
AUDIO_SUFFIXES: tuple[str, ...] = (
    ".wav", ".flac", ".mp3", ".ogg", ".oga", ".opus", ".m4a", ".aac", ".aiff", ".aif",
)

#: Beat times are rounded to this many decimals (millisecond-ish precision, short output).
PRECISION = 4
#: Hard cap on returned beats (one 15 min track at 200 BPM would be 3000 entries).
MAX_BEATS = 2048
#: BPM bounds: below 30 or above 300 is a detection failure, not a tempo.
MIN_BPM = 30.0
MAX_BPM = 300.0
#: The pip name the lane needs, and how to get it into the running image.
LIBRARY = "librosa"
REBUILD_HINT = (
    "add librosa to apps/content-factory/requirements.txt (already listed) and rebuild: "
    "docker compose --project-directory C:\\lab\\compose\\apps up -d --build content-factory"
)

#: One decode at a time per process. The dashboard can ask for any file under MEDIA, and a cold
#: 15-minute FLAC is the most expensive thing this lane can do on the CPU (shared with ComfyUI and
#: the render lane), so a second request waits instead of stacking a second decode.
ANALYZE_LOCK = threading.Semaphore(1)


# --------------------------------------------------------------------------- errors
class BeatError(Exception):
    """Base class for every beat-lane failure (typed, safe to catch at a route)."""


class BeatUnavailable(BeatError):
    """``librosa`` is not installed in this process (the one thing this lane may lack).

    ``library`` holds the pip name and the message names it plus the rebuild command, so an
    operator can act without reading this file.
    """

    def __init__(self, library: str = LIBRARY, hint: str = REBUILD_HINT):
        self.library = library
        self.hint = hint
        super().__init__(f"beat detection needs {library}, which this image does not have; {hint}")


class BeatRequestError(BeatError):
    """The file cannot be used (outside MEDIA, wrong suffix, too big, undecodable)."""


class BeatNotFound(BeatRequestError):
    """The named file is not present under MEDIA (a 404 at the route, not an upstream fault)."""


class BeatValueError(BeatError, ValueError):
    """An argument is invalid (BPM out of range, negative time, bad name)."""


# --------------------------------------------------------------------------- env / paths
def media_dir() -> pathlib.Path:
    """MEDIA root: ``MEDIA_DIR``, then ``MEDIA``, then /media (same order as stock.py)."""
    raw = os.environ.get(MEDIA_DIR_ENV) or os.environ.get(MEDIA_ENV) or DEFAULT_MEDIA_DIR
    return pathlib.Path(str(raw).strip() or DEFAULT_MEDIA_DIR)


def sample_rate() -> int:
    """Decode rate: ``BEAT_SAMPLE_RATE`` when it parses and is in range, else 22050."""
    raw = (os.environ.get(SAMPLE_RATE_ENV) or "").strip()
    if raw.isdigit():
        value = int(raw)
        if MIN_SAMPLE_RATE <= value <= MAX_SAMPLE_RATE:
            return value
    return DEFAULT_SAMPLE_RATE


def library_installed() -> bool:
    """True when ``librosa`` can be imported (cheap check: find the spec, do not import it)."""
    try:
        return importlib.util.find_spec(LIBRARY) is not None
    except (ImportError, ValueError):
        return False


def available() -> bool:
    """True when :func:`analyze` can run in this process."""
    return library_installed()


# --------------------------------------------------------------------------- validation
def _number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise BeatValueError(f"{what} must be a number, got {type(value).__name__}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise BeatValueError(f"{what} must be a number") from None
    if not math.isfinite(number):
        raise BeatValueError(f"{what} must be a finite number")
    return number


def _bpm(value: Any) -> float:
    number = _number(value, "bpm")
    if not MIN_BPM <= number <= MAX_BPM:
        raise BeatValueError(f"bpm must be between {MIN_BPM:g} and {MAX_BPM:g}, got {number:g}")
    return number


def _seconds(value: Any, what: str = "seconds") -> float:
    number = _number(value, what)
    if number < 0:
        raise BeatValueError(f"{what} must not be negative")
    if number > MAX_SECONDS:
        raise BeatValueError(f"{what} must not exceed {MAX_SECONDS:g} s")
    return number


def _beats_cap(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise BeatValueError("max_beats must be an integer")
    if value <= 0:
        raise BeatValueError("max_beats must be positive")
    return min(value, MAX_BEATS)


def _resolve_media(name: Any) -> pathlib.Path:
    """Resolve a MEDIA-relative file name, refusing anything that escapes the MEDIA root."""
    if not isinstance(name, str):
        raise BeatValueError("file must be a string name under MEDIA")
    text = name.strip()
    if not text:
        raise BeatValueError("file must not be blank")
    candidate = pathlib.PurePosixPath(text.replace("\\", "/"))
    if candidate.is_absolute() or pathlib.PureWindowsPath(text).is_absolute():
        raise BeatValueError("file must be relative to MEDIA, not an absolute path")
    if pathlib.PureWindowsPath(text).drive:
        # ``C:take.wav`` is drive-relative: not absolute, but not MEDIA-relative either.
        raise BeatValueError("file must not carry a drive letter")
    if any(part in ("..", "") for part in candidate.parts) or candidate.name in (".", ".."):
        raise BeatValueError("file must not contain '..' segments")
    if candidate.suffix.lower() not in AUDIO_SUFFIXES:
        accepted = ", ".join(AUDIO_SUFFIXES)
        raise BeatValueError(f"file suffix {candidate.suffix or '(none)'} is not audio; accepted: {accepted}")
    root = media_dir().resolve()
    path = (root / candidate.as_posix()).resolve()
    if root != path and root not in path.parents:
        raise BeatValueError("file resolves outside MEDIA")
    return path


def _check_file(path: pathlib.Path) -> int:
    """Size of an existing, readable, correctly-sized audio file; raises otherwise."""
    if not path.is_file():
        raise BeatNotFound(f"beat: {path.name} is not a file under MEDIA")
    try:
        size = path.stat().st_size
    except OSError as error:
        raise BeatRequestError(f"beat: cannot stat {path.name} ({type(error).__name__})") from None
    if size <= 0:
        raise BeatRequestError(f"beat: {path.name} is empty")
    if size > MAX_FILE_BYTES:
        raise BeatRequestError(
            f"beat: {path.name} is {size} bytes; the cap is {MAX_FILE_BYTES}"
        )
    return size


# --------------------------------------------------------------------------- pure math
def _round(value: float) -> float:
    return round(float(value), PRECISION)


def grid(bpm: Any, seconds: Any, offset: Any = 0.0, *, beats_per_bar: int = 4) -> dict:
    """Even beat grid for a known tempo -- no dependency, no file, no decode.

    Returns ``{bpm, seconds, offset, interval, beat_count, beats, bar_starts, bars}`` where
    ``beats`` are absolute times (``offset, offset + interval, ...``) strictly inside
    ``seconds`` and ``bar_starts`` marks every ``beats_per_bar``-th beat. A 60 s track at 120 BPM
    has 120 beats at 0.5 s intervals; the first beat is the offset.
    """
    tempo = _bpm(bpm)
    duration = _seconds(seconds)
    start = _seconds(offset, "offset")
    if isinstance(beats_per_bar, bool) or not isinstance(beats_per_bar, int):
        raise BeatValueError("beats_per_bar must be an integer")
    if not 1 <= beats_per_bar <= 16:
        raise BeatValueError("beats_per_bar must be between 1 and 16")
    interval = 60.0 / tempo
    beats: list[float] = []
    bars: list[float] = []
    position = start
    index = 0
    while position < duration:
        if index >= MAX_BEATS:
            break
        beats.append(_round(position))
        if index % beats_per_bar == 0:
            bars.append(_round(position))
        index += 1
        position = start + index * interval
    return {
        "bpm": _round(tempo),
        "seconds": _round(duration),
        "offset": _round(start),
        "interval": _round(interval),
        "beats_per_bar": beats_per_bar,
        "beat_count": len(beats),
        "beats": beats,
        "bars": len(bars),
        "bar_starts": bars,
        # True when the cap stopped the grid before the end of the requested span.
        "truncated": len(beats) >= MAX_BEATS and beats and beats[-1] + interval < duration,
    }


def bpm_from_beats(beats: list[float]) -> float:
    """Median inter-beat BPM for a list of absolute beat times (raises when too few)."""
    if not isinstance(beats, (list, tuple)) or len(beats) < 2:
        raise BeatValueError("at least two beat times are needed to measure a tempo")
    times = [_seconds(value, "beat time") for value in beats]
    gaps = sorted(b - a for a, b in zip(times, times[1:]) if b > a)
    if not gaps:
        raise BeatValueError("beat times are not increasing")
    middle = len(gaps) // 2
    median = gaps[middle] if len(gaps) % 2 else (gaps[middle - 1] + gaps[middle]) / 2.0
    if median <= 0:
        raise BeatValueError("beat times are not increasing")
    return _round(min(max(60.0 / median, MIN_BPM), MAX_BPM))


# --------------------------------------------------------------------------- detection
def _load_librosa() -> Any:
    """Import librosa on first use; a missing/broken install is BeatUnavailable, not a crash."""
    try:
        import librosa  # noqa: PLC0415 - deliberate lazy import (heavy, optional)
    except ImportError:
        raise BeatUnavailable() from None
    except Exception as error:  # noqa: BLE001 - a broken native dep is "not usable here"
        raise BeatUnavailable(
            LIBRARY, f"{LIBRARY} is installed but failed to import ({type(error).__name__}); "
                     f"{REBUILD_HINT}"
        ) from None
    return librosa


def _tempo_value(value: Any) -> float:
    """librosa returns a scalar tempo in some versions and a 1-element array in others."""
    if isinstance(value, (list, tuple)):
        value = value[0] if value else 0.0
    try:
        array_item = value.item()  # numpy scalar
    except AttributeError:
        array_item = value
    try:
        number = float(array_item)
    except (TypeError, ValueError):
        raise BeatRequestError("beat: tempo estimation returned no usable number") from None
    if not math.isfinite(number) or number <= 0:
        raise BeatRequestError("beat: tempo estimation returned no usable number")
    return number


def _frames(librosa: Any, value: Any) -> list[float]:
    """Frame indices -> float list (numpy array, list or scalar all accepted)."""
    try:
        items = list(value)
    except TypeError:
        items = [value]
    converted: list[float] = []
    for item in items:
        try:
            converted.append(float(item))
        except (TypeError, ValueError):
            raise BeatRequestError("beat: onset detection returned a non-numeric frame") from None
    return converted


def analyze(name: str, *, max_beats: int = MAX_BEATS) -> dict:
    """Detect tempo and beat onsets in one MEDIA audio file with librosa.

    Returns ``{file, bpm, beat_count, beats, duration, sample_rate}``; ``beats`` are absolute
    seconds from the start of the file, rounded to :data:`PRECISION`. Raises
    :class:`BeatUnavailable` without librosa, :class:`BeatValueError` for a bad name/argument
    and :class:`BeatRequestError` when the file is missing, oversized or undecodable.
    """
    cap = _beats_cap(max_beats)
    path = _resolve_media(name)
    _check_file(path)
    librosa = _load_librosa()
    rate = sample_rate()
    try:
        # No ``res_type``: the default ``soxr_hq`` is a declared librosa dependency, while
        # ``kaiser_fast``/``kaiser_best`` route through ``resampy``, which librosa does NOT
        # install -- that would make every 44.1 kHz file fail to decode.
        with ANALYZE_LOCK:
            samples, decoded_rate = librosa.load(
                str(path), sr=rate, mono=True, duration=MAX_SECONDS
            )
            tempo, frames = librosa.beat.beat_track(y=samples, sr=decoded_rate)
    except BeatError:
        raise
    except Exception as error:  # noqa: BLE001 - any decoder failure is a request failure
        raise BeatRequestError(
            f"beat: {path.name} could not be decoded ({type(error).__name__})"
        ) from None
    tempo_value = _tempo_value(tempo)
    if not MIN_BPM <= tempo_value <= MAX_BPM:
        raise BeatRequestError(
            f"beat: detected {tempo_value:g} BPM, outside {MIN_BPM:g}-{MAX_BPM:g}"
        )
    try:
        times = _frames(librosa, librosa.frames_to_time(frames, sr=decoded_rate))
    except BeatError:
        raise
    except Exception as error:  # noqa: BLE001
        raise BeatRequestError(f"beat: frame conversion failed ({type(error).__name__})") from None
    beats = [_round(value) for value in times if value >= 0][:cap]
    try:
        duration = float(len(samples)) / float(decoded_rate or rate)
    except (TypeError, ValueError, ZeroDivisionError):
        duration = 0.0
    return {
        "file": path.name,
        "bpm": _round(tempo_value),
        "beat_count": len(beats),
        "beats": beats,
        "duration": _round(duration),
        "sample_rate": int(decoded_rate or rate),
        "truncated": len(times) > cap,
    }


# --------------------------------------------------------------------------- status
def describe() -> dict[str, Any]:
    """Lane snapshot: availability, bounds and env *names* only (no values)."""
    return {
        "available": available(),
        "analyze_requires": LIBRARY,
        "install": REBUILD_HINT,
        "media_env": [MEDIA_DIR_ENV, MEDIA_ENV],
        "sample_rate": sample_rate(),
        "sample_rate_env": SAMPLE_RATE_ENV,
        "max_seconds": MAX_SECONDS,
        "max_file_bytes": MAX_FILE_BYTES,
        "max_beats": MAX_BEATS,
        "bpm_range": [MIN_BPM, MAX_BPM],
        "suffixes": list(AUDIO_SUFFIXES),
        "grid_dependency_free": True,
    }


__all__ = [
    "MEDIA_DIR_ENV",
    "SAMPLE_RATE_ENV",
    "AUDIO_SUFFIXES",
    "MAX_FILE_BYTES",
    "MAX_SECONDS",
    "MAX_BEATS",
    "MIN_BPM",
    "MAX_BPM",
    "LIBRARY",
    "ANALYZE_LOCK",
    "BeatError",
    "BeatUnavailable",
    "BeatRequestError",
    "BeatNotFound",
    "BeatValueError",
    "grid",
    "analyze",
    "bpm_from_beats",
    "available",
    "library_installed",
    "describe",
    "media_dir",
    "sample_rate",
]
