# CONTENT — pipeline, approval, publish, operator walkthrough

The CreatorOS Lite content/product system: pipeline, approval, publish, render, music and report; its review notes, the content plan, and the operator quickstart from create to go-live.

**Contents** — Pipeline · Decisions · Operator quickstart 

## Pipeline — CreatorOS Lite, single now and tenant-shaped later

Decision (2026-11-16): build the single-user product in the lab first, with tenant columns from day
one. Multi-tenant later is a **migration, not a rewrite**, if four invariants hold.

### Shipped — week 1 (2026-11-16)

Branch `agent/creatoros-lite-week1`. Modules in `apps/content-factory/`: `db.py` (tenant-scoped
helper, GUC-pinned, zero RLS), `creator_schema.py` (11 tables + 4 `asset` columns, idempotent DDL),
`jobs.py` (Postgres queue worker, `FOR UPDATE SKIP LOCKED`, backoff, 5-attempt cap), `creator_ui.py`
(5 read-only pages). Wired into `main.py` startup; image rebuilt; Dockerfile copies the modules.

Evidence: 29 DDL statements applied as role `factory` (tables owned by `factory`); `/creator/health`
returns `schema: ready`; `/creator`, `/pipeline`, `/assets`, `/cost` → 200 (~10 KB each) with the
greyed "not connected" block and no `<script>`; unauthenticated → 401; job smoke test: `noop` →
`done`, failing handler → retried with backoff and stored error; `lint.ps1` clean; `selftest.ps1`
8/8 PASS.

Next: week 2 — approval page with snapshot hash, outbox, publication state machine, Buffer
publish adapter (Postiz was later dropped).

### Shipped — week 2 (2026-11-16)

Same branch, commit after `25c3e27`. New modules: `approval.py` (canonical snapshot hash, request/
decide/expire, `is_valid` recomputes the hash so any content edit invalidates the approval, stale
sweep), `publisher.py` (Buffer GraphQL adapter that fails closed without `BUFFER_TOKEN`, honest
dry-run adapter, publication state machine scheduled→dispatching→processing→confirmed/failed/unknown,
`jobs.register("publish", …)`), `creator_ui.py` extended with approve/reject forms and
`/creator/approvals`. `main.py` wires a self-arming `maintenance` job (approval expiry every 5 min,
one chain across restarts) and imports `publisher` so the real handler replaces the stub.

Evidence (live container): `PUBLISH_DRY_RUN=1`; POST `/creator/approve/{id}` → 303 `?msg=approved`;
approval row `approved` with snapshot `497c4242…`; `is_valid` true, then **false after a title edit**
(invalidation proven); publication `scheduled` → dry-run publish → `state=processing`,
`provider_id=dryrun:…`, never `confirmed`; `/creator`, `/pipeline`, `/approvals` render the approval
UI; unit tests 122/122 PASS (`python -m unittest test_approval test_publisher`); `lint.ps1` clean;
`selftest.ps1` 8/8 PASS.

Next: week 3 — real publishing path (Buffer key; Postiz was later dropped), content creation routes, provenance
columns written by the render pipeline.

### Shipped — week 3 (2026-11-16)

Same branch. New modules: `creator_api.py` (POST `/creator/content`, POST `/creator/schedule/{id}`,
GET `/creator/content[/{id}]`), `dispatch.py` (`create_publication` gated on `approval.is_valid`,
`dispatch_due` with `FOR UPDATE SKIP LOCKED` + a jobs-existence guard so a publication can never be
double-enqueued, `cancel_publication`), `provenance.py` (`record_asset`, `prompt_sha256`,
`missing_provenance`, `backfill_local_assets`). `main.py` mounts the API router, folds
`dispatch_due()` into the self-arming maintenance tick (each sweep isolated so a failure never breaks
the chain), and writes provenance on every `/generate-image` asset.

**Designs (2026-11-23): `POST /creator/design`** — ads, feed posts and stories are HTML templates
(`design.py`, templates `bold` | `photo`, sizes `feed` 1080×1350 / `story` 1080×1920 / `square`)
rendered to PNG by `browserless`. Exact text, vendored OFL fonts (`fonts/`, embedded, no network),
same input = same `workflow_sha256`. Body: `brand, template, size, headline` (`*word*` = accent),
`body, tag, cta, footer, stats` (≤3 `[value,label]`), `accent` (hex), `photo_asset_id` (required for
`photo`: a Z-Image/stock/own product asset). Lands as a pending asset (`recipe=design-<t>@1`).
`content_version_id` attaches the PNG to that draft (empty `headline` = the draft's title, `body` =
its first sentence). Photos are cover-cropped to the canvas by ffmpeg before inlining.
Reel twin: `apps/reels/ad-bold/` (HyperFrames, 1080×1920, 8 s; `npm run render`).
**Brand kit:** `POST /brands {name, tone, kit:{accent, footer, tag, cta, logo_asset_id}}` stores
design defaults on the brand (`brand.kit` jsonb); `/creator/design` uses them for any field the
request leaves empty, and puts the logo (from `logo_asset_id`) top-right.
SDXL is no longer used for designs (its `ad-still` tag was dropped); it stays for photos/characters.

Evidence (live container): create → approve → schedule → `dispatch_due` enqueued 1 → worker
`state=processing`, `provider_id=dryrun:…`, publish job `done`, all in one run; 309 hermetic tests
pass (`test_approval`, `test_publisher`, `test_dispatch`, `test_provenance`, `test_creator_api`);
`lint.ps1` clean; `selftest.ps1` 8/8 PASS. Provenance backfill for pre-existing assets is not run yet
— call `provenance.backfill_local_assets(CKPT)` once.

Next: week 4 — Buffer key (real publish), render job wired to ComfyUI/ffmpeg, dashboard create/schedule
forms, weekly report.

### Shipped — week 4 (2026-11-16)

`creator_ui.py` gained the "New content" form on `/creator` and per-card Schedule forms on
`/creator/pipeline` (only for review content with a valid approval; invalidated approvals say so),
flash messages `created`/`scheduled`. `report.py` adds `summary`, `render_text`, `send_telegram`
(absent env -> honest False), and a self-arming weekly `report` job; `main.py` seeds exactly one
report chain at startup. `scripts/creator-selftest.py` is the repeatable end-to-end check.

Evidence: pages render both forms (all six channels, UTC label); startup log shows
`report: next report queued for 2026-11-23`; job table holds one `report` queued 7 days out, one
maintenance tick queued; `CREATOROS SELFTEST PASSED` (15/15); 356 hermetic tests; `lint.ps1` clean;
`selftest.ps1` 8/8 PASS.

Known limits: publish time is entered in **UTC** (Riyadh is UTC+3); publishing is dry-run until a
Buffer key exists; real Telegram reports need `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` in the
content-factory environment.

Next: Buffer key (real publish), render job wired to ComfyUI/ffmpeg, report surfaced on the dashboard.

### Round 2 — local media lane (2026-11-16)

Services from the plan are now real, not recommendations:

- **Kokoro TTS** (`compose/apps/tts`, container `tts`): CPU, digest-pinned
  `hwdsl2/kokoro-server@sha256:f4d8160c…`, 2.04 GB, internal only (`expose 8880`), healthcheck,
  313 MB model-cache volume, Kuma monitor #16. Verified: 5.85 s of WAV in 2.17 s wall, 1.45 GiB RAM.
