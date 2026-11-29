"""Autopilot: each brand with ``plan.autopilot`` fills its own review queue, one post at a time.

The human gate is unchanged: autopilot only *creates* content (status ``review``, or
``ideation`` in dry-run so it can never be approved by accident). Approval, scheduling and
publishing stay in approval.py / autoschedule.py / publisher.py.

Per run (a "autopilot" job, queued at most once an hour by the maintenance tick):

* brands are visited least-recently-served first, and each gets at most ONE new post per run,
  so one busy brand cannot starve the others (GPU, free quotas);
* a brand is skipped when: autopilot off, today is a blackout date, ``per_day`` reached, its
  review queue already holds ``max_queue`` items, or the global pause file exists;
* format (design / reel / text) follows ``plan.mix`` by deficit, pillar and network rotate
  to the least used recently, and a title too close to a recent one is rejected (one retry).

Every decision is written to ``autopilot_run`` so the Home page can say what happened and why.
"""
from __future__ import annotations

import difflib
import logging
import os
from datetime import datetime, timezone
from typing import Any, Callable

log = logging.getLogger("creator.autopilot")

PAUSE_ENV = "AUTOPILOT_PAUSED"          # "1" stops every brand (emergency switch)
RECENT = 60                              # titles compared for duplicates
SIMILAR = 0.82                           # difflib ratio above which a title is a repeat

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS autopilot_run (
  id bigserial PRIMARY KEY,
  brand_id integer REFERENCES brand(id) ON DELETE CASCADE,
  at timestamptz NOT NULL DEFAULT now(),
  outcome text NOT NULL,             -- made | skipped | failed
  detail text NOT NULL DEFAULT '',
  content_version_id uuid
)"""


STATE_SQL = "CREATE TABLE IF NOT EXISTS autopilot_state (id int PRIMARY KEY, last_run timestamptz NOT NULL)"
CLAIM_SQL = """
INSERT INTO autopilot_state (id, last_run) VALUES (1, now())
ON CONFLICT (id) DO UPDATE SET last_run = now()
 WHERE autopilot_state.last_run < now() - make_interval(secs => %s)
