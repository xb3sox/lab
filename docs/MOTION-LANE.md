# MOTION-LANE — sound and beat for the motion lane, and what was rejected

The lab's weakest lane is "move": `docs/CONTENT-PLAN.md` still says *assembly — ffmpeg; Remotion
once templates exist*, and `apps/content-factory/motion.py` is provisional cloud wiring with no
keys. This document records the motion/sound shortlist decision and the two adapters that
shipped with it.

Nothing new is containerised: no new service, no new image, no new published port, no CVE-ledger
entry. The **existing** content-factory image does gain `librosa` on the next rebuild — that is the
~450 MB the beat lane costs; the sfx half needs none of it.

| Item | Status | Where |
|---|---|---|
| Openverse audio (free SFX + music beds) | **shipped**, no dependency; routes appear after an image rebuild | `apps/content-factory/sfx.py` |
| Beat grid + beat detection | **shipped**; `grid()` is dependency-free, `analyze()` needs `librosa` (same rebuild) | `apps/content-factory/beat.py` |
| Manim (formula/chart scenes) | **not installed** — planned, on-demand CLI, never a service | below |
| Remotion (assembly lane) | **not installed** — already in `PLAN.md`, its official skills pointer below | below |
| 8 motion style/prompt repos | **not installed** — skill layer, links below | below |
| three.quarks, react-postprocessing, Tweakpane, EffectCraft, WhisperX | **rejected** | below |

## What shipped

### 1. `sfx.py` — Openverse audio (the "sound" half of a scene)

`https://api.openverse.org/v1/audio/` is free, needs **no key** for anonymous use, and aggregates
Freesound, Jamendo and Wikimedia Commons. Two verbs, the same fail-closed shape as `stock.py`:

* `search(query, per_page)` returns candidate rows and downloads nothing (`GET /creator/sfx/search`).
* `import_asset(result)` downloads one chosen row into `MEDIA` as
  `sfx_<provider>_<uuid>.<ext>` and writes asset row + provenance + usage entry in one
  transaction (`POST /creator/sfx/import`). Only `result["id"]` is used: the licence, provider,
  title, filetype and URL are re-fetched from `GET /v1/audio/<id>/`, so a hand-built request body
  cannot record rights metadata the item does not have.

Licence mapping is **closed on purpose**: `provenance.LICENCES` can only record a fixed set, so
this lane accepts `cc0`/`pdm` → `cc0` and `by` → `cc-by` and drops BY-SA, BY-NC, BY-ND, BY-NC-SA,
BY-NC-ND. A clip whose licence the lab cannot describe is a clip it must not import. The request
already asks for `license=cc0,pdm,by`; the local check is defence in depth.

Download guards (the URL comes from an untrusted API response): `https` only, no userinfo, no
explicit port, host must be one of `freesound.org` / `jamendo.com` / `wikimedia.org` (whole-label
suffix match), `Content-Type` must be `audio/*` or a generic `application/octet-stream`, body
capped at 25 MB, streamed to a uniquely named `.part` sibling, published with `os.replace` only
**after** the transaction commits (a failed rename undoes its rows). `urllib` follows redirects and
forwards headers while doing it, so two layers apply: a redirect handler strips `Authorization` the
moment the origin changes (scheme + host + port), and the **final** URL is re-checked — a CDN answer
that bounces to `169.254.169.254`, `localhost` or any non-CDN host is refused, and an API redirect
off `api.openverse.org` is reported.

Env (both blank = anonymous, which works; a **half**-configured pair fails loudly):

```powershell
OPENVERSE_CLIENT_ID=      # optional: raises the rate limit
OPENVERSE_CLIENT_SECRET=  # optional: same pair
```

Verified against the live API on 2026-11-21 (anonymous, from this host): `q=rain on a window`
returned 3 Freesound rows, all `cc-by`, `audio/mpeg` on `cdn.freesound.org`, 3.2 MB / 3.2 MB / 21.7 MB previews -- the largest is still inside the 25 MB cap.

### 2. `beat.py` — cut on the beat

* `grid(bpm, seconds, offset=0)` is **pure arithmetic**: no import, no file, no GPU. Returns
  `{bpm, interval, beat_count, beats, bar_starts, bars, truncated}`. The route
  (`POST /creator/beat` with `{"bpm": 120, "seconds": 30}`) appears once the image is rebuilt; the
  function itself works in any Python with the repo on its path.
* `analyze(name)` detects tempo + onsets with **librosa** for one file under `MEDIA`
  (`POST /creator/beat` with `{"file": "music_ab12.flac"}`). `librosa` is in
  `requirements.txt`, so the rebuild installs it. **Before** that rebuild the route does not exist
  at all (404, and `/app/sfx.py`/`/app/beat.py` are absent from the container); the
  `BeatUnavailable` → 503 path is only reachable if the dependency is ever removed from the image.
  It never guesses a tempo, and no `res_type` is pinned: `kaiser_fast` would route through
  `resampy`, which librosa does not install, and every 44.1 kHz file would fail to decode.

Path rules: a *name* relative to `MEDIA` only — absolute paths, `..`, blank names and non-audio
suffixes are refused, and the resolved file must stay inside `MEDIA`.

**Activating both lanes** — done 2026-11-21 01:14 (`content-factory` recreated on
`content-factory:0.1.0` @ `sha256:417e551d…`, 1.12 GB). The routes only exist in a rebuilt image
(the container does not bind-mount its source, and `apps/content-factory/Dockerfile` must `COPY`
the two modules, which it now does):

```powershell
# the umbrella `apps` project (it `include`s content-factory/compose.yaml); do NOT run this from
# compose\apps\content-factory -- that path is a different compose project and the container name clashes
docker compose --project-directory C:\lab\compose\apps up -d --build content-factory
# +~490 MB of numpy/scipy/sklearn wheels for the beat lane; the sfx half needs none of it
```

