# CreatorOS Lite — single now, tenant-shaped for later

Decision (2026-11-16): build the single-user product in the lab first, with tenant columns from day
one. Multi-tenant later is a **migration, not a rewrite**, if four invariants hold.

## Shipped — week 1 (2026-11-16)

Branch `agent/creatoros-lite-week1`. Modules in `apps/content-factory/`: `db.py` (tenant-scoped
helper, GUC-pinned, zero RLS), `creator_schema.py` (11 tables + 4 `asset` columns, idempotent DDL),
`jobs.py` (Postgres queue worker, `FOR UPDATE SKIP LOCKED`, backoff, 5-attempt cap), `creator_ui.py`
(5 read-only pages). Wired into `main.py` startup; image rebuilt; Dockerfile copies the modules.

Evidence: 29 DDL statements applied as role `factory` (tables owned by `factory`); `/creator/health`
returns `schema: ready`; `/creator`, `/pipeline`, `/assets`, `/cost` → 200 (~10 KB each) with the
greyed "not connected" block and no `<script>`; unauthenticated → 401; job smoke test: `noop` →
`done`, failing handler → retried with backoff and stored error; `lint.ps1` clean; `selftest.ps1`
8/8 PASS.

Next: week 2 — approval page with snapshot hash, outbox, publication state machine, Buffer/Postiz
publish adapter.

## Shipped — week 2 (2026-11-16)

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

Next: week 3 — real publishing path (Buffer key or Postiz), content creation routes, provenance
columns written by the render pipeline.

## Shipped — week 3 (2026-11-16)

Same branch. New modules: `creator_api.py` (POST `/creator/content`, POST `/creator/schedule/{id}`,
GET `/creator/content[/{id}]`), `dispatch.py` (`create_publication` gated on `approval.is_valid`,
`dispatch_due` with `FOR UPDATE SKIP LOCKED` + a jobs-existence guard so a publication can never be
double-enqueued, `cancel_publication`), `provenance.py` (`record_asset`, `prompt_sha256`,
`missing_provenance`, `backfill_local_assets`). `main.py` mounts the API router, folds
`dispatch_due()` into the self-arming maintenance tick (each sweep isolated so a failure never breaks
the chain), and writes provenance on every `/generate-image` asset.

Evidence (live container): create → approve → schedule → `dispatch_due` enqueued 1 → worker
`state=processing`, `provider_id=dryrun:…`, publish job `done`, all in one run; 309 hermetic tests
pass (`test_approval`, `test_publisher`, `test_dispatch`, `test_provenance`, `test_creator_api`);
`lint.ps1` clean; `selftest.ps1` 8/8 PASS. Provenance backfill for pre-existing assets is not run yet
— call `provenance.backfill_local_assets(CKPT)` once.

Next: week 4 — Buffer key (real publish), render job wired to ComfyUI/ffmpeg, dashboard create/schedule
forms, weekly report.

## Shipped — week 4 (2026-11-16)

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

## Round 2 — local media lane (2026-11-16)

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

## Round 3 — system surface + music (2026-11-16)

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
- **`docs/SETUP-MATRIX.md`** is the audit of every recommended service and the exact env var that
  turns it on.

Evidence: 691 hermetic tests; live music run `200` (892,909 B FLAC, provenance + ledger, second call
`reused: true`); report/provider/item pages `200`; `CREATOROS SELFTEST PASSED` 26/26; `lint.ps1`
clean; `selftest.ps1` 8/8.

## Round 4 — captions, stock surface, music bed (2026-11-16)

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

## Round 5 — upscale, reconciliation, one-command proof (2026-11-16)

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

## Round 6 — subtitles + owner go-live kit (2026-11-16)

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

## Round 7 — last lane, operator docs, CVE refresh (2026-11-16)

- **Lipsync (Hedra) wired, PROVISIONAL**: `lipsync.py` (asset validation, upload → generation →
  poll 900 s → download, provenance + ledger, idempotent), provider `hedra_lipsync`, route
  `POST /creator/lipsync/{asset_id}`, compose pass-through `HEDRA_API_KEY`/`HEDRA_API_URL`.
  Fail-closed verified live (503 naming the env var; 400 on missing audio id). The API shape is
  documented from public docs and has **never been called with a real key** — `docs/APP-LIPSYNC.md`
  lists the nine assumptions and the first-call probe.
- **Operator quickstart** (`docs/QUICKSTART.md`): 60-second flow, page tour, verified API cookbook,
  file locations/backup coverage, three verification commands, 8-row troubleshooting, go-live
  checklist. It encodes an important ordering rule found while writing it: **attach assets before
  approving** (the approval snapshot hashes `asset_ids`), otherwise the schedule call returns 422.
- **CVE ledger refreshed** for the 23-image platform: **158 CRITICAL (120 fixable) / 4162 HIGH**;
  `content-factory` is 1/0/281 (ffmpeg+libass+fonts chain) and `tts` 1/0/291, both the same no-fix
  libxml2 `CVE-2026-6653`. AGENTS/PLAN baselines updated.