- **ffmpeg 7.1.5** added to the content-factory image (the one non-Python runtime dep).
- **`render.py`**: content → Kokoro voiceover → ffmpeg 1080×1920 slideshow → MP4 + PNG thumbnail,
  provenance asset row (`ffmpeg+kokoro`, `lab-owned`) and a `usage_entry` render row in one
  transaction; idempotent via `meta.render`; `POST/GET /creator/render/{id}`.
- **`providers.py` + `GET /creator/providers`**: the honest registry of the recommended services —
  local first (kokoro, comfyui), free GPU (Modal, Kaggle), paid (kie, WaveSpeed, Fish), stock
  (Pexels, Pixabay), publish (Buffer). Live status: kokoro + comfyui configured; the rest show
  `configured: false` until their env keys exist. Env names only, never values.
- Also fixed: `GET /media/renders/{name}` (the flat media route rejects slashes).

Evidence: `CREATOROS SELFTEST PASSED` **26/26** (adds providers, TTS, render, ffprobe, ledger and
provenance checks); rendered MP4 verified `h264 1080x1920` + `aac`, 240 KB, 2.7 s, served
`200 video/mp4`; 456 hermetic tests; `lint.ps1` clean (14 compose files); `selftest.ps1` 8/8.

Still blocked on owner: Buffer key (real publish), platform developer apps, Modal/Kaggle/kie/
WaveSpeed/Fish/Pexels keys (the registry turns them on the moment they exist). Not deployed yet:
ACE-Step music (needs a GPU lane build), report panel on the dashboard.

### Round 3 — system surface + music (2026-11-16)

- **Dashboard complete**: `/creator/report` (7/30-day window, real `report.summary`), `/creator/provider-status`
  (all 11 services, configured badges), `/creator/item/{id}` (content detail, approval, publications, render
  video preview, learning form); nav + flash `learning`.
- **Learning notes**: `learning.py` + `POST /creator/learning`; notes appear in the weekly report.
- **Stock**: `stock.py` (Pexels/Pixabay) — search + import with CDN allowlist, 25 MB cap, provenance +
  licence; fails closed with a typed error naming the env var.
- **Music is live through ComfyUI, no new service**: ACE-Step v1 (7.17 GiB all-in-one checkpoint,
  native nodes) → `POST /creator/music` returns a FLAC, writes an asset row (`ace-step-v1-3.5b`,
  `lab-owned`) and a `usage_entry`; idempotent per request hash; shares the one GPU lock with images.
  Measured: 10 s audio = 32 s warm / 106 s cold at 5.4–5.7 GB VRAM; workflow committed as
  `compose/heavy/workflows/ace-step-music.json`.
- **`docs/OPERATIONS.md`** is the audit of every recommended service and the exact env var that
  turns it on.

Evidence: 691 hermetic tests; live music run `200` (892,909 B FLAC, provenance + ledger, second call
`reused: true`); report/provider/item pages `200`; `CREATOROS SELFTEST PASSED` 26/26; `lint.ps1`
clean; `selftest.ps1` 8/8.

### Round 4 — captions, stock surface, music bed (2026-11-16)

- **Captions** (`caption.py`, local LLM `local-fast` via LiteLLM): caption/hashtags/alt text with
  per-channel clamping (X 280), one bounded repair retry, stored in `content_version.meta.copy`;
  `POST /creator/caption` (JSON) and `/creator/caption-form` (dashboard). Measured ~33–49 s per call.
- **Dashboard**: `/creator/stock` search page (provider not-configured banner until keys exist),
  item actions for music / asset attach / captions / render, `meta.copy` and `meta.render_meta.music`
  rendered on the item page.
- **Render music bed**: `enqueue_render(..., music_asset_id|music_brief, music_seconds)`; voice is the
  master, bed mixed at 0.15 via `amix`, `meta.render_meta.music` recorded. Bug found in live
  verification (the attached bed was also used as a slide → ffmpeg exit 8) and fixed with a
  regression test (`_resolve_images` excludes the bed by id, path and audio suffix).
- **Adapters**: `providers.py` ace_step now honest via `COMFY_URL`; `caption` added to
  `/creator/providers`.

Evidence: 849 hermetic tests; live MP4 with bed (h264 1080×1920 + aac, 221,406 B, mean −34.1 dB vs
−90.3 dB without a bed), `meta.render_meta.music` populated; captions stored from the real local
model; stock page renders the not-configured banner; `lint.ps1` clean; `selftest.ps1` 8/8.

### Round 5 — upscale, reconciliation, one-command proof (2026-11-16)

- **Image upscale** (`upscale.py`, Real-ESRGAN x4 through ComfyUI, no new service): 768→3072 in
  ~3–12 s at ~2.3 GB VRAM peak, model 63.94 MiB on `D:`, provenance + usage + idempotent reuse.
  A live bug was caught: ComfyUI cached the whole graph, so `SaveImage` was replayed and the
  reported filename did not exist → 502 phantom success. Fixed with a unique `filename_prefix` per
  request plus a regression test; the error text now tells an operator to retry.
- **Publication reconciliation** (`reconcile.py`): the 5-minute maintenance tick now reads provider
  status for `processing` rows, skips `dryrun:` ids in SQL (never falsely confirms a rehearsal), and
  ages `processing` rows older than 24 h to `unknown`. `GET /creator/publications/summary` exposes
  counts. Live: a fake `buf:` row was read, a `dryrun:` row skipped, summary correct.
- **Local-time scheduling**: a naive `due_at` (browser `datetime-local`) is now Asia/Riyadh local,
  not UTC (`SCHEDULE_TZ` / per-request `tz` override). Live: `2026-11-18T09:00` → `06:00Z`.
- **One command proves the setup**: `scripts/system-selftest.ps1` runs 8 checks (containers, lint,
  change gate, CreatorOS E2E, provider registry, schema, backup freshness, report chain) and exits 1
  on the first failure; a forced psql failure was demonstrated to stop at check 6.

Evidence: **988 hermetic tests**; live upscale `200` (3072×3072, 7,667,957 B, `reused: true` second
call); reconcile `checked=1 dryrun=1` with dry-run untouched; `system-selftest: all 8 checks PASS`;
`lint.ps1` clean; `selftest.ps1` 8/8.

### Round 6 — subtitles + owner go-live kit (2026-11-16)

- **Burned-in subtitles** (`subtitles.py` + render integration): the voice WAV is transcribed by the
  local Whisper server (`/v1/audio/transcriptions`), cleaned into an SRT (cue split ≤ 2 lines, cap
  200 cues/4000 chars), written atomically to `MEDIA/renders/<cid>.srt`, and burned in through
  libass (`FontSize=8, MarginV=25` measured for a 1080×1920 frame). Default ON; any ASR/filter
  failure falls back to an unsubtitled MP4 and records the error in `meta.render_meta.subtitles`
  instead of failing the job. Image now ships `libass9` + `fonts-dejavu-core`.
- **Owner go-live kit** (`scripts/go-live-check.ps1`): 13-lane table, the dry-run warning that a
  token alone does not start real publishing (`PUBLISH_DRY_RUN=0` + rebuild), registry cross-check
  (env vs `configured`), `.env` keys that never reached the process, `-Require` hard gate.
- **Env pass-through**: every owner lane name is now interpolated by the content-factory compose
  file, and `.env.example` documents all keys, so injecting a secret is a one-line edit + rebuild.

