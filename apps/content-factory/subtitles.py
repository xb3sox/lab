"""Burned-in subtitles for CreatorOS Lite, from the local Whisper ASR lane.

The render job already writes the voiceover WAV (``MEDIA/renders/<id>.wav``) before it calls
ffmpeg. This module turns that same file into a cleaned SRT with the local whisper.cpp server
and a libass filter fragment that ffmpeg burns into the vertical short -- no second TTS call,
no paid ASR API, no new dependency (multipart is built with ``urllib`` only).

Service (verified from ``content-factory``)::

    POST ${WHISPER_URL}/v1/audio/transcriptions
    multipart: file=<audio>, response_format=srt, language=<hint, optional>
    -> 200 text/plain (application/x-subrip) body: the SRT cues

``WHISPER_URL`` defaults to ``http://whisper-asr:9000`` (compose sets it explicitly). Setting
it to an empty string is the one way to disable the lane: that raises
:class:`SubtitlesUnavailable` with the env *name* (never a value), so a render can degrade to
an unsubtitled MP4 instead of failing.

What the module guarantees
--------------------------
* **Cleaned SRT only.** Whisper output is re-parsed rather than trusted: cues are renumbered,
  CRLF is normalised, empty/zero-duration/overlapping cues are dropped or clamped, HTML-ish
  tags and bidi/zero-width control characters are stripped, and every cue is wrapped to at
  most :data:`MAX_LINE_CHARS` characters per line and :data:`MAX_LINES` lines. A cue longer
  than :data:`MAX_CUE_CHARS` is split at word boundaries with the original cue interval divided
  proportionally by word count; the whole transcript is capped at :data:`MAX_CUES` cues and
  :data:`MAX_TEXT_CHARS` characters of text.
* **Anchored, quoted filter path.** :func:`subtitles_filter` renders
  ``subtitles='<escaped absolute path>':force_style='...'`` for use inside ``-filter_complex``.
  The path is quoted (spaces/commas are safe) and ``:`` is escaped for the option parser --
  measured against ffmpeg 7.1.5 in the image; an apostrophe or control character in a path is
  refused (no correct escaping exists for those inside the single-quoted form). The style is
  tuned for the default libass 384x288 script area (see :data:`FONT_SIZE`): 2 bottom lines of
  ~45 px, not the 4 mid-frame lines a naive ``FontSize=18`` produces on 1080x1920.
* **Atomic files.** :func:`write_srt` writes ``MEDIA/renders/<content_version_id>.srt`` via a
  ``.part`` sibling and ``os.replace``; the render never sees a half-written SRT.
* **Fail closed, never fail the job.** Every network/HTTP/shape failure is a typed
  :class:`SubtitlesError` subclass; the render integration catches them and records
  ``meta.render_meta.subtitles = {"error": ...}`` while producing the unsubtitled MP4.

Rendering integration (``render.py`` -- the subtitles flag defaults to ON)::

    info = subtitles.transcribe(audio_path)              # dict: srt/segments/chars/language
    srt_path = subtitles.write_srt(content_version_id, info["srt"])
    fragment = subtitles.subtitles_filter(str(srt_path)) # "subtitles='...':force_style='...'"
    # appended to the [outv] chain: concat=n=..:v=1:a=0,<fragment>[outv]
    # meta.render_meta.subtitles = {"file", "segments", "chars", "language"}
    # on any failure: meta.render_meta.subtitles = {"error": "<safe text>"}, no fragment

Tests replace ``urllib.request.urlopen`` with a fake and use a temporary ``MEDIA_DIR``; no
network, no whisper container, no ffmpeg. See ``test_subtitles.py``.
"""
from __future__ import annotations

import logging
import os
import pathlib
import re
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any
from uuid import UUID, uuid4

# --------------------------------------------------------------------------- constants
#: Env var holding the whisper.cpp base URL. Empty string disables the lane (typed error).
WHISPER_URL_ENV = "WHISPER_URL"
#: Lab default; compose sets the same value explicitly.
DEFAULT_WHISPER_URL = "http://whisper-asr:9000"
TRANSCRIBE_PATH = "/v1/audio/transcriptions"

