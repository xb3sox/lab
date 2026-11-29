"""Background-photo picker for autopilot "photo" designs: free sources only, fail closed.

``pick_photo(query, brand_id=...)`` walks a ladder and returns the first usable photo as an
``asset`` row (so ``POST /creator/design`` can take it as ``photo_asset_id``), or ``None`` when the
caller should fall back to the text-only "bold" template.

Default ladder: ``("stock", "cloudflare")``
  1. ``stock``      -- ``stock.search`` + ``stock.import_asset`` (Pexels, then Pixabay; keys required).
  2. ``cloudflare`` -- ``cloudgen.cloudflare_image`` (Workers AI FLUX schnell, free tier) only when
                       ``cloudgen.configured("cloudflare")``.
  3. ``None``.

Never used: ComfyUI (would start/need the GPU container) and any provider whose metadata in
``providers.py`` is not free (``cost_hint`` not starting with "free"). Such names in a custom
ladder, and names with no lane here, are skipped without being called.

Cool-down: a 429 / quota error puts that source in ``COOLDOWNS`` (source -> epoch until) for
``COOLDOWN_SECONDS``; it is skipped until then. ``now`` and the cool-down mapping are injectable.
No key is ever put in a URL, message or return value.
"""
from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Iterable, MutableMapping

import cloudgen
import provenance
import providers
import stock
from db import WS, tx

log = logging.getLogger("photos")

DEFAULT_LADDER: tuple[str, ...] = ("stock", "cloudflare")
COOLDOWN_SECONDS = 3600.0
#: source -> epoch seconds until which it is skipped. Module level on purpose (shared by
#: requests in one process); tests pass their own mapping or clear this one.
COOLDOWNS: dict[str, float] = {}

#: Names that must never run, whatever the caller's ladder says.
NEVER = frozenset({"comfyui"})
_STOCK_PER_PAGE = 5

_INSERT_ASSET_SQL = (
    "INSERT INTO asset (brand_id, prompt, file, width, height) "
    "VALUES (%s, %s, %s, %s, %s) RETURNING id"
)
_SET_BRAND_SQL = "UPDATE asset SET brand_id = %s WHERE id = %s"


class _Quota(Exception):
    """A source answered 429 / quota exhausted; ``source`` is the cool-down key."""

    def __init__(self, source: str):
        super().__init__(source)
        self.source = source


def _is_quota(error: BaseException) -> bool:
    text = str(error).lower()
    return "429" in text or "quota" in text or "rate limit" in text


def is_paid(source: str) -> bool:
    """True when ``source`` is forbidden: explicit NEVER, or registry metadata says it costs money."""
    if source in NEVER:
        return True
    for row in providers.describe():
        if row.get("id") == source:
            return not str(row.get("cost_hint") or "").lower().startswith("free")
    return False


def _cooling(source: str, now: float, cooldowns: MutableMapping[str, float]) -> bool:
    until = cooldowns.get(source)
    if until is None:
        return False
    if now >= until:
        cooldowns.pop(source, None)
        return False
    return True


def _credit(row: dict) -> str:
    who = str(row.get("photographer") or "").strip()
    return who or "unknown"


def _attach_brand(asset_id: int, brand_id: int) -> None:
    """Tag the imported stock asset with the brand (import_asset only takes a brand name)."""
    try:
        with tx(WS) as cur:
            cur.execute(_SET_BRAND_SQL, (brand_id, asset_id))
    except Exception as error:  # cosmetic; never lose the photo over it
        log.info("photos: brand tag failed (%s)", type(error).__name__)


def pick_stock(rows: list[dict]) -> dict:
    """Among the results: prefer portrait/square photos whose short side is >= 1080 px
    (sharp at 1080x1350), then the largest short side; ties keep the provider's order."""
    def score(r):
        w, h = int(r.get("width") or 0), int(r.get("height") or 0)
        short = min(w, h)
        return (short >= 1080, h >= w, short)
    return max(rows, key=score) if rows else rows[0]