Evidence: 1,053 hermetic tests; live render via HTTP produced `subtitles: {file, segments: 2,
chars: 94}` with the SRT matching the script word-for-word and a 370 KB MP4; frame diff at the first
cue showed 2.96% non-black pixels in the subtitle band vs 0% without subtitles; `go-live-check`
reports `4 of 13 lanes ready` and now confirms every lane name is passed through;
`system-selftest: all 8 checks PASS`; `lint.ps1` clean.

### Round 7 — last lane, operator docs, CVE refresh (2026-11-16)

- **Lipsync (Hedra) wired, PROVISIONAL**: `lipsync.py` (asset validation, upload → generation →
  poll 900 s → download, provenance + ledger, idempotent), provider `hedra_lipsync`, route
  `POST /creator/lipsync/{asset_id}`, compose pass-through `HEDRA_API_KEY`/`HEDRA_API_URL`.
  Fail-closed verified live (503 naming the env var; 400 on missing audio id). The API shape is
  documented from public docs and has **never been called with a real key** — `docs/MEDIA.md`
  lists the nine assumptions and the first-call probe.
- **Operator quickstart** (`docs/CONTENT.md`): 60-second flow, page tour, verified API cookbook,
  file locations/backup coverage, three verification commands, 8-row troubleshooting, go-live
  checklist. It encodes an important ordering rule found while writing it: **attach assets before
  approving** (the approval snapshot hashes `asset_ids`), otherwise the schedule call returns 422.
- **CVE ledger refreshed** for the 23-image platform: **158 CRITICAL (120 fixable) / 4162 HIGH**;
  `content-factory` is 1/0/281 (ffmpeg+libass+fonts chain) and `tts` 1/0/291, both the same no-fix
  libxml2 `CVE-2026-6653`. AGENTS/PLAN baselines updated.