#: One transcription request. Whisper.cpp on CPU takes seconds for a short; a dead service
#: must not wedge a render job.
ASR_TIMEOUT = 300.0
READ_CHUNK = 64 * 1024
#: The voiceover WAV is a few MB; anything much larger is not a render voice track.
MAX_AUDIO_BYTES = 64 * 1024 * 1024
#: SRT responses are tiny; a huge body is a broken service, not a transcript.
MAX_SRT_BYTES = 1024 * 1024

#: Hard transcript budgets (see the module docstring).
MAX_CUES = 200
MAX_TEXT_CHARS = 4000
#: One cue: at most this many characters (wrapped over at most MAX_LINES lines).
MAX_CUE_CHARS = 84
MAX_LINE_CHARS = 42
MAX_LINES = 2
#: A cue shorter than this after clamping is not worth a subtitle flash.
MIN_CUE_SECONDS = 0.2

RENDERS_SUBDIR = "renders"
DEFAULT_MEDIA_DIR = "/media"

#: libass style. The values were measured in the lab image (ffmpeg 7.1.5, 1080x1920):
#: text subtitles are rendered on libass' default 384x288 script area, so FontSize=18 becomes
#: ~100 px/line and a 2-line 84-char cue is re-wrapped into 4 lines across the middle of the
#: frame. FontSize=8 (~45 px/line) over 2 explicit lines with MarginV=25 (~167 px from the
#: bottom) lands the cue in the bottom band, where it belongs on a vertical short, and keeps
#: the whole 84-character budget. DejaVu Sans is installed by fonts-dejavu-core.
FONT_NAME = "DejaVu Sans"
FONT_SIZE = 8
PRIMARY_COLOUR = "&H00FFFFFF"
OUTLINE_COLOUR = "&H00000000"
OUTLINE = 2
SHADOW = 0
MARGIN_V = 25
ALIGNMENT = 2
FORCE_STYLE = (
    f"FontName={FONT_NAME},FontSize={FONT_SIZE},PrimaryColour={PRIMARY_COLOUR},"
    f"OutlineColour={OUTLINE_COLOUR},Outline={OUTLINE},Shadow={SHADOW},"
    f"MarginV={MARGIN_V},Alignment={ALIGNMENT}"
)

NOTE = (
    "Local whisper.cpp ASR (POST /v1/audio/transcriptions, multipart with urllib); "
    "the SRT is cleaned before it is burned in, and a failure degrades to the unsubtitled "
    "render instead of failing the job."
)

USER_AGENT = "creatoros-lite/1.0"
ACCEPT = "application/x-subrip, text/plain;q=0.9, */*;q=0.1"

#: Default ASS/libass play area is 384x288 for text subtitles, so 18 is a readable size.
_STYLE_HINT = "force_style"

# Self-contained logger, same reasoning as render.py: uvicorn configures uvicorn.* only.
log = logging.getLogger("subtitles")
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s subtitles: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False


# --------------------------------------------------------------------------- errors
class SubtitlesError(Exception):
    """Base class for every subtitles-lane failure (typed; safe to catch in a render)."""


class SubtitlesUnavailable(SubtitlesError):
    """The lane is explicitly disabled (``WHISPER_URL`` set to an empty string).

    ``env_names`` holds the environment variable *names* that would enable it (never values).
    """

    def __init__(self, env_names: list[str] | tuple[str, ...] = ()):
        self.env_names = (env_names,) if isinstance(env_names, str) else tuple(env_names)
        names = ", ".join(self.env_names) or WHISPER_URL_ENV
        super().__init__(f"subtitles are not configured; set {names}")


class SubtitlesRequestError(SubtitlesError):
    """A transcription failed (unreachable service, HTTP error, missing file, bad URL)."""


# --------------------------------------------------------------------------- env / media
def _env(name: str) -> str:
    """Value of an env var, stripped; missing is the empty string (never logged)."""
    return (os.environ.get(name) or "").strip()


def media_dir() -> pathlib.Path:
    """MEDIA root: ``MEDIA_DIR`` (what main.py/compose set), then ``MEDIA``, then /media."""
    raw = os.environ.get("MEDIA_DIR") or os.environ.get("MEDIA") or DEFAULT_MEDIA_DIR
    return pathlib.Path(str(raw).strip() or DEFAULT_MEDIA_DIR)


