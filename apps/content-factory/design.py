"""Designs (ads, posts, stories) as HTML templates rendered to PNG by browserless.

Why: diffusion models cannot set type or layout, so ad copy came out soft or wrong. Here the
layout is code: exact text, brand fonts, the same input always gives the same pixels.
Photos come in as an existing approved/pending asset (Z-Image, stock, your own product shot).

Fonts are vendored (``fonts/``, SIL OFL) and embedded as data URIs, so a render never
fetches anything from the internet and cannot drift when a CDN changes.
"""
from __future__ import annotations

import base64
import functools
import hashlib
import html
import pathlib
from typing import Any

FONTS = pathlib.Path(__file__).with_name("fonts")
SIZES = {"feed": (1080, 1350), "story": (1080, 1920), "square": (1080, 1080)}
TEMPLATES = ("bold", "photo")
VERSION = 1
PNG_MAGIC = bytes([0x89]) + b"PNG"


class DesignError(ValueError):
    pass


def is_hex(value) -> bool:
    v = str(value or "")
    return v.startswith("#") and len(v) in (4, 7) and all(ch in "0123456789abcdefABCDEF" for ch in v[1:])


def is_within(path: pathlib.Path, root: pathlib.Path) -> bool:
    """Return whether a resolved path is inside (or equal to) its resolved root."""
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


@functools.lru_cache(maxsize=1)
def _font_css() -> str:
    def face(family, file, style="normal", weight="400"):
        b64 = base64.b64encode((FONTS / file).read_bytes()).decode()
        return (f"@font-face{{font-family:'{family}';src:url(data:font/ttf;base64,{b64}) format('truetype');"
                f"font-style:{style};font-weight:{weight}}}")
    return (face("Serif", "InstrumentSerif-Regular.ttf")
            + face("Serif", "InstrumentSerif-Italic.ttf", style="italic")
            + face("Sans", "InterTight.ttf", weight="100 900"))


def _e(v: Any) -> str:
    return html.escape(str(v or ""), quote=True)


def _headline(text: str) -> str:
    """Escape, then let *word* mark the accent word(s)."""
    out, parts = [], _e(text).split("*")
    for i, p in enumerate(parts):
        out.append(f"<em>{p}</em>" if i % 2 else p)
    return "".join(out).replace("\n", "<br>")


# Headline/body auto-fit. Each row is (max characters, share of the base size); text longer
# than the last row keeps the last share. Characters are counted after stripping the `*` accent
# markers. Results never go below the floor. Tables are fixed, so the same input gives the same px.
HEADLINE_BASE = {"bold": 148, "photo": 132}
HEADLINE_FLOOR_PX = 64
HEADLINE_STEPS = {
    "feed": ((20, 1.00), (40, 0.84), (60, 0.70), (80, 0.60), (110, 0.52)),
    "square": ((20, 1.00), (40, 0.80), (60, 0.66), (80, 0.56), (110, 0.48)),
    "story": ((20, 1.00), (40, 0.88), (60, 0.76), (80, 0.66), (110, 0.58)),
}
BODY_BASE_PX = 36
BODY_FLOOR_PX = 26
BODY_STEPS = {
    "feed": ((80, 1.00), (160, 0.86), (240, 0.74), (320, 0.64)),
    "square": ((80, 1.00), (140, 0.86), (200, 0.74), (260, 0.64)),
    "story": ((80, 1.00), (160, 0.90), (240, 0.80), (320, 0.70)),
}


def fit_px(text: str, base: int, floor: int, steps) -> int:
    """Font-size in px for text: base for short text, stepped down for long text, never under floor."""
    n = len((text or "").replace("*", ""))
    share = steps[-1][1]
    for limit, step_share in steps:
        if n <= limit:
            share = step_share
            break
    return max(floor, round(base * share))


BASE_CSS = """
*{margin:0;box-sizing:border-box}
body{width:%(w)dpx;height:%(h)dpx;background:#0d0f0e;color:#f2efe8;font-family:'Sans',sans-serif;
 overflow:hidden;position:relative;-webkit-font-smoothing:antialiased}
.wrap{position:relative;padding:96px 88px;height:100%%;display:flex;flex-direction:column}
.tag{display:inline-flex;gap:12px;align-items:center;font-size:24px;font-weight:600;letter-spacing:.14em;
 text-transform:uppercase;color:var(--a)}
.tag i{width:12px;height:12px;border-radius:50%%;background:var(--a);box-shadow:0 0 20px var(--a)}
h1{font-family:'Serif',serif;font-weight:400;line-height:.92;letter-spacing:-.02em;overflow-wrap:anywhere}
h1 em{color:var(--a)}
p{font-size:36px;line-height:1.35;color:#c9c6bd;max-width:860px;overflow-wrap:anywhere}
.cards{display:grid;grid-auto-flow:column;grid-auto-columns:1fr;gap:20px}
.c{border:1px solid rgba(255,255,255,.14);background:rgba(255,255,255,.05);border-radius:28px;padding:32px}
.c b{display:block;font-size:64px;font-weight:800;letter-spacing:-.03em}
.c span{font-size:22px;color:#9a978e}
.cta{display:flex;justify-content:space-between;align-items:center}
.btn{background:var(--a);color:#0d0f0e;font-weight:800;font-size:32px;padding:28px 48px;border-radius:999px}
.url{font-size:26px;color:#9a978e}
.logo{position:absolute;top:88px;right:88px;max-width:240px;max-height:96px;z-index:2}
"""