Evidence: 1,152 hermetic tests; `/creator/providers` includes the lipsync row (`provisional: true`);
lipsync route 503/400 paths live; scan report `D:\lab-data\reports\trivy\20261116-0853\`;
`lint.ps1` clean; `system-selftest.ps1` 8/8.

### Round 8 — cloud motion (provisional) + media retention (2026-11-16)

- **Cloud motion adapter** `motion.py` (kie Kling 3.0, WaveSpeed Seedance 2.5), PROVISIONAL and
  fail-closed: text-to-video from a prompt; image-to-video only with an explicit public `image_url`
  (both providers reject base64 input and the lab is Tailscale-only, so a local still cannot be
  fetched — refused with a clear error before any DB read or network call). Documented request
  shapes, status vocabularies and prices now come from the official docs (links in
  `docs/MEDIA.md`): Kling $0.0755/s at 720p std, Seedance $0.18/s at 480p / $0.36/s at 720p.
  The earlier `$0.07/s` hint was stale — corrected in the provider registry too.
- **Media retention** `retention.py`: conservative reference scan (asset rows, content meta, job
  payloads, publication URLs, SRT stems), dry-run by default, per-run limit, never deletes
  referenced files or directories, fails closed if the reference scan itself fails; weekly
  `cleanup` job re-arms itself, plus `GET /creator/retention` and a dry-run-by-default cleanup
  route. The two smoke files from earlier rounds were removed by hand.
- Routes: `POST /creator/motion`, `GET /creator/retention`, `POST /creator/retention/cleanup`;
  `/creator/providers` now carries a `motion` section with both lanes' capabilities and real prices.

Evidence: 1,300 hermetic tests; live `motion` 503 naming `KIE_API_KEY`; `/creator/providers.motion`
reports `provisional: true`, `image_base64: false`; retention plan `scanned 8 / referenced 6 /
orphans 0`, dry-run `deleted 0`, `days=-5` → 400; `cleanup` job queued for 2026-11-23;
`lint.ps1` clean; `system-selftest.ps1` 8/8.

### Round 9 — QA hardening (2026-11-16)

Three independent QA agents attacked the deployed system (API/security, pipeline/data,
ops/jobs/scripts/docs). Everything they found was fixed and verified live; **1,316 tests**, all five
gates green.

**HIGH**
- **Duplicate job chains.** `_maintenance_tick` re-armed unconditionally and any stray
  `enqueue("maintenance", …)` became a permanent extra 5-minute chain — three chains were running
  (36 ticks/h instead of 12). Fixed: `jobs.enqueue_if_absent()` (advisory-lock + existence check,
  self-excluded so a tick still queues its successor), `prune_duplicate_chains()` at startup and on
  every tick, and all `_ensure_*` use the singleton enqueue.
- **No recovery for orphaned `running` jobs.** A restart mid-job left a row `running` forever
  (`locked_at` was never written). Fixed: claims stamp `locked_at`, `recover_stale_running()` requeues
  or fails stale rows at startup, and `/health` now returns worker liveness/queue counts (503 when the
  worker is dead or its beat is stale).
- **Slow lanes blocked the whole server.** `POST /creator/music`, `/caption`, `/caption-form`,
  `/lipsync` and the stock import form called blocking HTTP/polling on the asyncio loop: one music
  request made every other route time out. Fixed with `run_in_threadpool`.
- **Live API token in container logs.** `selftest.ps1` probed `/rag/stats?token=<real token>`; uvicorn
  logged the URL. Fixed with a decoy token (verified: token absent from logs after rebuild).

**MEDIUM**
- Negative/zero asset ids on upscale/lipsync → 500; now 400.
- `urn:uuid:` path ids were accepted by `UUID()` then bound raw → 500; `_uuid_text` now canonicalises.
- NUL byte in title → DataError → 503; control chars and non-string scalars are now 422; media NUL
  paths are 404.
- **`retryable=False` was ignored by the queue**: a permanent render error retried 5× over ~30 min.
  Handlers' flag is now honoured (terminal immediately), with regression tests.
- Worker liveness invisible → added to `/health` (and a stale beat fails the healthcheck).
- Doc drift: QUICKSTART said 11 providers / 13 lanes (now 12/14); stale backup-hours claim removed.
- `go-live-check.ps1` now exits 2 with a clear message when docker is not on PATH.

**LOW / accepted**
- Transient TTS audio is now deleted after a successful render (was leaking ~200 KB per render).
- Orphan `.srt` companions and historical jobs referencing deleted content are left to retention /
  accepted as history; six orphan `.srt` files were removed during the pass.
- `HEAD` on GET routes returns 405 (no HEAD mirror); stock import now also accepts `provider` in the
  body; music `seconds=abc` returns a typed message.

Evidence: `system-selftest` 8/8, `lint` clean, `selftest` 8/8, go-live 4/14 advisory; 15 live QA
regression checks + 4 extra passed; provider registry and queue invariants re-checked; tree clean.

**First real publish (2026-11-16, after the owner added `BUFFER_TOKEN` + `PUBLISH_DRY_RUN=0`).**
The Buffer adapter was rewritten against the real GraphQL schema (`createPost(input: CreatePostInput!)`,
`PostActionSuccess.post`, `channels(input:{organizationId})`, channel resolved by service or
`BUFFER_CHANNEL_ID`/`BUFFER_CHANNEL_<PLATFORM>`). A full create → approve → schedule → dispatch ran
live: publication `scheduled` → `processing` → `confirmed` with `provider_id` and a LinkedIn
`external_url`; readback returned `published`. `deletePost` is refused for this account, so a live
test post must be removed in the Buffer UI. Lane status: buffer **READY** (go-live 5/14).

### Four invariants that make the SaaS port cheap

1. **`workspace_id` on every tenant-owned table**, set server-side. No tenant id from the client, ever.
2. **All DB access through one helper** (`db.query(ws, sql, params)`) — the single place RLS later goes.
3. **No client-trusted identity**; the request resolves a principal (now a basic-auth user, later OIDC sub).
4. **Jobs in Postgres**, not in a workflow engine — tenant context travels with the row.

### Stack (free/OSS only)

| Layer | Now (lab) | Why | SaaS swap |
|---|---|---|---|
| UI | Server-rendered HTML pages in content-factory | One app, no React build | keep, or Next.js shell |
| API | FastAPI `/v1` endpoints, Zod-equivalent pydantic | Already running | keep |
| Jobs | `jobs` table + one Python poll worker (FOR UPDATE SKIP LOCKED) | No Temporal, no Redis | same worker on ECS |
| DB | Postgres + FTS (pgvector only when needed) | One store | RDS, same schema |
| Auth | Caddy basic auth (existing `auth.caddyfile`) | Single user | OIDC adapter (Cognito or Keycloak) |
| Publish | Buffer free + MCP (3 ch × 10); more channels need a paid Buffer plan | No developer apps needed | same adapters |
| AI | LiteLLM → Ollama, Groq/OpenRouter `:free` fallbacks | $0 | same adapter, paid snapshot |
| Media | ffmpeg/Remotion local; SDXL/Kokoro/ACE-Step local; Wan on Modal $30 + Kaggle | $0 | media worker container |
| Storage | `D:\lab-data` + Garage S3 (signed URLs) | Owned | S3 |
| Monitoring | Kuma + Telegram + canaries | Already wired | CloudWatch/OTel |
| Provenance | `assets` table: model, prompt, licence, source URL, hash | Required for rights | same |

### Data model (9 tables, adopted from the CreatorOS doc)

`workspace`, `content_version`, `approval`, `publication`, `signal`, `asset`, `commercial_event`,
`learning_note`, `usage_entry` + `jobs`, `outbox`, `deletion_request`.

Keep as **columns/rows**, not services:
- `approval.snapshot_hash` + `expires_at`; dispatch rechecks hash, mode, pause, connection.
- `publication.state ∈ {scheduled, dispatching, processing, confirmed, failed, unknown}`; confirmed
  only after provider readback. Never re-upload on unknown.
- `outbox` row + `attempt` row before any side effect (idempotency key 409 on mismatch).
- `usage_entry`: reserve → settle, integer minor units.
- `deletion_request` + tombstone; 7-day backup retention, offsite later.

### Multi-tenant migration (only when a paying customer exists)

1. Enable `FORCE ROW LEVEL SECURITY`, non-owner app role, tx-local tenant GUC — one week.
2. Swap basic auth for OIDC (Cognito if AWS, Keycloak if self-hosted) — one week.
3. Per-tenant storage prefixes + signed-URL checks — days.
4. Plan/entitlement caps + per-tenant usage dashboards — days.
5. AWS port: RDS + ECS + S3 + ALB. **Schema unchanged**, so this is infra, not redesign.

### Scope v1 (the mock, made honest)

**In:** Command Center (real counts) · Content Pipeline (ideation→approval→scheduled) · Opportunity
score (heuristic, labelled) · Assets + Rights · Cost per post · Publish via Buffer MCP.
**Greyed, explicitly "not connected":** reach/followers/revenue charts, inbox replies. (Autopilot
shipped 2026-11-23, see Autopilot below.)

### Build order

| Week | Work | Done when |
|---|---|---|
| 1 | Migration for the 12 tables; `db.query` helper; jobs worker; dashboard v0 read-only on real rows | Page renders real pipeline data |
| 2 | Approval page with snapshot hash; publish outbox → Buffer MCP; publication state machine | One post approved → scheduled → confirmed via readback |
| 3 | Opportunity heuristic (SearXNG+RAG), assets+rights, cost meter, weekly report | Report delivered; provenance 100% |

### Non-goals

Temporal, Cognito, RLS (until tenant #2), Kafka/K8s/OpenSearch/ClickHouse/Redis, Next.js/NestJS,
multi-user roles, generated-video-in-UI until the pipeline exists, fake metrics of any kind.

---

### Auto-scheduler (2026-11-22)
`autoschedule.py`, run by the 5-minute maintenance tick: every content version that is in `review`,
has a valid human approval and no live publication gets the next free slot (`AUTO_SCHEDULE_SLOTS`,
default `09:00,18:00`; `AUTO_SCHEDULE_DAYS` default `1-7`; zone `SCHEDULE_TZ`), one post per channel
per slot, at least 30 min ahead so it can be cancelled. `dispatch.create_publication` re-checks the
approval, so a draft edited after approval is never scheduled. `GET /creator/autoschedule` shows the
config. Publishing is live since 2026-11-23 (`PUBLISH_DRY_RUN=0`, Buffer); every post still needs the
human approval above. Emergency stop: `PUBLISH_DRY_RUN=1` in `compose/apps/content-factory/.env`, then
recreate content-factory.

### Autopilot (2026-11-23)
`autopilot.py`, run by the same 5-minute tick, at most once per `AUTOPILOT_EVERY_S` (default 3600).
A Postgres claim (`autopilot_state`) stops duplicate runs across processes. Each brand with
`plan.autopilot=true` gets at most one new post per run, up to `plan.per_day` per local day
(`SCHEDULE_TZ`) and while fewer than `plan.max_queue` posts wait. The writer (`AUTOPILOT_MODEL`,
default `local-fast`) is checked for banned claims and per-network length; near-repeats of the last 60
posts are skipped. Visuals use free sources only (Pexels → Pixabay → Cloudflare Workers AI), never
ComfyUI or a paid lane. `plan.dry_run=true` (the default) stores `ideation`, which cannot be approved.
Every post still lands in Review; nothing publishes without a human. Each run is logged in
`autopilot_run` (`GET /creator/autopilot/log`); `POST /creator/autopilot/run` forces one.
`autoclean.py` archives (never deletes) autopilot drafts left in review more than 7 days.
Stop everything: `AUTOPILOT_PAUSED=1` in the factory `.env`, then recreate content-factory.
Text posts need `plan.buffer_channels` per brand: with more than one brand and no mapping, publishing
fails closed.

### Telegram one-tap approval (2026-11-23)
`tgapprove.py` (`TELEGRAM_APPROVE`, default `1`): each new autopilot post is sent to the owner chat
with Approve / Reject buttons. Only `TELEGRAM_CHAT_ID` can decide; button data is HMAC-signed and
single-use; the decision goes through the same approval path as the web buttons.

### Web app at `/app/` (2026-11-23)
`apps/factory-web` (Vite, React, TypeScript, Tailwind v4, shadcn/ui) is built inside the factory
image and served by `spa.py` at `https://factory.lab.internal/app/`, behind the same `cf_token`
cookie. Pages: Home, Review, Brands, Design, Assets, Pipeline; data from `webapi.py`
(`/api/home`, `/api/review`). The old `/creator` pages stay. Cookie-authenticated writes must be
same-origin (`Origin`/`Referer` = `Host`), else 403; `x-api-key` callers are exempt.
Develop with sample data: `npm --prefix apps/factory-web run dev:mock` (port 5173, `/app/`);
tests: `npm --prefix apps/factory-web test`. Look: warm neutrals, ink buttons, one moss accent for
"needs you"; no card grids, glow, blur or entrance animations.

## Decisions

Two 2026-11-16 records, kept for the reasoning only: the design review (what to keep, what to change)
and the content plan of record. Reference material is above and below; nothing here is current state.

### Design review