def _is_http_url(value: Any) -> bool:
    """True for a plain http(s) URL (no userinfo, no scheme smuggling)."""
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        from urllib.parse import urlsplit

        parts = urlsplit(value.strip())
        host = parts.hostname
    except ValueError:
        return False
    if parts.username or parts.password:
        return False  # never send ambient credentials to the ASR lane
    return parts.scheme.lower() in ("http", "https") and bool(host)


def _safe_url(url: str) -> str:
    """``scheme://host[:port]/path``: no userinfo, no query string, no fragment."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return "<invalid-url>"
    if not parts.scheme or not parts.hostname:
        return "<invalid-url>"
    try:
        port = parts.port
    except ValueError:
        port = None
    default = 443 if parts.scheme.lower() == "https" else 80
    netloc = (
        f"{parts.hostname.lower()}:{port}"
        if port and port != default
        else parts.hostname.lower()
    )
    path = parts.path or "/"
    return f"{parts.scheme.lower()}://{netloc}{path}"


def whisper_url() -> str:
    """Base URL of the whisper.cpp lane (no trailing slash); fails closed when disabled.

    ``WHISPER_URL`` unset -> :data:`DEFAULT_WHISPER_URL`; set but blank -> explicit disable
    (:class:`SubtitlesUnavailable`); set to a non-http(s) value -> :class:`SubtitlesRequestError`.
    """
    raw = os.environ.get(WHISPER_URL_ENV)
    if raw is None:
        return DEFAULT_WHISPER_URL
    value = raw.strip()
    if not value:
        raise SubtitlesUnavailable([WHISPER_URL_ENV])
    base = value.rstrip("/")
    if not _is_http_url(base):
        raise SubtitlesRequestError(
            f"{WHISPER_URL_ENV} must be an http(s) URL (value not shown)"
        )
    return base


def available() -> bool:
    """True when the lane is configured and usable in this process."""
    try:
        whisper_url()
    except SubtitlesError:
        return False
    return True


def describe() -> dict[str, Any]:
    """Configuration snapshot: a boolean, the endpoint host/path, env *names* (never values)."""
    try:
        base = whisper_url()
        endpoint = _safe_url(f"{base}{TRANSCRIBE_PATH}")
        configured = True
    except SubtitlesError:
        endpoint = None
        configured = False
    return {
        "provider": "whisper_cpp",
        "job": "subtitles",
        "configured": configured,
        "env_required": [WHISPER_URL_ENV],
        "default_url": DEFAULT_WHISPER_URL,
        "endpoint": endpoint,
        "timeout": ASR_TIMEOUT,
        "max_cues": MAX_CUES,
        "max_chars": MAX_TEXT_CHARS,
        "max_cue_chars": MAX_CUE_CHARS,
        "max_line_chars": MAX_LINE_CHARS,
        "max_lines": MAX_LINES,
        "force_style": FORCE_STYLE,
        "notes": NOTE,
    }


# --------------------------------------------------------------------------- text safety
# HTML-ish tags (whisper.cpp emits plain text; be defensive), bidi/zero-width controls and C0
# controls must never reach libass: a stray "{\an8}" or U+202E changes what the viewer reads.
_TAG_RE = re.compile(r"<[^<>\n]{0,64}>")
_BIDI_RE = re.compile("[\u061c\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_CONTROL_RE = re.compile("[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]")
_WS_RE = re.compile(r"\s+")
_INDEX_RE = re.compile(r"^\d{1,5}$")
_TS_RE = re.compile(r"^(?P<h>\d{1,3}):(?P<m>\d{1,2}):(?P<s>\d{1,2})[,.](?P<frac>\d{1,3})$")
_ARROW_RE = re.compile(
    r"^\s*(?P<a>\d{1,3}:\d{1,2}:\d{1,2}[,.]\d{1,3})\s*-->\s*"
    r"(?P<b>\d{1,3}:\d{1,2}:\d{1,2}[,.]\d{1,3})(?:\s+.*)?$"
)


def _plain_text(value: Any) -> str:
    """One clean line-safe string: entities, bidi/zero-width controls and HTML tags removed."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    text = "" if value is None else str(value)
    text = text.replace("\ufeff", "").replace("\u00a0", " ")
    text = _BIDI_RE.sub("", text)
    text = _CONTROL_RE.sub(" ", text)
    text = _TAG_RE.sub("", text)
    return text