RETURNING last_run"""


def claim(query, execute, every_s: int) -> bool:
    """Atomically claim this run in Postgres, so restarts, extra workers or double clicks
    cannot start two runs inside ``every_s`` seconds."""
    execute(STATE_SQL, ())
    return bool(query(CLAIM_SQL, (int(every_s),)))


class SkipBrand(Exception):
    """Not an error: the brand has nothing to do this run (reason in the message)."""


def paused() -> bool:
    return (os.environ.get(PAUSE_ENV) or "").strip().lower() in ("1", "true", "yes", "on")


# ------------------------------------------------------------------ pure decisions (tested)
def check_brand(plan: dict, *, today, made_today: int, waiting: int) -> None:
    """Raise SkipBrand with a plain reason when this brand must not get a post now."""
    if not plan.get("autopilot"):
        raise SkipBrand("autopilot is off")
    if str(today) in {str(d) for d in plan.get("blackout") or []}:
        raise SkipBrand("blackout date")
    per_day = int(plan.get("per_day") or 0)
    if per_day <= 0:
        raise SkipBrand("0 posts per day")
    if made_today >= per_day:
        raise SkipBrand(f"daily target reached ({made_today}/{per_day})")
    if waiting >= int(plan.get("max_queue") or 10):
        raise SkipBrand(f"review queue full ({waiting} waiting)")
    if not plan.get("pillars"):
        raise SkipBrand("no pillars set")
    if not plan.get("networks"):
        raise SkipBrand("no networks set")


def pick_format(mix: dict, made: dict) -> str:
    """The format furthest below its target share (ties: design, reel, text)."""
    mix = {k: int((mix or {}).get(k) or 0) for k in ("design", "reel", "text")}
    if sum(mix.values()) <= 0:
        mix = {"design": 70, "reel": 20, "text": 10}
    total = sum(int(made.get(k) or 0) for k in mix) + 1
    deficit = {k: mix[k] / 100 - int(made.get(k) or 0) / total for k in mix if mix[k] > 0}
    return max(deficit, key=lambda k: (deficit[k], -("design", "reel", "text").index(k)))


def least_used(options: list[str], recent: list[str]) -> str:
    """The option used least in ``recent`` (most recent first); ties keep list order."""
    counts = {o: 0 for o in options}
    for r in recent:
        if r in counts:
            counts[r] += 1
    return min(options, key=lambda o: (counts[o], options.index(o)))


def is_repeat(title: str, recent_titles: list[str]) -> bool:
    t = " ".join(str(title).lower().split())
    return any(difflib.SequenceMatcher(None, t, " ".join(str(r).lower().split())).ratio() >= SIMILAR
               for r in recent_titles if r)


# ------------------------------------------------------------------ one brand
def make_post(brand: dict, plan: dict, history: dict, *, write: Callable[..., dict],
              create: Callable[..., str], decorate: Callable[..., None]) -> dict:
    """Write, dedupe, create and decorate one post. Returns {content_version_id, format, ...}.

    ``write(brand, pillar, network, fmt, avoid)`` -> {title, script, headline, body}
    ``create(brand, title, script, network, meta, status)`` -> content_version_id
    ``decorate(content_version_id, brand, fmt, post)`` -> design/reel/caption (best effort)
    """
    fmt = pick_format(plan.get("mix") or {}, history.get("formats") or {})
    pillar = least_used(list(plan["pillars"]), history.get("pillars") or [])
    network = least_used(list(plan["networks"]), history.get("networks") or [])
    titles = history.get("titles") or []
    post = None
    for _attempt in range(2):
        post = write(brand, pillar, network, fmt, avoid=titles[:10])
        if not is_repeat(post.get("title", ""), titles):
            break
    else:
        raise SkipBrand("only repeats of recent posts came back")
    status = "ideation" if plan.get("dry_run", True) else "review"
    meta = {"autopilot": True, "format": fmt, "pillar": pillar, "dry_run": status == "ideation"}
    cid = create(brand, post["title"], post.get("script") or post.get("body") or "", network, meta, status)
    try:
        decorate(cid, brand, fmt, post)
    except Exception as exc:  # the text post still exists; the visual can be redone from Review
        log.warning("autopilot: decorate failed for %s: %s", cid, type(exc).__name__)
        meta["decorate_error"] = type(exc).__name__
    return {"content_version_id": cid, "format": fmt, "pillar": pillar, "network": network,
            "status": status, "decorate_error": meta.get("decorate_error")}


# ------------------------------------------------------------------ default writer (LLM)
# Risky claims a post must never make. Regex fragments, matched case-insensitively with word
# boundaries; extend freely. "number followed by %" is handled separately (needs brand facts).
BANNED = [
    r"guarantee[sd]?", r"guaranteeing", r"100\s*%", r"risk[- ]free",
    r"\$", r"free money", r"get rich", r"make money fast", r"passive income",
    r"cures?", r"cured", r"diagnos(?:e|es|ed|is)", r"treats? (?:cancer|diabetes|depression)",
    r"legal advice", r"medical advice",
]
MAX_LEN = {"x": 260, "linkedin": 1200, "instagram": 600}
DEFAULT_LEN = 600
_PCT = r"(\d+(?:[.,]\d+)?)\s*%"


def _banned_re():
    import re
    parts = [(rf"(?<!\w){b}(?!\w)" if b[0].isalnum() else rf"(?:{b})") for b in BANNED]
    return re.compile("|".join(parts), re.I)


def max_len(network: str) -> int:
    return MAX_LEN.get((network or "").lower(), DEFAULT_LEN)


def clip(text: str, limit: int) -> str:
    """Cut to ``limit`` chars on a word boundary, no dangling punctuation."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if not text[limit].isspace() and " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:-–—").strip()


def check_claims(post: dict, facts=()) -> None:
    """Raise ValueError when title/script/headline carry a banned or invented claim."""
    import re
    blob = " ".join(str(post.get(k) or "") for k in ("title", "headline", "script"))
    hit = _banned_re().search(blob)
    if hit:
        raise ValueError(f"banned claim: {hit.group(0).strip()!r}")
    allowed = {n.replace(",", ".") for n in re.findall(r"\d+(?:[.,]\d+)?", " ".join(map(str, facts or ())))}
    for m in re.finditer(_PCT, blob):
        if m.group(1).replace(",", ".") not in allowed:
            raise ValueError(f"invented stat: {m.group(0)!r}")


def _plan_facts(brand: dict) -> list[str]:
    plan = brand.get("plan") or {}
    return [str(f) for f in (plan.get("facts") or []) if str(f).strip()]


def build_prompt(brand: dict, pillar: str, network: str, fmt: str, avoid: list[str]) -> list[dict]:
    tone = brand.get("tone") or "clear, friendly, specific"
    rules = ("Return ONLY JSON: {\"title\": str (max 80 chars, the hook), \"headline\": str "
             "(max 8 words, wrap ONE key word in *stars*), \"script\": str (the post text, "
             f"max {max_len(network)} chars, no hashtags)}}. No prices, no guarantees, no medical "
             "or legal claims, no made-up numbers or quotes.")
    facts = _plan_facts(brand)
    if facts:
        rules += " The ONLY numbers or statistics you may use are in these facts: " + "; ".join(facts) + "."
    else:
        rules += " Use no numbers or percentages at all."
    kit = brand.get("kit") or {}
    if kit.get("cta"):
        rules += f" End with this call to action: {kit['cta']}."
    if kit.get("tag"):
        rules += f" Brand tag line for context: {kit['tag']}."
    user = (f"Brand: {brand.get('name')}. Topic pillar: {pillar}. Network: {network}. "
            f"Format: {fmt}. Write one fresh post.")
    if avoid:
        user += " Do not repeat these recent titles: " + "; ".join(a for a in avoid if a)
    return [{"role": "system", "content": f"You write social posts. Brand tone: {tone}. {rules}"},
            {"role": "user", "content": user}]