# --------------------------------------------------------------------------- lanes
# A lane is ``fn(query, brand_id, now, cooldowns) -> dict | None``.
def _lane_stock(query: str, brand_id: int, now: float,
                cooldowns: MutableMapping[str, float]) -> dict | None:
    for provider in stock.PROVIDERS:
        if _cooling(provider, now, cooldowns):
            continue
        try:
            rows = stock.search(provider, query, "photo", _STOCK_PER_PAGE)
            if not rows:
                continue
            best = pick_stock(rows)
            imported = stock.import_asset(provider, {**best, "query": query})
        except stock.StockUnavailable:
            continue  # no key for this provider: not an error, just not on the ladder
        except stock.StockError as error:
            if _is_quota(error):
                cooldowns[provider] = now + COOLDOWN_SECONDS
            log.info("photos: %s failed (%s)", provider, type(error).__name__)
            continue
        _attach_brand(imported["asset_id"], brand_id)
        return {"asset_id": imported["asset_id"], "source": provider,
                "licence": imported["licence"], "credit": _credit(best)}
    return None


def _lane_cloudflare(query: str, brand_id: int, now: float,
                     cooldowns: MutableMapping[str, float]) -> dict | None:
    if not cloudgen.configured("cloudflare"):
        return None
    seed = int(now) % 2_147_483_647
    try:
        data, ext = cloudgen.cloudflare_image(query, seed=seed)
    except cloudgen.CloudUnavailable:
        return None
    except cloudgen.CloudError as error:
        if _is_quota(error):
            cooldowns["cloudflare"] = now + COOLDOWN_SECONDS
        log.info("photos: cloudflare failed (%s)", type(error).__name__)
        return None
    if ext not in (".png", ".jpg", ".webp"):
        return None
    media = stock.media_dir()
    media.mkdir(parents=True, exist_ok=True)
    name = f"photo_cf_{brand_id}_{seed}_{uuid.uuid4().hex[:8]}{ext}"  # never overwrite
    (media / name).write_bytes(data)
    with tx(WS) as cur:
        cur.execute(_INSERT_ASSET_SQL, (brand_id, query, name, None, None))
        row = cur.fetchone()
        asset_id = int(row["id"] if isinstance(row, dict) else row[0])
        provenance.record_asset(cur, asset_id, model="cloudflare-flux-1-schnell",
                                licence="lab-owned", prompt=query)
    return {"asset_id": asset_id, "source": "cloudflare", "licence": "lab-owned",
            "credit": "AI generated (Cloudflare Workers AI)"}


#: ladder name -> lane. Tests monkeypatch entries; unknown names are skipped.
LANES: dict[str, Callable[..., dict | None]] = {
    "stock": _lane_stock,
    "cloudflare": _lane_cloudflare,
}
#: cool-down keys covered by each lane; a lane whose sources are all cooling is skipped.
_LANE_SOURCES: dict[str, tuple[str, ...]] = {
    "stock": tuple(stock.PROVIDERS),
    "cloudflare": ("cloudflare",),
}


def pick_photo(query: str, *, brand_id: int, ladder: Iterable[str] | None = None,
               now: float | None = None,
               cooldowns: MutableMapping[str, float] | None = None) -> dict | None:
    """Return ``{asset_id, source, licence, credit}`` for the first working rung, else ``None``."""
    text = " ".join(str(query or "").split())[: stock.MAX_QUERY_CHARS]
    if not text:
        return None
    stamp = time.time() if now is None else float(now)
    book = COOLDOWNS if cooldowns is None else cooldowns
    for name in (DEFAULT_LADDER if ladder is None else tuple(ladder)):
        lane = LANES.get(name)
        if lane is None or is_paid(name):
            continue
        sources = _LANE_SOURCES.get(name, (name,))
        if all(_cooling(s, stamp, book) for s in sources):
            continue
        try:
            result = lane(text, int(brand_id), stamp, book)
        except _Quota as quota:
            book[quota.source] = stamp + COOLDOWN_SECONDS
            continue
        except Exception as error:  # a broken rung must never break autopilot
            if _is_quota(error):
                for s in sources:
                    book[s] = stamp + COOLDOWN_SECONDS
            log.info("photos: lane %s failed (%s)", name, type(error).__name__)
            continue
        if result:
            return result
    return None


__all__ = ["pick_photo", "COOLDOWNS", "COOLDOWN_SECONDS", "DEFAULT_LADDER", "LANES", "is_paid"]