def _parse_timestamp(value: str) -> float | None:
    """``HH:MM:SS,mmm`` -> seconds, or None when the timestamp is malformed/impossible."""
    match = _TS_RE.match(value.strip())
    if not match:
        return None
    hours = int(match.group("h"))
    minutes = int(match.group("m"))
    seconds = int(match.group("s"))
    frac = match.group("frac")
    if minutes >= 60 or seconds >= 60:
        return None
    millis = int(frac.ljust(3, "0")[:3])
    return hours * 3600.0 + minutes * 60.0 + seconds + millis / 1000.0


def _format_timestamp(seconds: float) -> str:
    """Seconds -> SRT ``HH:MM:SS,mmm`` (never negative, never NaN/overflow)."""
    try:
        total_ms = int(round(float(seconds) * 1000.0))
    except (TypeError, ValueError, OverflowError):
        total_ms = 0
    total_ms = max(0, total_ms)
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


# --------------------------------------------------------------------------- SRT cleaning
def _parse_cues(raw_srt: Any) -> list[tuple[float, float, str]]:
    """Tolerant SRT parser -> ``[(start, end, text)]``; junk lines and bad cues are skipped."""
    if isinstance(raw_srt, (bytes, bytearray)):
        raw_srt = bytes(raw_srt).decode("utf-8", "replace")
    text = "" if raw_srt is None else str(raw_srt)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")

    cues: list[tuple[float, float, str]] = []
    pending: tuple[float, float] | None = None
    body: list[str] = []

    def flush() -> None:
        nonlocal pending, body
        if pending is not None and body:
            cleaned = _WS_RE.sub(" ", " ".join(body)).strip()
            if cleaned:
                cues.append((pending[0], pending[1], cleaned))
        pending = None
        body = []

    for position, line in enumerate(lines):
        stripped = line.strip()
        timing = _ARROW_RE.match(line)
        if timing is not None:
            flush()
            start = _parse_timestamp(timing.group("a"))
            end = _parse_timestamp(timing.group("b"))
            if start is not None and end is not None:
                pending = (start, end)
            continue
        if not stripped:
            flush()
            continue
        if pending is None:
            continue  # cue number / stray text before any timing line: ignored
        if _INDEX_RE.match(stripped):
            # Missing blank line between cues: "2" immediately followed by its timing line is
            # the next cue's index, not subtitle text.
            lookahead = next((row.strip() for row in lines[position + 1:] if row.strip()), "")
            if _ARROW_RE.match(lookahead):
                flush()
                continue
        body.append(_plain_text(stripped))
    flush()
    return cues


def _word_groups(text: str, limit: int = MAX_CUE_CHARS) -> list[str]:
    """Greedy word groups of at most ``limit`` characters (over-long words are hard-split)."""
    words: list[str] = []
    for word in text.split():
        if len(word) <= limit:
            words.append(word)
        else:
            words.extend(word[index:index + limit] for index in range(0, len(word), limit))
    groups: list[str] = []
    current: list[str] = []
    length = 0
    for word in words:
        addition = len(word) if not current else len(word) + 1
        if current and length + addition > limit:
            groups.append(" ".join(current))
            current = [word]
            length = len(word)
        else:
            current.append(word)
            length += addition
    if current:
        groups.append(" ".join(current))
    return groups


def _wrap_lines(text: str, line_chars: int = MAX_LINE_CHARS) -> list[str]:
    """Wrap one cue's text into at most :data:`MAX_LINES` lines of ``line_chars`` characters."""
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}" if current else word
        if len(candidate) <= line_chars or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    if len(lines) <= MAX_LINES:
        return lines
    # More than two greedy lines (possible with long words): rebalance into two.
    best: tuple[float, str, str] | None = None
    for index in range(1, len(words)):
        left = " ".join(words[:index])
        right = " ".join(words[index:])
        score = max(len(left), len(right)) + abs(len(left) - len(right)) / 1000.0
        if best is None or score < best[0]:
            best = (score, left, right)
    if best is None:  # pragma: no cover - words non-empty guarantees a split
        return [text]
    return [best[1], best[2]]