Reviewed 2026-11-16. Source: the pasted "Technical Design" (all architecture provisional).
Verdict: **unusually rigorous spec, and the wrong thing to build first for a solo lab.** Adopt it as
the SaaS target architecture; build the vertical slice in `C:\lab` first.

#### Keep (genuinely strong)

- **Approval snapshot hash + dispatch linearization point.** Approve exact snapshot, recheck after
  pause/expiry, immutable permit — this is the correct answer to autopilot risk and better than most
  shipped tools.
- **Processing vs Confirmed vs Unknown** for uploads, with readback and no blind re-upload. Rare and right.
- **Outbox + durable attempt before side effect**, idempotency key 409 on payload mismatch.
- **Usage reserve/settle ledger** and integer minor units with parent-locked refunds.
- **Explicit non-claims**: no SLA, no 24/7, no provider-log deletion without evidence, no legal
  opinion. That honesty is the document's best feature.
- **Defer list** (Kafka, K8s, OpenSearch, ClickHouse, Redis, vector service) — correct restraint.

#### Change

1. **ADR-004 kills the product.** "Owned-media templates, no generative video" contradicts the
   dashboard's "Generate Video" and your whole lab direction. Split it: creation stays generative
   (the lab pipeline); CreatorOS is the publish/approve/learn layer. Or the mock is wrong — pick one.
2. **Cost floor contradicts the budget.** Temporal Cloud + Cognito + ECS/ALB/CloudFront + RDS +
   CloudWatch + Secrets Manager ≈ **$200–400/mo before a single user**. Your current target is
   $25/mo. Either the lab is a prototype and the SaaS is funded later, or this architecture is over-scoped.
3. **Multi-tenant RLS in alpha.** Keep `workspace_id` columns from day one; switch on `FORCE ROW
   LEVEL SECURITY` at tenant #2, behind negative tests. Doing it in the first slice adds SQL
   complexity with zero security benefit at one user.
4. **Temporal Cloud in alpha.** The lab no longer runs Temporal (it existed only for Postiz, removed 2026-11-23). Use the outbox +
   a poll worker for the first slice; adopt managed Temporal when approval signals and retries are
   proven, not before.
5. **YouTube-only alpha vs a 5-network mock.** The doc is disciplined; the mock is not. Align the
   UI to the real capability matrix: alpha = YouTube upload + drafts + CSV ledger + manual replies.
   Grey out everything else with "not connected", never fake charts.
6. **Eval gate is release-gated, not build-gated.** 100 authored cases before any model call will
   stall the slice. Use 20 smoke cases during build, 100 before external release.
7. **Missing: unit economics and the Autopilot permission matrix.** Add cost/post (AI tokens, render
   minutes, storage) and per-capability autonomy (draft/reply/publish/optimize) enforced server-side —
   the mock's single slider is unsafe.
8. **Missing: design tokens/UX spec.** The document has no information architecture for the dashboard
   you mocked; add it, or the first UI will drift.

#### Reconciliation

| Area | Lab slice (now) | CreatorOS (later) |
|---|---|---|
| Tenancy | single workspace, tenant columns present | RLS + memberships + Cognito |
| Workflow | n8n + outbox + poll | Temporal Cloud |
| Data | existing Postgres | RDS + pgvector |
| Media | local ffmpeg/Remotion workers | sandboxed media worker |
| Publish | Buffer MCP, YouTube | provider adapters |
| AI | Ollama local + adapter interface | OpenAI adapter, pinned snapshot |
| Money | manual/CSV | same ledger schema |

Share one domain model — the entity list in the design (workspace, brain_version, content_version,
approval, publication, commercial_event, learning_note, audit_event, usage_entry) is good enough to
use in the lab unchanged.

#### Sequencing

1. **Slice 1 (lab, 2 weeks):** dashboard v0 + pipeline + approval + provenance + one real YouTube or
   Buffer post. Prove the loop.
2. **Gate 1:** 10 approved posts, zero take-downs, ≤$25 spend, provenance complete.
3. **Slice 2 (lab):** commercial CSV ledger + learning notes + weekly report on real outcomes.
4. **Gate 2:** observed demand (someone pays or a client asks) — only then port to AWS/CreatorOS.
5. **Slice 3 (SaaS):** RLS, Cognito, Temporal, deletion machinery, eval gate — in that order.

#### Decisions taken

1. Is CreatorOS a single-user product (lab) or a paid multi-tenant SaaS? Everything downstream depends on this.
2. Does AI video creation belong in CreatorOS, or beside it? (ADR-004 says no; the mock says yes.)
3. What is the willingness to fund ~$300/mo cloud before revenue — or is the lab the product?

---

### Content plan

Status: plan of record, 2026-11-16. Supersedes the chat threads on tools, free tiers and relay.
Runs inside the existing self-hosted lab (`C:\lab`); no new platform, no SaaS dashboard.

#### Principle

Free compute you own > free UIs you scrape. Local for anything recurring; free GPU credit for
video; paid API only for hero shots. Every asset carries provenance and licence. Nothing publishes
without human approval.

#### Stack of record

| Layer | Tool | Cost |
|---|---|---|
| Orchestration | n8n (`work`) + content-factory (`apps/content-factory`) | $0 |
| Text | Ollama via LiteLLM; Groq / OpenRouter `:free` / GitHub Models as fallbacks | $0 |
| Stills | ComfyUI SDXL (local); free raster lanes Together FLUX-schnell → Cloudflare Workers AI → SiliconFlow | $0 |
| Motion drafts | **Modal Starter $30/mo credits** running Wan 2.2 + Fun-Camera; **Kaggle** T4×2 (30 h/wk) batch | $0 |
| Motion finals | kie (Kling 3.0 std, $0.07/s); WaveSpeed Seedance 2.5 ($0.18/s) heroes only | $0–18/mo |
| Voice | Kokoro (local, Apache); Fish S2 Pro API for hero VO ($15/M chars ≈ 1.5¢/min) | ~$1/mo |
| Music/SFX | ACE-Step 1.5 (local, MIT) + Freesound | $0 |
| Upscale/interpolation | SeedVR2, RIFE (local) | $0 |
| Captions | Whisper (local; Groq Whisper for speed) | $0 |
| Assembly | ffmpeg; Remotion once templates exist | $0 |
| Stock | Pexels (200/h) → Pixabay | $0 |
| Publish | **Buffer free + official MCP** (3 channels, 10 queued each); more channels need a paid Buffer plan | $0 |
| Engagement | Echoia free trial → build inbox routes into content-factory | $0 |
| Analytics | Umami + Metricool (read-only) → weekly n8n report to Telegram | $0 |

Deliberately absent: second workflow engine (Activepieces), second vector DB, extra chat UI,
Higgsfield subscription (buy one month to extract Marketing Studio templates, then cancel),
self-hosted Fish S2 Pro weights (research licence), Flux Kontext (non-commercial), any browser
relay except the optional Kling adapter in `docs/ARCHITECTURE.md`.

#### Pipeline

1. Brief — SearXNG + content-factory `/rag/ask` + Twenty CRM.
2. Script — Ollama; Groq/OpenRouter fallback. Prompt compiler translates one brief into
   model-specific prompts (camera codes for Wan, presets for Kling) to cut retries.