Evidence: 1,152 hermetic tests; `/creator/providers` includes the lipsync row (`provisional: true`);
lipsync route 503/400 paths live; scan report `D:\lab-data\reports\trivy\20261116-0853\`;
`lint.ps1` clean; `system-selftest.ps1` 8/8.

## Round 8 — cloud motion (provisional) + media retention (2026-11-16)

- **Cloud motion adapter** `motion.py` (kie Kling 3.0, WaveSpeed Seedance 2.5), PROVISIONAL and
  fail-closed: text-to-video from a prompt; image-to-video only with an explicit public `image_url`
  (both providers reject base64 input and the lab is Tailscale-only, so a local still cannot be
  fetched — refused with a clear error before any DB read or network call). Documented request
  shapes, status vocabularies and prices now come from the official docs (links in
  `docs/APP-MOTION.md`): Kling $0.0755/s at 720p std, Seedance $0.18/s at 480p / $0.36/s at 720p.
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

## Round 9 — QA hardening (2026-11-16)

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

## Four invariants that make the SaaS port cheap

1. **`workspace_id` on every tenant-owned table**, set server-side. No tenant id from the client, ever.
2. **All DB access through one helper** (`db.query(ws, sql, params)`) — the single place RLS later goes.
3. **No client-trusted identity**; the request resolves a principal (now a basic-auth user, later OIDC sub).
4. **Jobs in Postgres**, not in a workflow engine — tenant context travels with the row.

## Stack (free/OSS only)

| Layer | Now (lab) | Why | SaaS swap |
|---|---|---|---|
| UI | Server-rendered HTML pages in content-factory | One app, no React build | keep, or Next.js shell |
| API | FastAPI `/v1` endpoints, Zod-equivalent pydantic | Already running | keep |
| Jobs | `jobs` table + one Python poll worker (FOR UPDATE SKIP LOCKED) | No Temporal, no Redis | same worker on ECS |
| DB | Postgres + FTS (pgvector only when needed) | One store | RDS, same schema |
| Auth | Caddy basic auth (existing `auth.caddyfile`) | Single user | OIDC adapter (Cognito or Keycloak) |
| Publish | Buffer free + MCP (3 ch × 10) → Postiz MCP | No developer apps needed | same adapters |
| AI | LiteLLM → Ollama, Groq/OpenRouter `:free` fallbacks | $0 | same adapter, paid snapshot |
| Media | ffmpeg/Remotion local; SDXL/Kokoro/ACE-Step local; Wan on Modal $30 + Kaggle | $0 | media worker container |
| Storage | `D:\lab-data` + Garage S3 (signed URLs) | Owned | S3 |
| Monitoring | Kuma + Telegram + canaries | Already wired | CloudWatch/OTel |
| Provenance | `assets` table: model, prompt, licence, source URL, hash | Required for rights | same |

## Data model (9 tables, adopted from the CreatorOS doc)

`workspace`, `content_version`, `approval`, `publication`, `signal`, `asset`, `commercial_event`,
`learning_note`, `usage_entry` + `jobs`, `outbox`, `deletion_request`.

Keep as **columns/rows**, not services:
- `approval.snapshot_hash` + `expires_at`; dispatch rechecks hash, mode, pause, connection.
- `publication.state ∈ {scheduled, dispatching, processing, confirmed, failed, unknown}`; confirmed
  only after provider readback. Never re-upload on unknown.
- `outbox` row + `attempt` row before any side effect (idempotency key 409 on mismatch).
- `usage_entry`: reserve → settle, integer minor units.
- `deletion_request` + tombstone; 7-day backup retention, offsite later.

## Multi-tenant migration (only when a paying customer exists)

1. Enable `FORCE ROW LEVEL SECURITY`, non-owner app role, tx-local tenant GUC — one week.
2. Swap basic auth for OIDC (Cognito if AWS, Keycloak if self-hosted) — one week.
3. Per-tenant storage prefixes + signed-URL checks — days.
4. Plan/entitlement caps + per-tenant usage dashboards — days.
5. AWS port: RDS + ECS + S3 + ALB. **Schema unchanged**, so this is infra, not redesign.

## Scope v1 (the mock, made honest)

**In:** Command Center (real counts) · Content Pipeline (ideation→approval→scheduled) · Opportunity
score (heuristic, labelled) · Assets + Rights · Cost per post · Publish via Buffer MCP.
**Greyed, explicitly "not connected":** reach/followers/revenue charts, inbox replies, autopilot.

## Build order

| Week | Work | Done when |
|---|---|---|
| 1 | Migration for the 12 tables; `db.query` helper; jobs worker; dashboard v0 read-only on real rows | Page renders real pipeline data |
| 2 | Approval page with snapshot hash; publish outbox → Buffer MCP; publication state machine | One post approved → scheduled → confirmed via readback |
| 3 | Opportunity heuristic (SearXNG+RAG), assets+rights, cost meter, weekly report | Report delivered; provenance 100% |

## Non-goals

Temporal, Cognito, RLS (until tenant #2), Kafka/K8s/OpenSearch/ClickHouse/Redis, Next.js/NestJS,
multi-user roles, generated-video-in-UI until the pipeline exists, fake metrics of any kind.