def _clean_cues(raw_srt: Any) -> list[tuple[float, float, list[str]]]:
    """Parse + repair + split + wrap; returns ``[(start, end, [line, ...])]`` under the caps."""
    parsed = sorted(_parse_cues(raw_srt), key=lambda cue: (cue[0], cue[1]))
    cleaned: list[tuple[float, float, list[str]]] = []
    previous_end = 0.0
    total_chars = 0

    for start, end, text in parsed:
        if not text or end <= start:
            continue
        start = max(start, previous_end)
        if end <= start:
            continue  # fully inside the previous cue: a parser/speaker overlap glitch
        groups = _word_groups(text)
        if not groups:
            continue
        word_counts = [len(group.split()) or 1 for group in groups]
        total_words = sum(word_counts)
        cursor = start
        for index, group in enumerate(groups):
            last = index == len(groups) - 1
            if last:
                group_end = end
            else:
                consumed = sum(word_counts[: index + 1])
                group_end = start + (end - start) * (consumed / total_words)
                group_end = min(end, max(cursor, group_end))
            if group_end - cursor < MIN_CUE_SECONDS:
                group_end = min(end, cursor + MIN_CUE_SECONDS)
            if group_end <= cursor:
                cursor = group_end
                continue
            lines = _wrap_lines(group)
            if not lines:
                cursor = group_end
                continue
            char_count = sum(len(line) for line in lines)
            if total_chars + char_count > MAX_TEXT_CHARS:
                return cleaned
            if len(cleaned) >= MAX_CUES:
                return cleaned
            cleaned.append((cursor, group_end, lines))
            total_chars += char_count
            cursor = group_end
        previous_end = max(previous_end, end)
    return cleaned


def _render_srt(cues: list[tuple[float, float, list[str]]]) -> str:
    """Serialise cleaned cues to canonical SRT (renumbered from 1, blank line between cues)."""
    blocks: list[str] = []
    for index, (start, end, lines) in enumerate(cues, start=1):
        body = "\n".join(lines)
        blocks.append(
            f"{index}\n{_format_timestamp(start)} --> {_format_timestamp(end)}\n{body}\n"
        )
    return "\n".join(blocks) + ("\n" if blocks else "")


def clean_srt(raw_srt: Any) -> dict[str, Any]:
    """Clean/normalise an SRT body; returns ``{"srt", "segments", "chars", "language"}``.

    Deterministic and network-free (the tests exercise it directly). ``segments`` is the cue
    count after cleaning; ``chars`` is the cue text length (newlines excluded); ``language`` is
    always None here -- :func:`transcribe` fills in the requested hint because whisper.cpp's SRT
    body carries no language metadata.
    """
    cues = _clean_cues(raw_srt)
    return {
        "srt": _render_srt(cues),
        "segments": len(cues),
        "chars": sum(sum(len(line) for line in lines) for _, _, lines in cues),
        "language": None,
    }