3. Stills — SDXL locally, free raster lanes, hero stills via WaveSpeed ($0.01).
4. Motion — Wan 2.2 Fun-Camera on Modal (drafts, Apache 2.0) → Kling 3.0 via kie for finals.
5. Voice — Kokoro; Fish for hero lines.
6. Music — ACE-Step; SFX from Freesound.
7. Assembly — ffmpeg/Remotion, RIFE + SeedVR2 upscale, Whisper captions.
8. Approval — content-factory `/review`; human approves every post.
9. Publish — Buffer MCP (more channels need a paid Buffer plan). Never watermarked or non-commercial output.
10. Report — weekly Telegram; monthly licence/provenance audit.

#### Build order

| Phase | Work | Done when |
|---|---|---|
| **0 (week 1)** | Accounts (Modal, Kaggle, kie, Pexels, Buffer, Fish). Postgres `assets` + `relay_sessions` tables: model, prompt, licence, source URL, hash | One stock image and one Fish VO recorded with full provenance; keys in env, ACL-locked |
| **1 (week 2)** | Local media lane: Kokoro + ACE-Step as `compose/apps`, heavy stack, GPU-serialised | One 30 s VO + one 60 s track through the API; `lint.ps1` clean |
| **2 (week 3)** | Free render farm: Modal Wan 2.2 Fun-Camera workflow + Kaggle T4 job template; n8n triggers both | One camera-move clip (≤ 5 s) rendered on Modal, one on Kaggle, both logged |
| **3 (week 4)** | Pipeline v1: brief → still → motion → assembly → approval → Buffer MCP publish | One post published end-to-end, approved before send |
| **4 (month 2)** | Brand LoRA trained on Kaggle; Remotion template library; Echoia inbox; SeedVR2 | LoRA reproduces house style; 10 templates; one DM answered with approval |

Every add: digest-pinned image · `expose:` only · data under `D:\lab-data` · backup entry ·
Kuma monitor · `lint.ps1` + `selftest.ps1` + compose `config --quiet` green before any restart.

#### Cost

| Item | Monthly |
|---|---|
| Local + Modal credits + Kaggle + free raster lanes | **$0** |
| kie finals (≈20 clips × $0.35) | $7 |
| Heroes (≈5 × $0.90) + stills + hero VO | $6 |
| **Total** | **≈$13 (cap $25)** |

#### Rules

- Human approves every publish; autonomy is production, not release.
- Provenance row for every asset; licence snapshot required; no watermarked or non-commercial output.
- Free tiers are auditions; finals come from Apache/MIT local models or paid APIs.
- One tool per job; no second workflow engine, vector DB or chat UI.
- No scraping to farm quotas, no account rotation, no automating client accounts.
- Only the Kling adapter is ever allowed in the relay (see `docs/ARCHITECTURE.md`); AI Studio, Suno and
  Ideogram stay manual or paid.

#### Blocked on the owner

1. TikTok/YouTube/Pinterest posting → needs a paid Buffer plan or a free-channel swap.
2. Buffer account + API key/MCP connection → unblocks publishing today.
3. Modal, Kaggle, kie, Pexels, Fish accounts; $25/mo cap approval.
4. Approval policy: every post human-approved, or auto-publish low-risk formats only.
5. Existing lab blockers: first-run UI setups, offsite backup drive, Tailscale ACLs/MFA.

#### Definition of done (30 days)

10 approved posts published via Buffer, 100% with provenance rows, ≤$25 spent, zero take-downs,
one weekly report delivered, and the render farm rerunning unattended from n8n.

---

## Operator quickstart

One owner, one Windows host (`C:\lab` = repo, `D:\lab-data` = data), one workspace. This is the
shortest path from nothing to a published short on the system that is actually running. Every URL,
route and JSON shape below was exercised against the live lab on 2026-11-16 (`content-factory`
healthy, `tts` healthy, `comfyui` up); calls that change the lab are marked **write** and were not
fired during verification.

Every "blocked on a key" fix is the same three steps: add the env var to
`C:\lab\compose\apps\content-factory\.env` → `docker compose --project-directory
C:\lab\compose\apps\content-factory up -d --build` → `pwsh -File C:\lab\scripts\go-live-check.ps1`
(names it lane by lane). **Publishing is real as of 2026-11-16** (`BUFFER_TOKEN` set,
`PUBLISH_DRY_RUN=0`): a due publication is posted to the matching Buffer channel (LinkedIn,
Instagram, X are connected; a channel with no Buffer connection fails closed with a clear error).
Stock is **not configured** (no `PEXELS_API_KEY`/`PIXABAY_API_KEY`); everything else is ready.

### 0. Before the first click

**Auth.** Everything except `/health` and `/health/comfy` needs `x-api-key: <API_TOKEN>` or the
`cf_token` cookie with the same value; without it you get `401 {"detail":"unauthorized"}`. The token
is in `C:\lab\compose\apps\content-factory\.env` (`API_TOKEN`) and is passed into the container by
`compose.yaml`. In a browser: DevTools → Application → Cookies → `https://factory.lab.internal` →
add `cf_token` = that value, path `/`. There is no login page (`?token=` was removed).

Load it into PowerShell without printing it:

```powershell
$env:CF_TOKEN = (docker exec content-factory printenv API_TOKEN).Trim()
$H = @{ 'x-api-key' = $env:CF_TOKEN }
```

`https://factory.lab.internal` resolves to `127.0.0.1` here and the Caddy root CA is already trusted
in `Cert:\CurrentUser\Root`, so `Invoke-RestMethod` works as-is. `curl.exe` needs `--ssl-no-revoke`
(Windows schannel cannot check revocation for the private CA):

```powershell
curl.exe -s --ssl-no-revoke -H "x-api-key: $env:CF_TOKEN" https://factory.lab.internal/creator/health
```

**Times.** Dashboard `datetime-local` fields and API `due_at` values without an offset are
**Asia/Riyadh local (UTC+3)** — `2026-11-18T09:00` is stored as `06:00Z`. An explicit offset
(`…+02:00`, `…Z`) is converted as-is, never shifted.

### 1. The 60-second version

1. Open <https://factory.lab.internal/creator> (Command Center). Counts are real rows only; a clean
   lab shows zeros: posts in pipeline, awaiting approval, scheduled, published, spend this month.
2. **Create** — "New content": title, script, channel (youtube / instagram / tiktok / linkedin / x /
   threads) → "Create for review". The version enters the pipeline with status `review`.
3. **Attach images first** — open the item page (`/creator/item/{id}`; a pipeline card's title links
   there) → "Attach an asset" with an asset id from the Assets page. A render needs ≥ 1 image.
   Do this before approving: the approval snapshot hashes title, script, channel and `asset_ids`,
   so attaching after approval invalidates it. (Stock search is the other image source but has no
   key today.)
4. **Optional** — item page: "Generate music" (brief + seconds, ACE-Step on the ComfyUI GPU; the bed
   is attached automatically) and "Generate captions" (local `local-fast` LLM, ~33–49 s, stored in
   `content_version.meta.copy`; it does not change the approval hash). Upscaling is API-only.
5. **Approve** — review card on `/creator` or `/creator/pipeline` → "Approve". The decision
   freezes the snapshot for 24 h. Edit or attach anything afterwards and scheduling answers
   `approval is missing, expired or the content changed` — press Approve again for a fresh snapshot.
6. **Render** — item page → "Queue render". Subtitles are burned in by default; "Music asset id" is
   optional. The block shows `rendering`, then the MP4 (h264 + aac, 1080×1920). Rendering is not
   gated on approval — only publishing is.
7. **Watch it** — the item page plays the MP4. File:
   `D:\lab-data\media\content-factory\renders\<content_version_id>.mp4`; URL
   `/media/renders/<content_version_id>.mp4`.