Per `AGENTS.md`, a rebuild that adds packages means refreshing the image's row in
`docs/SECURITY-SCAN.md` — the lane adds no new container and no new Caddy site, but it does change
what is inside one image.

### 3. Dashboard surface — `GET /creator/sound`

Both lanes are reachable from the dashboard (2026-11-21), one page, one nav entry **Sound**:

* **Sound effects & music beds** — a GET search form, one card per result with a playable CDN
  preview (`<audio preload="none">`), the licence badge, the source page, and an import form that
  posts to `POST /creator/sfx/import-form`. **The form carries only `{"id": …}`**: the licence,
  provider and URL are re-read from `GET /v1/audio/<id>/`, so the page cannot record rights the
  item does not have. Import → `303 ?msg=sfx` (or the item page with `?msg=attached`).
* **Beat grid** — one GET form, two modes: a file name under MEDIA (a `<datalist>` of the audio
  assets already imported, analysed with librosa) or a known BPM + span (pure `beat.grid`). File
  wins when both are filled. The result renders bpm/interval/beats/bars (or duration/sample rate)
  and the first 32 beat or bar marks; nothing is stored.

Layering, deliberately: the page composes the adapters and renders what they return — it holds no
licence rule, no validation and no write. Typed adapter failures become a `.banner.err`; an absent
`sfx`/`beat` module degrades to "not installed"; a dead database renders the standard
"not connected" banner instead of a 500. `beat.ANALYZE_LOCK` keeps the CPU decode to one file at a
time because the page makes that path reachable by any visitor. Tests:
`apps/content-factory/test_creator_ui.py` (fastapi/psycopg stubs, fake adapters, 21 tests).

## Not installed, on purpose

**Manim** (`github.com/ManimCommunity/manim`) — good fit for formula/chart scenes on CPU, but it
is a CLI with a LaTeX/cairo stack: a multi-GB image for an occasional job. Keep it an on-demand
`run --rm` invocation against a pinned image, never a service, and only when a brief actually needs
a rendered equation. No compose block exists for it and none is planned until that happens.

**Remotion** — the assembly lane `PLAN.md` already names. It needs Node in the content-factory
image, so it is a build decision, not a config toggle. Pointer worth reading first:
`github.com/remotion-dev/skills` (official video skills for coding agents) — it is a skill for
whoever writes the Remotion template, not a runtime dependency.

## The 18-item shortlist: what was adopted, what is a skill, what is noise

"Skill layer" means the repo is a prompt/technique library for an agent, not a service this lab
can host. Links only — **nothing from this list is installed**; clone into `~/.agents/skills/`
when a task actually needs it, and note that `reanimate` overlaps the `reverse-any-video` skill
already installed.

| Repo | What it is | Verdict |
|---|---|---|
| `NiazMorshed2007/reanimate` | rebuild an animation frame by frame from a reference | skill layer (overlaps `reverse-any-video`) |
| `LottieFiles/motion-design-skill` | timing/easing like a trained animator | skill layer — best of the batch for feel |
| `Vincentwei1021/mg-styles-15` | 15 motion styles, one prompt each | skill layer |
| `alchaincyf/huashu-art-motion` | paintings that move, 35 art styles | skill layer |
| `alexgreensh/anidoodle` | doodles and loops in code | skill layer |
| `Leonxlnx/cinetic` | launch films straight from code | skill layer |
| `Tejashmakwana/motionmaxxing` | prompt set for designer-level motion | skill layer |
| `EL4CTEO/blender-skills` | Blender tricks for an agent | skill layer (Blender itself: no spare GPU) |
| `Alchemist0823/three.quarks` | particle system | **rejected** — npm lib for a canvas app this lab does not have |
| `pmndrs/react-postprocessing` | post-processing for three.js | **rejected** — same |
| `cocopon/tweakpane` | parameter sliders | **rejected** — same |
| `storytold/effectcraft` | Rust compositor | **rejected** — no consumer, no lane |
| `m-bain/whisperX` | word-level timestamps | **rejected for now** — needs GPU headroom the 1060 does not have; `whisper.cpp` already burns SRT |
| `FFmpeg/FFmpeg` | encode/output | **already have** — `render.py` drives it |
| `ManimCommunity/manim` | formulas to animation | planned CLI, above |
| `remotion-dev/skills` | official Remotion agent skills | pointer for the planned lane |
| `librosa/librosa` | beat detection | **adopted** — `beat.py` (rebuild to activate) |
| `api.openverse.org/v1/` | free sounds and music | **adopted** — `sfx.py` |

## Verify

```powershell
cd C:\lab\apps\content-factory
python -m unittest test_sfx test_beat -v      # 79 tests, hermetic (fake urlopen, fake librosa, fake DB)
```

After the rebuild (routes exist only in a rebuilt image — the container does not bind-mount source):

```powershell
# anonymous Openverse search (token from D:\lab-data\exports\app-basic-auth.txt)
curl.exe -s -H "x-api-key: <factory token>" "https://factory.lab.internal/creator/sfx/search?q=rain&per_page=3"
# beat grid, no librosa needed
curl.exe -s -X POST -H "x-api-key: <factory token>" -H "content-type: application/json" `
  -d '{"bpm":120,"seconds":30}' https://factory.lab.internal/creator/beat
# lane status (auth=anonymous, beat.available=false until the rebuild)
curl.exe -s -H "x-api-key: <factory token>" https://factory.lab.internal/creator/providers
```

`docs/QUICKSTART.md` stays the operator walkthrough; this file is the motion/sound decision log.