# --------------------------------------------------------------------------- HTTP plumbing
def _status(response: Any) -> int | None:
    value = getattr(response, "status", None)
    if value is None:
        getcode = getattr(response, "getcode", None)
        if callable(getcode):
            try:
                value = getcode()
            except Exception:  # noqa: BLE001 - an unreadable status is "unknown"
                value = None
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _read_bounded(response: Any, limit: int, what: str) -> bytes:
    """Read a body, refusing anything over ``limit`` bytes (never trusts Content-Length)."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = response.read(READ_CHUNK)
        if not chunk:
            break
        if not isinstance(chunk, (bytes, bytearray)):
            raise SubtitlesRequestError(f"asr {what} returned a non-binary body")
        total += len(chunk)
        if total > limit:
            raise SubtitlesRequestError(f"asr {what} exceeds the {limit} byte cap")
        chunks.append(bytes(chunk))
    return b"".join(chunks)


_AUDIO_CONTENT_TYPES = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/opus",
}


def _audio_content_type(path: pathlib.Path) -> str:
    return _AUDIO_CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream")


def _filename_value(name: str) -> str:
    """A safe multipart filename: no quotes/CR/LF, ASCII-ish, never empty."""
    text = re.sub(r"[^A-Za-z0-9._-]", "_", str(name or "").strip())
    text = text.strip("._") or "audio"
    return text[-80:]


def _multipart_body(
    filename: str, audio: bytes, language: str | None
) -> tuple[bytes, str]:
    """Build the multipart body with urllib only; returns ``(body, boundary)``."""
    boundary = f"----creatoros{uuid4().hex}"
    chunks: list[bytes] = []

    def field(name: str, value: str) -> None:
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode("utf-8")
        )

    field("response_format", "srt")
    if language:
        field("language", language)
    chunks.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {_audio_content_type(pathlib.PurePosixPath(filename))}\r\n\r\n"
        ).encode("utf-8")
    )
    chunks.append(audio)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), boundary


def _read_audio(path: pathlib.Path) -> bytes:
    """Read the voice track, bounded; missing/empty/oversized files are typed request errors."""
    try:
        if not path.is_file():
            raise SubtitlesRequestError("asr: the audio file is not present under MEDIA")
        size = path.stat().st_size
    except OSError as error:
        raise SubtitlesRequestError(
            f"asr: cannot read the audio file ({type(error).__name__})"
        ) from None
    if size <= 0:
        raise SubtitlesRequestError("asr: the audio file is empty")
    if size > MAX_AUDIO_BYTES:
        raise SubtitlesRequestError(
            f"asr: the audio file is {size} bytes; the cap is {MAX_AUDIO_BYTES}"
        )
    try:
        data = path.read_bytes()
    except OSError as error:
        raise SubtitlesRequestError(
            f"asr: cannot read the audio file ({type(error).__name__})"
        ) from None
    if not data:
        raise SubtitlesRequestError("asr: the audio file is empty")
    return data


def _language_value(value: Any) -> str | None:
    """Normalise the optional language hint; raise ValueError on anything unusable."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    text = str(value).strip().lower()
    if not text:
        return None
    if not re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})?", text):
        raise ValueError("language must be a short language code such as 'en'")
    return text