8. **Schedule** — same review card on `/creator/pipeline`: "Publish at (local time — Asia/Riyadh)" →
   Schedule. A `publication` row is created `scheduled`; the 5-minute maintenance tick dispatches
   due rows.
9. **Publish** — no button: when `due_at` passes, the dispatcher re-checks the approval and enqueues
   a `publish` job. With `PUBLISH_DRY_RUN=1` the honest dry-run adapter leaves the publication at
   `processing` with `provider_id=dryrun:…` forever — never `confirmed`. Real publishing needs
   `BUFFER_TOKEN` **and** `PUBLISH_DRY_RUN=0` plus a rebuild (section 7).

`scripts/creator-selftest.py` runs this chain (create → approve → schedule → dispatch → dry-run
publish → TTS/ffmpeg render) through the real HTTP API and deletes its own rows afterwards.

### 2. Page-by-page tour

| Page | URL | What it is for |
|---|---|---|
| Command Center | `/creator` | KPI row (pipeline, awaiting approval, scheduled, published, spend this month), "New content" form, pipeline snapshot, greyed panels. |
| Pipeline | `/creator/pipeline` | Kanban by `content_version.status` (ideation / producing / review / scheduled). Review cards carry approve/reject; an approved card gets the schedule form. |
| Approvals | `/creator/approvals` | Decision history: status, first 12 chars of `snapshot_sha256`, expires, decided, note. Expired rows cannot be decided. |
| Assets | `/creator/assets` | Provenance first: model, licence, source URL, prompt. A missing licence is labelled `not recorded`. |
| Stock | `/creator/stock` | Pexels/Pixabay search + import with licence and source page. Today: "not configured — set `PEXELS_API_KEY` / `PIXABAY_API_KEY`". |
| Cost | `/creator/cost` | Our own usage ledger: integer minor units by currency, this month + latest 40 entries. Provider invoices are not connected. |
| Report | `/creator/report` | 7- or 30-day (`?days=30`) real-row summary: pipeline, approvals, publications, settled spend, top learnings. |
| Providers | `/creator/provider-status` | All 12 lanes grouped by job with a `configured` badge read from env **names** only. Today 3 of 11 are configured. |
| Item | `/creator/item/{id}` | One version: script, approval, publications, render video, `meta.copy` captions, music metadata, and the action forms (music, attach asset, captions, render, learning note). |
| Health (JSON) | `/creator/health` | `{"ok","db","db_ok","workspace_id","schema","counts","missing","errors"}` — footer link "health JSON". |

**"not connected"** is literal: the panel has no data source in this build, so it stays dark — no
sample charts, no estimates, no placeholder numbers. The Command Center greys out Reach & followers,
Revenue, Inbox replies and Autopilot for that reason; the cost page is our ledger, not invoices.

### 3. API cookbook

All examples use `$H` from section 0. **write** = mutates the lab.

```powershell
$F = 'https://factory.lab.internal'
## 1. create content (write) -> {"content_version_id":"…"}   (a browser form post gets 303 instead)
$cid = (Invoke-RestMethod -Method Post -Uri "$F/creator/content" -Headers $H -ContentType 'application/json' `
  -Body (@{ title = 'Quickstart smoke'; script = 'One vertical short.'; channel = 'youtube' } | ConvertTo-Json)).content_version_id

## 2. approve (write; dashboard route, answers 303, not JSON)
curl.exe -s -i --ssl-no-revoke -X POST -H "x-api-key: $env:CF_TOKEN" -d "note=" "$F/creator/approve/$cid"
## HTTP/1.1 303 See Other, Location: /creator?msg=approved   (failure: ?msg=error&detail=…)

## 3. schedule (write) -> {"publication_id":"…","state":"scheduled"}
Invoke-RestMethod -Method Post -Uri "$F/creator/schedule/$cid" -Headers $H -ContentType 'application/json' `
  -Body (@{ due_at = '2026-11-18T09:00' } | ConvertTo-Json)   # local time; omit due_at = as soon as possible
## 422 {"detail":"approval is missing, expired or the content changed"} when the snapshot no longer matches

## 4. queue a render (write) -> {"job_id":"…"}
## body: force, music_asset_id, music_brief, music_seconds (default 30), subtitles (default ON)
Invoke-RestMethod -Method Post -Uri "$F/creator/render/$cid" -Headers $H -ContentType 'application/json' `
  -Body (@{ force = $true; subtitles = $true } | ConvertTo-Json)

## 5. render status (read). Keys are always present; found=false for an unknown id.
Invoke-RestMethod -Uri "$F/creator/render/$cid" -Headers $H
## {"content_version_id","found","title","status","render","render_status","render_error",
## "render_meta","music","subtitles","rendered","path","url"}
## rendered:true only while meta.render is set AND the file exists; subtitles = {file,segments,chars,
## language} or {"error":"…"} after a graceful fallback, null when disabled/never rendered.

## 6. upscale an image asset 4x (write, GPU, ~3–12 s) -> {"asset_id","file":"upscale_<id>_4x.png","width",
## "height","seconds","model":"RealESRGAN_x4plus.pth","licence":"lab-owned","source_asset_id",
## "source_file","reused","scale":4,"url"}   add ?force=true to re-run instead of reusing
Invoke-RestMethod -Method Post -Uri "$F/creator/upscale/6" -Headers $H

## 7. caption / hashtags / alt text (write when content_version_id is sent; ~33–49 s)
Invoke-RestMethod -Method Post -Uri "$F/creator/caption" -Headers $H -ContentType 'application/json' `
  -Body (@{ content_version_id = $cid } | ConvertTo-Json)
## -> {"content_version_id","caption","hashtags":["#…"],"alt_text","model":"local-fast"}
## send {"script":"…","channel":"x"} instead to get copy back without saving it

## 8. music bed (write, GPU: 10 s ≈ 32 s warm / ≈106 s cold; seconds 1–300)
Invoke-RestMethod -Method Post -Uri "$F/creator/music" -Headers $H -ContentType 'application/json' `
  -Body (@{ brief = 'warm lofi hip hop, 85 bpm, dusty drums'; seconds = 10 } | ConvertTo-Json)
## -> {"asset_id","file":"music_<12hex>.flac","licence","model":"ace-step-v1-3.5b","seconds","reused","url"}

## 9. publications summary (read) — exact live shape:
Invoke-RestMethod -Uri "$F/creator/publications/summary" -Headers $H
## {"scheduled":0,"dispatching":0,"processing":0,"confirmed":0,"failed":0,"unknown":0,"total":0,
## "processing_dryrun":0,"processing_missing_provider":0,"processing_stale":0,"oldest_processing_at":null}

