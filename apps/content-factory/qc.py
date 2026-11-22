"""Objective quality checks for generated media, via ffprobe/ffmpeg (already in the image).

No model and no GPU: these catch broken outputs, not taste. Taste stays with the
human review gate, and later with a VLM judge run after a batch.

* image: decoded size matches the request, and the frame is neither black nor flat.
* video: duration > 0, size, and ``blackdetect``/``freezedetect`` totals as a share
  of the duration.
* audio track (when present): integrated loudness via ``ebur128``.

Every check returns a plain dict ``{"ok": bool, "checks": {...}, "issues": [...]}``
stored on ``asset.qc``. A QC failure never raises: the asset still lands in the
review queue, flagged, so a person sees what went wrong.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Any

TIMEOUT_S = 120
BLACK_YAVG = 20       # mean luma below this reads as black (limited-range black is 16)
FLAT_RANGE = 24       # luma max-min below this reads as a blank/flat frame
MAX_BLACK_SHARE = 0.2
MAX_FREEZE_SHARE = 0.5
LOUDNESS_RANGE = (-24.0, -9.0)  # LUFS window for social audio


def _ffmpeg() -> str:
    return (os.environ.get("FFMPEG_BIN") or "ffmpeg").strip() or "ffmpeg"


def _ffprobe() -> str:
    return (os.environ.get("FFPROBE_BIN") or "ffprobe").strip() or "ffprobe"


def _run(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT_S, check=False)


def probe(path: str) -> dict[str, Any]:
    """ffprobe streams + format as a dict ({} when ffprobe fails)."""
    cp = _run([_ffprobe(), "-v", "error", "-show_streams", "-show_format", "-of", "json", path])
    if cp.returncode != 0:
        return {}
    try:
        return json.loads(cp.stdout or "{}")
    except ValueError:
        return {}


def _stream(info: dict, kind: str) -> dict | None:
    return next((s for s in info.get("streams", []) if s.get("codec_type") == kind), None)


def _luma(path: str) -> tuple[float, float, float] | None:
    """(YAVG, YMIN, YMAX) of the first frame from signalstats, or None."""
    cp = _run([_ffmpeg(), "-v", "error", "-i", path, "-frames:v", "1",
               "-vf", "signalstats,metadata=print:file=-", "-f", "null", "-"])
    vals = dict(re.findall(r"lavfi\.signalstats\.(YAVG|YMIN|YMAX)=([0-9.]+)", cp.stdout + cp.stderr))
    try:
        return float(vals["YAVG"]), float(vals["YMIN"]), float(vals["YMAX"])
    except (KeyError, ValueError):
        return None


def check_image(path: str, *, width: int | None = None, height: int | None = None) -> dict[str, Any]:
    issues: list[str] = []
    checks: dict[str, Any] = {}
    v = _stream(probe(path), "video")
    if not v:
        return {"ok": False, "checks": checks, "issues": ["unreadable image"]}
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    checks["size"] = [w, h]
    if width and height and (w, h) != (width, height):
        issues.append(f"size {w}x{h} != requested {width}x{height}")
    luma = _luma(path)
    if luma is None:
        issues.append("luma unreadable")
    else:
        yavg, ymin, ymax = luma
        checks["luma"] = {"avg": yavg, "min": ymin, "max": ymax}
        if yavg < BLACK_YAVG:
            issues.append(f"black frame (YAVG {yavg:.1f})")
        if ymax - ymin < FLAT_RANGE:
            issues.append(f"flat frame (luma range {ymax - ymin:.1f})")
    return {"ok": not issues, "checks": checks, "issues": issues}


def _sum_durations(text: str, key: str) -> float:
    return sum(float(x) for x in re.findall(rf"{key}:\s*([0-9.]+)", text))


def check_video(path: str) -> dict[str, Any]:
    issues: list[str] = []
    checks: dict[str, Any] = {}
    info = probe(path)
    v = _stream(info, "video")
    try:
        duration = float(info.get("format", {}).get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if not v or duration <= 0:
        return {"ok": False, "checks": checks, "issues": ["unreadable video"]}
    checks["size"] = [int(v.get("width") or 0), int(v.get("height") or 0)]
    checks["duration_s"] = round(duration, 3)

    cp = _run([_ffmpeg(), "-v", "info", "-i", path, "-vf",
               "blackdetect=d=0.1:pix_th=0.10,freezedetect=n=0.003:d=0.5", "-an", "-f", "null", "-"])
    log = cp.stderr or ""
    black = _sum_durations(log, "black_duration")
    frozen = _sum_durations(log, r"lavfi\.freezedetect\.freeze_duration")
    checks["black_share"] = round(black / duration, 3)
    checks["freeze_share"] = round(frozen / duration, 3)
    if black / duration > MAX_BLACK_SHARE:
        issues.append(f"black {black:.1f}s of {duration:.1f}s")
    if frozen / duration > MAX_FREEZE_SHARE:
        issues.append(f"frozen {frozen:.1f}s of {duration:.1f}s")

    if _stream(info, "audio"):
        cp = _run([_ffmpeg(), "-v", "info", "-i", path, "-vn", "-af", "ebur128", "-f", "null", "-"])
        m = re.findall(r"I:\s*(-?[0-9.]+)\s*LUFS", cp.stderr or "")
        if m:
            lufs = float(m[-1])
            checks["lufs"] = lufs
            lo, hi = LOUDNESS_RANGE
            if not lo <= lufs <= hi:
                issues.append(f"loudness {lufs:.1f} LUFS outside {lo}..{hi}")
    return {"ok": not issues, "checks": checks, "issues": issues}


def safe(fn, *args, **kwargs) -> dict[str, Any]:
    """Run a check; any exception (missing binary, timeout) becomes a flagged result."""
    try:
        return fn(*args, **kwargs)
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "checks": {}, "issues": [f"qc unavailable: {type(e).__name__}"]}