def parse_post(text: str, network: str | None = None, facts=()) -> dict:
    import json
    import re
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("writer returned no JSON")
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError as exc:
        raise ValueError(f"writer returned bad JSON: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise ValueError("writer returned no object")
    title = " ".join(str(data.get("title") or "").split())[:120]
    if not title:
        raise ValueError("writer returned no title")
    post = {"title": title,
            "headline": " ".join(str(data.get("headline") or title).split())[:120],
            "script": str(data.get("script") or "").strip()}
    check_claims(post, facts)
    post["script"] = clip(post["script"], max_len(network) if network else 2000)
    return post


def llm_writer(chat: Callable[[list[dict]], str]) -> Callable[..., dict]:
    """Wrap a ``chat(messages) -> text`` call into the ``write`` contract of make_post.

    One retry (2 chat calls max) when the reply is unparseable or trips the claims guard."""
    def write(brand, pillar, network, fmt, avoid=()):
        msgs = build_prompt(brand, pillar, network, fmt, list(avoid))
        facts = _plan_facts(brand)
        try:
            return parse_post(chat(msgs), network, facts)
        except ValueError as exc:
            retry = msgs + [{"role": "user", "content":
                             f"That draft was rejected ({exc}). Write a different post that follows every rule."}]
            return parse_post(chat(retry), network, facts)
    return write


# ------------------------------------------------------------------ run (DB glue)
def run(*, query, execute, write, create, decorate, now: datetime | None = None,
        tz=None, runtime_paused=lambda: False) -> dict[str, Any]:
    """Visit every autopilot brand once. Never raises; returns a per-brand report."""
    report: dict[str, Any] = {"paused": paused() or runtime_paused(), "brands": []}
    if report["paused"]:
        return report
    now = now or datetime.now(timezone.utc)
    tzname = str(getattr(tz, "key", "") or "UTC")   # zoneinfo name, used by Postgres too
    today = now.astimezone(tz).date() if tz else now.date()
    execute(SCHEMA_SQL, ())
    brands = query("""
        SELECT b.id, b.name, b.tone, b.kit, to_jsonb(b) -> 'plan' AS plan,
               (SELECT max(r.at) FROM autopilot_run r WHERE r.brand_id = b.id AND r.outcome = 'made') AS served
          FROM brand b
         WHERE coalesce((to_jsonb(b) -> 'plan' ->> 'autopilot')::boolean, false)
         ORDER BY served NULLS FIRST, b.id""", ())
    for b in brands:
        if runtime_paused():
            report["paused"] = True
            break
        plan = b.get("plan") or {}
        entry = {"brand": b["name"], "outcome": "skipped", "detail": ""}
        try:
            stats = query("""
                SELECT count(*) FILTER (WHERE (meta->>'autopilot')::boolean
                                          AND (created_at AT TIME ZONE %s)::date = %s) AS made_today,
                       count(*) FILTER (WHERE status IN ('review', 'ideation')) AS waiting
                  FROM content_version WHERE brand_id = %s""", (tzname, today, b["id"]))[0]
            check_brand(plan, today=today, made_today=int(stats["made_today"] or 0),
                        waiting=int(stats["waiting"] or 0))
            recent = query("""
                SELECT title, channel, meta FROM content_version
                 WHERE brand_id = %s ORDER BY created_at DESC LIMIT %s""", (b["id"], RECENT))
            history = {
                "titles": [r["title"] for r in recent],
                "networks": [r["channel"] for r in recent],
                "pillars": [(r.get("meta") or {}).get("pillar") for r in recent],
                "formats": {},
            }
            for r in recent:
                f = (r.get("meta") or {}).get("format")
                if f:
                    history["formats"][f] = history["formats"].get(f, 0) + 1
            out = make_post(b, plan, history, write=write, create=create, decorate=decorate)
            note = f"; visual failed: {out['decorate_error']}" if out.get("decorate_error") else ""
            entry.update(outcome="made", detail=f"{out['format']} for {out['network']} ({out['pillar']}){note}",
                         content_version_id=out["content_version_id"])
        except SkipBrand as s:
            entry["detail"] = str(s)
        except Exception as exc:  # one brand failing never stops the others
            entry.update(outcome="failed", detail=f"{type(exc).__name__}: {str(exc)[:160]}")
            log.warning("autopilot: brand %s failed: %s", b["name"], entry["detail"])
        try:
            execute("INSERT INTO autopilot_run (brand_id, outcome, detail, content_version_id) "
                    "VALUES (%s, %s, %s, %s)",
                    (b["id"], entry["outcome"], entry["detail"][:300], entry.get("content_version_id")))
        except Exception:
            pass
        report["brands"].append(entry)
    return report