## 10. provider registry (read) — configured booleans and env names, never values
Invoke-RestMethod -Uri "$F/creator/providers" -Headers $H
## {"jobs":["tts","music","image","video","stock_image","stock_video","publish"],
## "providers":[{"id","job","kind","env_required","configured","licence","cost_hint","notes"},…],
## "stock":{…},"music":{…},"caption":{…},"upscale":{…}}
```

### 4. Where the files land

Container `/media` = `D:\lab-data\media\content-factory`.

| Path | What |
|---|---|
| `D:\lab-data\media\content-factory\renders\<cid>.mp4` | the short (h264 + aac, 1080×1920) |
| `…\renders\<cid>.png` / `<cid>.wav` / `<cid>.srt` | thumbnail, Kokoro voice, Whisper transcript burned in |
| `…\upscale_<asset_id>_4x.png` | 4x upscale |
| `…\music_<12hex>.flac` | ACE-Step bed |
| `…\stock_<provider>_<id>.<ext>` | imported stock still |
| `…\cf_*.png` | images generated by `POST /generate-image` |
| `…\tts-smoke.wav`, `…\music-smoke.flac` | old manual smoke files, safe to delete |
| `D:\lab-data\media\comfyui\{music,upscale}\` | ComfyUI scratch outputs, not deliverables |
| Postgres `factory` | `asset` rows (model/licence/source/prompt hash), `content_version.meta`, approval/publication/jobs rows |

Backups: the nightly `lab-backup` scheduled task writes `pg-*.sql.gz` (a `pg_dumpall` of every
database), volume tars, and `dir-content-factory-*.tar.gz` — a tar of the whole media directory, so
renders, upscales, music and stock are covered. Retention is 7 days, local only (no offsite copy yet).
Not backed up: `D:\lab-data\models` (SDXL, ACE-Step, Real-ESRGAN — re-downloadable) and the TTS
model-cache volume (`tts_ttsdata`, re-downloads on start).

### 5. The three verification commands

| Command | What it proves |
|---|---|
| `pwsh -File C:\lab\scripts\system-selftest.ps1` | 8 gated checks: containers healthy, `lint: clean`, change gate, CreatorOS E2E (real render, dry-run publish), provider registry, 11 schema tables, backup < 26 h, report chain. Stops at the first FAIL with exit 1; `-SkipLabGate` skips lint + change gate. |
| `pwsh -File C:\lab\scripts\go-live-check.ps1` | The 14-lane owner checklist: lane / state / env needed / next action, the dry-run warning, env-vs-registry cross-check. Advisory exit 0; `-Require buffer` (or `-Require buffer,pexels`) is a hard gate (exit 1). Today it prints `4 of 13 lanes ready` and `exit 1` for `-Require buffer`. |
| `Get-Content C:\lab\scripts\creator-selftest.py -Raw \| docker exec -i content-factory python -` | The CreatorOS end-to-end check through the real HTTP API, DB, Kokoro TTS and ffmpeg; prints `PASS` lines and `CREATOROS SELFTEST PASSED`, then deletes everything it created. It mutates the DB temporarily, so run it deliberately. |

### 6. Troubleshooting

| Symptom | Exact check | Fix |
|---|---|---|
| Render never appears | `docker exec postgres psql -U postgres -d factory -c "select kind,status,attempts,left(last_error,80) from jobs where kind='render' order by created_at desc limit 3;"`; `docker logs content-factory --tail 40` | Read `last_error`: no `asset_ids` → attach an image; TTS/whisper/ffmpeg error → check `http://tts:8880/health`, `http://whisper-asr:9000/health`, then re-queue with `{"force":true}`. A failing job gets up to 5 attempts with backoff, so fix the cause first. |
| Subtitles missing | `GET /creator/render/{cid}` → `subtitles` is `null` (disabled/never ran) or `{"error":"…"}`; check `D:\lab-data\media\content-factory\renders\<cid>.srt`; `docker exec content-factory python -c "import urllib.request;print(urllib.request.urlopen('http://whisper-asr:9000/health').read().decode())"` | Bring `whisper-asr` up, then re-render with `{"force":true}`. The MP4 is still produced when ASR/filter fails — the error is recorded, never a failed job. |
| Music slow / GPU OOM | First music after an image batch is cold (~106 s for 10 s of audio) — not a failure. Check `http://comfyui:18188/system_stats` (`vram_free`) via the content-factory container; peak measured 5.4–5.7 GB of 6 GB | Lower `seconds` (10 → 5) and/or `steps`, retry once; `POST /free {"unload_models":true,"free_memory":true}` on ComfyUI; do not restart `comfyui`. Video/image jobs evict the model on purpose. |
| Upscale "phantom" 502 | `{"detail":"upscale comfyui output file is not present under the /comfy-output mount"}` = ComfyUI answered from its execution cache; look for the reported file under `D:\lab-data\media\comfyui\upscale\` | Retry once — every request now sends a unique `SaveImage` prefix, so the next run really executes. The deployed `/app/upscale.py` already has the fix; rebuild only if that file predates it. |
| Publish stuck at `processing` | `GET /creator/publications/summary` → `processing_dryrun` > 0 means rehearsals; otherwise `docker exec postgres psql -U postgres -d factory -c "select state,provider_id,due_at from publication order by created_at desc limit 10;"` | `dryrun:` rows are honest and never confirm. For real publishing: `BUFFER_TOKEN` + `PUBLISH_DRY_RUN=0` + rebuild. Reconciliation runs each 5-minute tick; a `processing` row older than 24 h becomes `unknown` (never blind-retried). |
| Stock 503 | `curl.exe -s --ssl-no-revoke -H "x-api-key: $env:CF_TOKEN" "https://factory.lab.internal/creator/stock/search?provider=pexels&q=dog"` → `{"detail":"stock not configured: PEXELS_API_KEY"}` | Add `PEXELS_API_KEY` (and/or `PIXABAY_API_KEY`) to the content-factory `.env`, rebuild, then `go-live-check.ps1 -Require pexels`. |
| Caption 503 | `GET /creator/providers` → `caption.configured`; `503 caption lane not configured: …` means `LITELLM_URL`/`LITELLM_KEY` is missing, `502` means the local model call failed | Restore LiteLLM (`llm.lab.internal` / `http://litellm:4000`) and the keys, then retry — a call legitimately takes ~33–49 s; the dashboard flashes the error instead of a 500. |
| Dashboard 401 | `curl.exe -s --ssl-no-revoke -o NUL -w "%{http_code}" https://factory.lab.internal/creator` → `401` | Set the `cf_token` cookie (section 0) or send `x-api-key`; a blank `API_TOKEN` makes the container refuse to start by design. |

### 7. Go-live checklist (5 steps)

1. **Keys** — edit `C:\lab\compose\apps\content-factory\.env` (already holds `API_TOKEN`,
   `DB_PASSWORD`, `LITELLM_KEY`). Minimum for the full flow: `BUFFER_TOKEN` (publish) and
   `PEXELS_API_KEY` (stock). `compose.yaml` already passes every lane name through.
2. **Turn dry-run off** — add `PUBLISH_DRY_RUN=0` to the same `.env` (the compose default is
   `${PUBLISH_DRY_RUN:-1}`). Without this a token alone still stops every publication at
   `processing`.
3. **Apply** — `docker compose --project-directory C:\lab\compose\apps up -d --build content-factory`
   (a plain restart keeps the old environment).
4. **Gate** — `pwsh -File C:\lab\scripts\go-live-check.ps1 -Require buffer` must exit 0, then
   `pwsh -File C:\lab\scripts\system-selftest.ps1`.
5. **First real publish** — schedule one approved item with `due_at` now (or just wait for the next
   5-minute tick). Watch `publication.state` go `scheduled → dispatching → processing` and confirm
   `confirmed` with `external_url` after provider readback; if it lands in `unknown`, inspect the
   row's `last_error` before doing anything else — never re-upload blindly.

More detail: this file (what was shipped), `docs/OPERATIONS.md` (every lane, the env var that
enables it, and the command-by-command proof), `docs/MEDIA.md` (the voice, music and upscale lanes).

## Related

[README](../README.md) · [AGENTS](../AGENTS.md) · [Architecture](ARCHITECTURE.md) · [Operations](OPERATIONS.md) · [Media](MEDIA.md) · [Agent tooling](AGENT-TOOLING.md)
