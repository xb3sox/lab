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
SIZES = {"feed": (1080, 1350), "story": (1080, 1920), "square": (1080, 1080), "reel": (1080, 1920)}
# Layout families: bold (dark + glow), photo (text over photo), split (photo top, text on a solid
# panel), minimal (light paper). Autopilot rotates them per post (pick_layout) so a feed never
# repeats one look; type and colour tokens stay fixed, so the brand still reads as one.
TEMPLATES = ("bold", "photo", "split", "minimal")
PHOTO_TEMPLATES = ("photo", "split")
SPLIT_SHARE = 0.46               # photo height share in the split layout
VERSION = 2

# Safe padding (top, right, bottom, left) in px, from the 2026 platform specs:
# feed 4:5 is shown as a centre 3:4 crop on the Instagram grid (~45 px off top and bottom);
# story/reel keep text out of the top ~14% and the bottom ~35% (UI, captions, action rail).
# "reel" also leaves a caption band below the text block.
SAFE_PAD = {
    "feed": (140, 88, 140, 88),
    "square": (96, 88, 96, 88),
    "story": (270, 150, 640, 110),
    "reel": (270, 150, 820, 110),
}
MIN_PHOTO_SHORT_SIDE = 720       # below this a photo is refused (it would be visibly soft)
GOOD_PHOTO_SHORT_SIDE = 1080     # below this it is used but flagged in QC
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
HEADLINE_BASE = {"bold": 148, "photo": 132, "split": 120, "minimal": 140}
HEADLINE_FLOOR_PX = 64
HEADLINE_STEPS = {
    "feed": ((20, 1.00), (40, 0.84), (60, 0.70), (80, 0.60), (110, 0.52)),
    "square": ((20, 1.00), (40, 0.80), (60, 0.66), (80, 0.56), (110, 0.48)),
    "story": ((20, 1.00), (40, 0.88), (60, 0.76), (80, 0.66), (110, 0.58)),
    "reel": ((20, 0.90), (40, 0.80), (60, 0.70), (80, 0.60), (110, 0.52)),
}
BODY_BASE_PX = 36
BODY_FLOOR_PX = 30
BODY_STEPS = {
    "feed": ((80, 1.00), (160, 0.86), (240, 0.74), (320, 0.64)),
    "square": ((80, 1.00), (140, 0.86), (200, 0.74), (260, 0.64)),
    "story": ((80, 1.00), (160, 0.90), (240, 0.80), (320, 0.70)),
    "reel": ((80, 1.00), (160, 0.90), (240, 0.80), (320, 0.70)),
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
.wrap{position:relative;padding:%(pad)s;height:100%%;display:flex;flex-direction:column}
.tag{display:inline-flex;gap:12px;align-items:center;font-size:24px;font-weight:600;letter-spacing:.14em;
 text-transform:uppercase;color:var(--at)}
.tag i{width:12px;height:12px;border-radius:50%%;background:var(--a);box-shadow:0 0 20px var(--a)}
h1{font-family:'Serif',serif;font-weight:400;line-height:.96;letter-spacing:-.02em;overflow-wrap:break-word;text-wrap:balance}
h1 em{color:var(--at)}
p{font-size:36px;line-height:1.35;color:#c9c6bd;max-width:860px;overflow-wrap:break-word;text-wrap:pretty}
.cards{display:grid;grid-auto-flow:column;grid-auto-columns:1fr;gap:20px}
.c{border:1px solid rgba(255,255,255,.14);background:rgba(255,255,255,.05);border-radius:28px;padding:32px}
.c b{display:block;font-size:64px;font-weight:800;letter-spacing:-.03em}
.c span{font-size:22px;color:#9a978e}
.cta{display:flex;justify-content:space-between;align-items:center}
.btn{background:var(--a);color:var(--on-a);font-weight:800;font-size:32px;padding:28px 48px;border-radius:999px}
.url{font-size:26px;color:#9a978e}
.logo{position:absolute;top:%(logo_top)dpx;right:88px;max-width:240px;max-height:96px;z-index:2}
.count{position:absolute;top:%(logo_top)dpx;left:88px;font-size:24px;font-weight:600;letter-spacing:.08em;color:var(--mut,#9a978e);z-index:2}
.prog{position:absolute;left:0;top:0;height:8px;background:var(--a);z-index:3}
.swipe{position:absolute;right:88px;bottom:%(swipe_bottom)dpx;font-size:28px;font-weight:700;color:var(--at);z-index:2}
"""

BOLD_CSS = """
.glow{position:absolute;width:900px;height:900px;border-radius:50%;filter:blur(120px);opacity:.5}
.g1{background:var(--a);top:-380px;right:-300px}.g2{background:var(--a2);bottom:-500px;left:-360px;opacity:.3}
.grain{position:absolute;inset:0;background-image:radial-gradient(rgba(255,255,255,.05) 1px,transparent 1px);background-size:4px 4px}
h1{margin-top:80px} p{margin-top:48px}
.cards{margin-top:auto}.cta{margin-top:56px}
"""

# The scrim strength (--s) is computed from the photo itself (scrim_for), so text over a bright
# photo still reaches WCAG 4.5:1; a dark photo keeps more of its picture.
PHOTO_CSS = """
.bg{position:absolute;inset:0;background-size:cover;background-position:center}
.shade{position:absolute;inset:0;background:linear-gradient(180deg,rgba(13,15,14,.5) 0%,rgba(13,15,14,0) 22%,
 rgba(13,15,14,calc(var(--s) * .75)) 36%,rgba(13,15,14,var(--s)) 52%)}
h1{margin-top:auto} p{margin-top:36px}
.cards{margin-top:48px}.cta{margin-top:48px}
"""

SPLIT_CSS = """
.bg{position:absolute;left:0;right:0;top:0;height:46%;background-size:cover;background-position:center}
.panel{position:absolute;left:0;right:0;bottom:0;top:46%;background:#0d0f0e}
h1{margin-top:0} p{margin-top:28px}
.cards{margin-top:auto}.cta{margin-top:auto}
"""

MINIMAL_CSS = """
body{background:#f4f1ea;color:#141414;--mut:#5c5a55}
p{color:#3d3b37}
h1{margin-top:auto}
h1 em{color:inherit;font-style:italic;background:linear-gradient(transparent 62%,color-mix(in srgb,var(--a) 60%,transparent) 62%)}
.rule{width:120px;height:8px;background:var(--a);margin-top:40px}
p{margin-top:36px}
.c{border-color:rgba(0,0,0,.12);background:rgba(0,0,0,.04)}
.c span,.url{color:#5c5a55}
.btn{color:var(--on-a)}
.cards{margin-top:48px}.cta{margin-top:48px}
.tag{color:#141414}
.swipe{color:#141414}
"""

# In-browser fit: after fonts load, shrink the headline/body in 6% steps (never below the floors)
# until the column fits inside the safe padding; then mark body[data-fit] so the renderer can
# wait for it and QC can read the outcome (ok | overflow) and the final sizes.
FIT_JS = """<script>
(async()=>{try{await document.fonts.ready}catch(e){}
const w=document.querySelector('.wrap'),h=document.querySelector('h1'),p=document.querySelector('.wrap>p');
const over=()=>w.scrollHeight>w.clientHeight+1||[...w.children].some(c=>c.scrollWidth>c.clientWidth+1);
let i=0;while(over()&&i<40){i++;const hp=parseFloat(h.style.fontSize),pp=p?parseFloat(p.style.fontSize):0;
if(hp>%(hf)d){h.style.fontSize=Math.max(%(hf)d,Math.floor(hp*.94))+'px'}else if(p&&pp>%(bf)d){p.style.fontSize=Math.max(%(bf)d,Math.floor(pp*.94))+'px'}else break}
const b=document.body;b.dataset.hpx=parseFloat(h.style.fontSize);b.dataset.bpx=p?parseFloat(p.style.fontSize):0;
b.dataset.fit=over()?'overflow':'ok'})();
</script>"""


DARK_BG = (13, 15, 14)        # #0d0f0e


def _rgb(hex_: str) -> tuple[int, int, int]:
    h = hex_.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _hex(rgb) -> str:
    return "#" + "".join(f"{max(0, min(255, round(c))):02x}" for c in rgb)


def _lum(rgb) -> float:
    def ch(c):
        c = c / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = rgb
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def _ratio(a, b) -> float:
    la, lb = _lum(a), _lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def palette(accent: str) -> dict:
    """Readable colour tokens from one brand accent (WCAG contrast, not taste):
    ``at`` accent used as TEXT on the dark canvas (lightened until >= 4.5:1), ``on_a`` text ON
    the accent (dark or white, whichever reads better), ``a2`` a second glow tinted from the accent."""
    a = _rgb(accent)
    at = a
    for _ in range(20):
        if _ratio(at, DARK_BG) >= 4.5:
            break
        at = tuple(c + (255 - c) * 0.15 for c in at)
    on_a = "#0d0f0e" if _ratio(a, DARK_BG) >= _ratio(a, (255, 255, 255)) else "#ffffff"
    a2 = tuple(c * 0.45 + d * 0.55 for c, d in zip(a, (47, 107, 255)))
    return {"at": _hex(at), "on_a": on_a, "a2": _hex(a2)}


def pick_layout(key: str, has_photo: bool) -> str:
    """Deterministic layout rotation per post (same post -> same layout, the feed still varies)."""
    options = PHOTO_TEMPLATES if has_photo else ("bold", "minimal")
    return options[int(hashlib.sha256(str(key).encode()).hexdigest(), 16) % len(options)]


def build_html(template: str, size: str = "feed", *, headline: str, body: str = "", tag: str = "",
               cta: str = "", footer: str = "", stats: list[list[str]] | None = None,
               accent: str = "#d9ff3f", photo: bytes | None = None, photo_mime: str = "image/png",
               logo: str | None = None, scrim: float = 0.92, counter: str = "",
               swipe: bool = False, progress: float | None = None) -> str:
    if template not in TEMPLATES:
        raise DesignError(f"unknown template {template!r}; one of {', '.join(TEMPLATES)}")
    if size not in SIZES:
        raise DesignError(f"unknown size {size!r}; one of {', '.join(SIZES)}")
    if not (headline or "").strip():
        raise DesignError("headline is required")
    if not (accent.startswith("#") and len(accent) in (4, 7)
            and all(ch in "0123456789abcdefABCDEF" for ch in accent[1:])):
        raise DesignError("accent must be a hex colour like #d9ff3f")
    if template in PHOTO_TEMPLATES and not photo:
        raise DesignError(f"template '{template}' needs photo_asset_id")
    w, h = SIZES[size]
    head_px = fit_px(headline, HEADLINE_BASE[template], HEADLINE_FLOOR_PX, HEADLINE_STEPS[size])
    body_px = fit_px(body, BODY_BASE_PX, BODY_FLOOR_PX, BODY_STEPS[size])
    stats = [s for s in (stats or [])[:3] if isinstance(s, (list, tuple)) and len(s) == 2]
    cards = ("<div class='cards'>" + "".join(f"<div class='c'><b>{_e(v)}</b><span>{_e(l)}</span></div>"
                                              for v, l in stats) + "</div>") if stats else ""
    cta_html = (f"<div class='cta'>{f'<div class=btn>{_e(cta)}</div>' if cta else '<span></span>'}"
                f"<div class='url'>{_e(footer)}</div></div>") if (cta or footer) else ""
    scrim = max(0.55, min(0.97, float(scrim)))
    if template == "bold":
        deco, css = "<div class='glow g1'></div><div class='glow g2'></div><div class='grain'></div>", BOLD_CSS
    elif template == "minimal":
        deco, css = "", MINIMAL_CSS
    else:
        src = f"data:{photo_mime};base64,{base64.b64encode(photo).decode()}"
        bg = f"<div class='bg' style=\"background-image:url('{src}')\"></div>"
        deco, css = ((bg + "<div class='shade'></div>", PHOTO_CSS) if template == "photo"
                     else (bg + "<div class='panel'></div>", SPLIT_CSS))
    pal = palette(accent)
    top, right, bottom, left = SAFE_PAD[size]
    fmt = {"w": w, "h": h, "pad": f"{top}px {right}px {bottom}px {left}px",
           "logo_top": max(56, top - 64), "swipe_bottom": max(56, bottom - 72)}
    return ("<!doctype html><html><head><meta charset='utf-8'><style>" + _font_css()
            + (BASE_CSS % fmt) + css
            + f"</style></head><body style='--a:{accent};--at:{pal['at']};--on-a:{pal['on_a']};"
              f"--a2:{pal['a2']};--s:{scrim:.2f}'>"
            + deco
            + (f"<img class='logo' alt='' src='{logo}'>" if logo and logo.startswith("data:image/png;base64,") else "")
            + (f"<div class='count'>{_e(counter)}</div>" if counter else "")
            + (f"<div class='prog' style='width:{max(0.0, min(1.0, progress)) * 100:.1f}%'></div>"
               if progress is not None else "")
            + (f"<div class='wrap' style='padding-top:{int(h * SPLIT_SHARE) + 56}px'>" if template == "split" else "<div class='wrap'>")
            + (f"<div class='tag'><i></i>{_e(tag)}</div>" if tag else "")
            + f"<h1 style='font-size:{head_px}px'>{_headline(headline)}</h1>"
            + ("<div class='rule'></div>" if template == "minimal" else "")
            + (f"<p style='font-size:{body_px}px'>{_e(body)}</p>" if body else "")
            + cards + cta_html + "</div>"
            + ("<div class='swipe'>Swipe &rarr;</div>" if swipe else "")
            + (FIT_JS % {"hf": HEADLINE_FLOOR_PX, "bf": BODY_FLOOR_PX})
            + "</body></html>")


def photo_size(path: str) -> tuple[int, int]:
    """(width, height) of an image via ffprobe; (0, 0) when unreadable."""
    import subprocess
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "csv=p=0:s=x", path],
                         capture_output=True, text=True, timeout=30)
    try:
        w, h = (int(x) for x in out.stdout.strip().split("x")[:2])
        return w, h
    except ValueError:
        return 0, 0


def check_photo(path: str) -> dict:
    """Resolution gate: refuse soft sources, flag merely small ones."""
    w, h = photo_size(path)
    short = min(w, h)
    if short and short < MIN_PHOTO_SHORT_SIDE:
        raise DesignError(f"photo is too small ({w}x{h}); upscale it first (short side >= {MIN_PHOTO_SHORT_SIDE}px)")
    return {"source_px": [w, h], "soft": bool(short) and short < GOOD_PHOTO_SHORT_SIDE}


TEXT_V = 0.94          # sRGB value of the light text colour (#f2efe8), as gray
SCRIM_V = 0.05         # sRGB value of the scrim colour (#0d0f0e), as gray


def _lin(v: float) -> float:
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def contrast(text_v: float, bg_v: float) -> float:
    a, b = _lin(text_v), _lin(bg_v)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def scrim_for(photo_jpeg: bytes, target: float = 6.0, band: tuple[float, float] = (0.36, 1.0)) -> dict:
    """Scrim opacity that gives the text band >= ``target`` contrast against its BRIGHTEST pixels.

    Samples the photo's grey levels in the band where text sits (90th percentile, so a bright
    patch behind a letter counts), then solves the blend ``bg*(1-a) + scrim*a`` for the
    smallest opacity that passes. Returns ``{"scrim", "contrast", "bg_p90"}``.
    """
    import subprocess
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", "pipe:0", "-vf",
         f"crop=iw:ih*{band[1] - band[0]:.3f}:0:ih*{band[0]:.3f},scale=96:-2,format=gray",
         "-f", "rawvideo", "pipe:1"], input=photo_jpeg, capture_output=True, timeout=30)
    pixels = sorted(out.stdout) if out.returncode == 0 and out.stdout else []
    bg = (pixels[int(len(pixels) * 0.9)] / 255) if pixels else 1.0
    alpha = 0.55
    while alpha < 0.97 and contrast(TEXT_V, bg * (1 - alpha) + SCRIM_V * alpha) < target:
        alpha = round(alpha + 0.02, 2)
    return {"scrim": alpha, "contrast": round(contrast(TEXT_V, bg * (1 - alpha) + SCRIM_V * alpha), 2),
            "bg_p90": round(bg, 3)}


def fit_photo(path: str, size: str, *, height_share: float = 1.0) -> bytes:
    """Cover-crop a photo to the canvas (or its top share, for split) as JPEG."""
    import subprocess
    w, h = SIZES[size]
    h = max(2, int(h * height_share) // 2 * 2)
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
        "gotoOptions": {"waitUntil": "load"},
        "waitForSelector": {"selector": "body[data-fit]", "timeout": 10000}})
    if r.status_code != 200 or not r.content.startswith(b"\x89PNG"):
        raise DesignError(f"render failed: {r.status_code}")
    return r.content


def check_layout(client, doc: str, size: str) -> dict:
    """Run the page and read what the fit script measured: {fit, head_px, body_px}.

    ``fit == "overflow"`` means text still does not fit at the minimum sizes (QC flags it).
    Best effort: any failure returns ``{"fit": "unknown"}`` and never blocks the design.
    """
    import re
    w, h = SIZES[size]
    try:
        r = client.post("/content", json={
            "html": doc, "viewport": {"width": w, "height": h, "deviceScaleFactor": 1},
            "gotoOptions": {"waitUntil": "load"},
            "waitForSelector": {"selector": "body[data-fit]", "timeout": 10000}})
        text = r.text if r.status_code == 200 else ""
    except Exception:
        text = ""
    m = re.search(r"<body[^>]*>", text)
    attrs = dict(re.findall(r'data-(\w+)="([^"]*)"', m.group(0))) if m else {}
    if "fit" not in attrs:
        return {"fit": "unknown"}
    return {"fit": attrs["fit"], "head_px": float(attrs.get("hpx") or 0), "body_px": float(attrs.get("bpx") or 0)}


def pdf_from_pngs(client, pngs: list[bytes], size: str) -> bytes:
    """One PDF page per slide, pixel-exact (LinkedIn document carousels)."""
    w, h = SIZES[size]
    pages = "".join(f"<img src='data:image/png;base64,{base64.b64encode(p).decode()}'>" for p in pngs)
    doc = (f"<!doctype html><html><head><style>@page{{size:{w}px {h}px;margin:0}}*{{margin:0}}"
           f"img{{display:block;width:{w}px;height:{h}px;page-break-after:always}}</style></head>"
           f"<body>{pages}</body></html>")
    r = client.post("/pdf", json={"html": doc, "options": {"width": f"{w}px", "height": f"{h}px",
                                                          "printBackground": True, "preferCSSPageSize": True}})
    if r.status_code != 200 or not r.content.startswith(b"%PDF"):
        raise DesignError(f"pdf failed: {r.status_code}")
    return r.content