def _timeout_value(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError("timeout must be a positive number")
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        raise ValueError("timeout must be a positive number") from None
    if not seconds > 0:
        raise ValueError("timeout must be a positive number")
    return seconds


# --------------------------------------------------------------------------- public API
def transcribe(
    audio_path: str | os.PathLike[str],
    language: str | None = None,
    timeout: float = ASR_TIMEOUT,
) -> dict[str, Any]:
    """Transcribe one audio file with the local whisper.cpp server; return the cleaned SRT.

    ``POST ${WHISPER_URL}/v1/audio/transcriptions`` with a ``urllib``-built multipart body
    (``file``, ``response_format=srt``, optional ``language``). Returns
    ``{"srt", "segments", "chars", "language"}`` where ``language`` is the requested hint
    (whisper.cpp's SRT body carries no language metadata) and ``segments`` is the number of
    cleaned cues -- ``0`` when the audio had no usable speech. Raises
    :class:`SubtitlesRequestError` for transport/HTTP/shape failures and :class:`ValueError`
    for invalid arguments; the render integration turns either into a recorded fallback.
    """
    try:
        path = pathlib.Path(os.fspath(audio_path))
    except (TypeError, ValueError):
        raise ValueError("audio_path must be a filesystem path") from None
    hint = _language_value(language)
    limit = _timeout_value(timeout)
    audio = _read_audio(path)

    base = whisper_url()
    body, boundary = _multipart_body(_filename_value(path.name), audio, hint)
    request = urllib.request.Request(
        f"{base}{TRANSCRIBE_PATH}",
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Accept": ACCEPT,
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=limit) as response:
            status = _status(response)
            raw = _read_bounded(response, MAX_SRT_BYTES, "transcription")
    except urllib.error.HTTPError as error:
        raise SubtitlesRequestError(
            f"asr: transcription failed with HTTP {getattr(error, 'code', 0)}"
        ) from None
    except urllib.error.URLError as error:
        reason = getattr(error, "reason", None)
        detail = type(reason).__name__ if reason is not None else "URLError"
        raise SubtitlesRequestError(f"asr: unreachable ({detail})") from None
    except TimeoutError:
        raise SubtitlesRequestError(f"asr: timed out after {limit:g}s") from None
    except (OSError, ValueError) as error:
        raise SubtitlesRequestError(
            f"asr: request failed ({type(error).__name__})"
        ) from None

    if status is not None and not 200 <= status < 300:
        raise SubtitlesRequestError(f"asr: transcription failed with HTTP {status}")
    cleaned = clean_srt(raw.decode("utf-8", "replace"))
    cleaned["language"] = hint
    if cleaned["segments"] <= 0:
        log.info("subtitles: the ASR returned no usable cues")
    return cleaned


def write_srt(content_version_id: str, srt: str) -> pathlib.Path:
    """Atomically write ``MEDIA/renders/<content_version_id>.srt``; return its absolute path."""
    content_id = _uuid_value(content_version_id)
    if not isinstance(srt, str):
        raise ValueError("srt must be a string")
    try:
        payload = srt.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("srt must be valid UTF-8 text") from None
    if len(payload) > MAX_SRT_BYTES:
        raise ValueError(f"srt is too large (max {MAX_SRT_BYTES} bytes)")

    renders = media_dir() / RENDERS_SUBDIR
    try:
        renders.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise SubtitlesRequestError(
            f"subtitles: cannot create the renders directory ({type(error).__name__})"
        ) from None
    destination = renders / f"{content_id}.srt"
    temp = destination.with_name(destination.name + ".part")
    try:
        with open(temp, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, destination)
    except OSError as error:
        _unlink(temp)
        raise SubtitlesRequestError(
            f"subtitles: cannot write the SRT file ({type(error).__name__})"
        ) from None
    return destination


def subtitles_filter(srt_name: str) -> str:
    """The ffmpeg filter fragment that burns one SRT in, for use inside ``-filter_complex``.

    Returns ``subtitles='<absolute path>':force_style='<style>'``. A relative input is resolved
    under MEDIA (the render process cwd is /app, not /media); the path is quoted so spaces and
    commas are safe and ``:`` is backslash-escaped for the filter option parser (measured
    against ffmpeg 7.1.5). An apostrophe, a control character or a ``..`` segment is refused --
    the generated name is ``<uuid>.srt``, so those never occur in practice.
    """
    if not isinstance(srt_name, str) or not srt_name.strip():
        raise ValueError("srt_name must be a non-empty path")
    text = srt_name.strip().replace("\\", "/")
    if any(ord(char) < 32 for char in text):
        raise ValueError("srt_name must not contain control characters")
    if "'" in text:
        raise ValueError("srt_name must not contain an apostrophe")
    pure = pathlib.PurePosixPath(text)
    if ".." in pure.parts:
        raise ValueError("srt_name must not escape MEDIA")
    if not pure.is_absolute():
        root = media_dir().resolve()
        candidate = (root / pathlib.Path(*pure.parts)).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            raise ValueError("srt_name must not escape MEDIA") from None
        text = candidate.as_posix()
    escaped = text.replace(":", "\\:")
    return f"subtitles='{escaped}':{_STYLE_HINT}='{FORCE_STYLE}'"


# --------------------------------------------------------------------------- small helpers
def _uuid_value(value: Any) -> str:
    """Validate a UUID before it becomes a file name; raise ValueError."""
    text = "" if value is None else str(value).strip()
    if not text:
        raise ValueError("content_version_id is required")
    try:
        UUID(text)
    except (ValueError, AttributeError, TypeError):
        raise ValueError("content_version_id must be a valid UUID") from None
    return text


def _unlink(path: pathlib.Path) -> None:
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


__all__ = [
    "WHISPER_URL_ENV",
    "DEFAULT_WHISPER_URL",
    "TRANSCRIBE_PATH",
    "ASR_TIMEOUT",
    "MAX_AUDIO_BYTES",
    "MAX_SRT_BYTES",
    "MAX_CUES",
    "MAX_TEXT_CHARS",
    "MAX_CUE_CHARS",
    "MAX_LINE_CHARS",
    "MAX_LINES",
    "MIN_CUE_SECONDS",
    "RENDERS_SUBDIR",
    "FONT_NAME",
    "FONT_SIZE",
    "MARGIN_V",
    "FORCE_STYLE",
    "NOTE",
    "SubtitlesError",
    "SubtitlesUnavailable",
    "SubtitlesRequestError",
    "media_dir",
    "whisper_url",
    "available",
    "describe",
    "clean_srt",
    "transcribe",
    "write_srt",
    "subtitles_filter",
]