BOLD_CSS = """
.glow{position:absolute;width:900px;height:900px;border-radius:50%;filter:blur(120px);opacity:.5}
.g1{background:var(--a);top:-380px;right:-300px}.g2{background:#2f6bff;bottom:-500px;left:-360px;opacity:.3}
.grain{position:absolute;inset:0;background-image:radial-gradient(rgba(255,255,255,.05) 1px,transparent 1px);background-size:4px 4px}
h1{margin-top:80px} p{margin-top:48px}
.cards{margin-top:auto}.cta{margin-top:56px}
"""

PHOTO_CSS = """
.bg{position:absolute;inset:0;background-size:cover;background-position:center}
.shade{position:absolute;inset:0;background:linear-gradient(180deg,rgba(13,15,14,.55) 0%,rgba(13,15,14,0) 30%,rgba(13,15,14,.35) 45%,rgba(13,15,14,.92) 68%)}
h1{margin-top:auto} p{margin-top:36px}
.cards{margin-top:48px}.cta{margin-top:48px}
"""


def build_html(template: str, size: str = "feed", *, headline: str, body: str = "", tag: str = "",
               cta: str = "", footer: str = "", stats: list[list[str]] | None = None,
               accent: str = "#d9ff3f", photo: bytes | None = None, photo_mime: str = "image/png",
               logo: str | None = None) -> str:
    if template not in TEMPLATES:
        raise DesignError(f"unknown template {template!r}; one of {', '.join(TEMPLATES)}")
    if size not in SIZES:
        raise DesignError(f"unknown size {size!r}; one of {', '.join(SIZES)}")
    if not (headline or "").strip():
        raise DesignError("headline is required")
    if not (accent.startswith("#") and len(accent) in (4, 7)
            and all(ch in "0123456789abcdefABCDEF" for ch in accent[1:])):
        raise DesignError("accent must be a hex colour like #d9ff3f")
    if template == "photo" and not photo:
        raise DesignError("template 'photo' needs photo_asset_id")
    w, h = SIZES[size]
    head_px = fit_px(headline, HEADLINE_BASE[template], HEADLINE_FLOOR_PX, HEADLINE_STEPS[size])
    body_px = fit_px(body, BODY_BASE_PX, BODY_FLOOR_PX, BODY_STEPS[size])
    stats = [s for s in (stats or [])[:3] if isinstance(s, (list, tuple)) and len(s) == 2]
    cards = ("<div class='cards'>" + "".join(f"<div class='c'><b>{_e(v)}</b><span>{_e(l)}</span></div>"
                                              for v, l in stats) + "</div>") if stats else ""
    cta_html = (f"<div class='cta'>{f'<div class=btn>{_e(cta)}</div>' if cta else '<span></span>'}"
                f"<div class='url'>{_e(footer)}</div></div>") if (cta or footer) else ""
    if template == "bold":
        deco, css = "<div class='glow g1'></div><div class='glow g2'></div><div class='grain'></div>", BOLD_CSS
    else:
        src = f"data:{photo_mime};base64,{base64.b64encode(photo).decode()}"
        deco, css = f"<div class='bg' style=\"background-image:url('{src}')\"></div><div class='shade'></div>", PHOTO_CSS
    return ("<!doctype html><html><head><meta charset='utf-8'><style>" + _font_css()
            + (BASE_CSS % {"w": w, "h": h}) + css + f"</style></head><body style='--a:{accent}'>"
            + deco
            + (f"<img class='logo' alt='' src='{logo}'>" if logo and logo.startswith("data:image/png;base64,") else "")
            + "<div class='wrap'>"
            + (f"<div class='tag'><i></i>{_e(tag)}</div>" if tag else "")
            + f"<h1 style='font-size:{head_px}px'>{_headline(headline)}</h1>"
            + (f"<p style='font-size:{body_px}px'>{_e(body)}</p>" if body else "")
            + cards + cta_html + "</div></body></html>")


def fit_photo(path: str, size: str) -> bytes:
    """Cover-crop a photo to the canvas as JPEG (a 4x upscale is ~10 MB: too big to inline)."""
    import subprocess
    w, h = SIZES[size]
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-vf",
         f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h}",
         "-frames:v", "1", "-q:v", "2", "-f", "image2", "-c:v", "mjpeg", "pipe:1"],
        capture_output=True, timeout=60)
    if out.returncode or not out.stdout.startswith(b"\xff\xd8"):
        raise DesignError("photo could not be read")
    return out.stdout


def logo_data(path: str) -> str:
    """Logo as a small PNG data URI (max 360x160, aspect kept, transparency kept)."""
    import subprocess
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-vf",
         "scale=360:160:force_original_aspect_ratio=decrease:flags=lanczos",
         "-frames:v", "1", "-f", "image2", "-c:v", "png", "pipe:1"],
        capture_output=True, timeout=60)
    if out.returncode or not out.stdout.startswith(PNG_MAGIC):
        raise DesignError("logo could not be read")
    return "data:image/png;base64," + base64.b64encode(out.stdout).decode()


def html_sha256(doc: str) -> str:
    return hashlib.sha256(doc.encode()).hexdigest()


def render_png(client, doc: str, size: str) -> bytes:
    """One browserless /screenshot call; raises DesignError unless a PNG comes back."""
    w, h = SIZES[size]
    r = client.post("/screenshot", json={
        "html": doc, "options": {"type": "png", "fullPage": False},
        "viewport": {"width": w, "height": h, "deviceScaleFactor": 1},
        "gotoOptions": {"waitUntil": "load"}})
    if r.status_code != 200 or not r.content.startswith(b"\x89PNG"):
        raise DesignError(f"render failed: {r.status_code}")
    return r.content
