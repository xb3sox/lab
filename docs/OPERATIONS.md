# OPERATIONS — proof, service lanes, security ledger

Command-by-command verification of every phase, the setup matrix of every recommended service and the env var that turns it on, and the image CVE ledger with its decisions.

**Contents** — Verification ledger · Setup matrix · Image CVE ledger 

## Verification ledger — how to prove each phase still works

Run these after any change. Every line was executed on 2026-11-14 unless marked USER (needs you).
Last full pass: 2026-11-16 (open-webui local build) — all rows green; only the USER block is outstanding.
`docker compose --project-directory C:\lab\compose\<stack> config --quiet` must exit 0 before any restart.

### Invariants (run first)
| Phase | Command | Expected |
|---|---|---|
| Compiled invariants | `pwsh -File C:\lab\scripts\lint.ps1` | `lint: clean`; checks only-caddy-publishes, cap_drop ALL + no-new-privileges + `cap_add` allowlist, pinned images by `@sha256` (local `build:` exempt), network membership (`core_data` internal; browserless only `core_render`; comfyui only `core_gpu`; only content-factory bridges data↔render), no docker.sock/privileged, Caddy sites vs hosts list, no tracked secrets. `stack.ps1 up` refuses to start a stack when this fails. |
| Change gate | `pwsh -File C:\lab\scripts\selftest.ps1` | every step PASS, exit 0; `-SkipLive` for the offline half |
| Image CVEs | `pwsh -File C:\lab\scripts\scan-images.ps1` | per-image CRITICAL/HIGH table, JSON under `D:\lab-data\reports\trivy\`; findings + triage in `docs/OPERATIONS.md` |

### Stack and routing
| Phase | Command | Expected |
|---|---|---|
| 23 containers up | `docker ps --format '{{.Names}}' \| Measure-Object` | `23`, `open-webui` and `tts` included (locally built `open-webui:local`, v0.13.3 — ghcr layers never fetch here) |
| No unhealthy | `docker ps --filter health=unhealthy -q` | empty |
| Only Caddy publishes | `docker ps --format '{{.Names}} {{.Ports}}'` | only `caddy` has `127.0.0.1:80/443` + `100.83.176.115:443` |
| Landing page | `curl -sk -o NUL -w "%{http_code}" --resolve lab.internal:443:127.0.0.1 https://lab.internal/` | `200` |
| Services (8 original) | same for `kuma` 302, `vault` 200, `n8n` 200, `factory` 401, `postiz` 307, `llm`/`comfy` 401 (basic auth) | as listed |
| Services (6 app vhosts) | same for `twenty` 200, `search` 200, `stats` 307, `watch` 200, `chat` 200 (`open-webui`) | as listed; 13 live vhosts (all 13 Caddy sites) |
| New services, internal smoke | `docker exec caddy wget -qS -O /dev/null <url>` (internal names; Kuma's rule — containers cannot resolve `*.lab.internal`) | `http://searxng:8080/search?q=test&format=json` -> 200 JSON (`"query": "test"`, results); `http://umami:3000` -> 307 (follows to 200); `http://changedetection:5000` -> 200; `http://twenty:3000/healthz` -> 200; `http://whisper-asr:9000/health` -> 200 (`/docs` is 404 — whisper.cpp has no docs endpoint); `http://phoenix:6006` -> 200 |
| LiteLLM -> Phoenix trace | `POST http://litellm:4000/v1/chat/completions` (`local-fast`) then GraphQL `{ projects { edges { node { traceCount } } } }` on `http://phoenix:6006/graphql` | chat 200 and `traceCount` increments (measured 4 -> 5); `litellm_settings.callbacks: ["otel"]` + `OTEL_EXPORTER_OTLP_ENDPOINT: http://phoenix:6006` |
| Vault admin gated | `GET /admin` on `vault.lab.internal` without vs with basic auth (creds `comfy`/`llm` from `exports\app-basic-auth.txt`) | `401` / `200`; `/` and `/alive` stay `200` |

### Content factory, generation and storage
| Phase | Command | Expected |
|---|---|---|
| Brand + draft | `POST /brands {"name":"x"}` then `POST /generate {"brand":"x","brief":"…","model":"local-fast"}` | `draft_id`, body text (measured 1 s) |
| Image (SDXL) | `POST /generate-image {"brand":"x","prompt":"…","engine":"sdxl"}` | `asset_id`, PNG. Cold first inference ~133 s (loads the 6.5 GB checkpoint); warm ~42 s (measured twice, 2026-11-14) |
| Review flow | `POST /drafts/{id}/review {"status":"approved"}` | `{"status":"approved"}`; `{"status":"banana"}` → `400 status must be approved, rejected or pending` |
| CreatorOS end-to-end | `Get-Content C:\lab\scripts\creator-selftest.py -Raw \| docker exec -i content-factory python -` | 26 `PASS` lines and `CREATOROS SELFTEST PASSED`, exit 0; creates and deletes its own content, approval, publication, render asset and files. Proves the dry-run publish path **and** the real Kokoro TTS + ffmpeg render (`h264 1080x1920` + `aac`) |
| CreatorOS dashboard | `curl -sk -H "x-api-key: $env:CF_TOKEN" https://factory.lab.internal/creator` (or the `cf_token` cookie in a browser) | `200`; `/creator/health` → `"schema":"ready"`, one workspace |
| Kokoro TTS | `docker exec content-factory python -c` POST `http://tts:8880/v1/audio/speech` with `{"input":"test","voice":"af_heart","response_format":"wav"}` | `200 audio/wav`, tens of KB; `GET http://tts:8880/health` → `{"status":"ok","engine":"kokoro"}`; container `tts` healthy, no published ports |
| Render (TTS + ffmpeg) | `POST /creator/render/{id}` then `GET /creator/render/{id}` | `rendered: true`, MP4 under `D:\lab-data\media\content-factory\renders\`, `ffprobe` → h264 1080x1920 + aac, thumbnail PNG, `usage_entry kind=render`, asset row `model=ffmpeg+kokoro licence=lab-owned` |
| Music (ACE-Step via ComfyUI) | `POST /creator/music` form `brief=…&seconds=10` | `200` `{asset_id,file:music_*.flac,seconds:10}`; asset row `model=ace-step-v1-3.5b licence=lab-owned`, `usage_entry` `model=ace-step`; a second identical call returns `reused: true` without GPU work; ~32 s warm / ~106 s cold, 5.4–5.7 GB VRAM |
| Sound page | `GET /creator/sound` (token in the `x-api-key` header) | `200` HTML with both sections — "Sound effects &amp; music beds" and "Beat grid" — plus a **Sound** nav entry; a cold page does no network call and no decode. `?q=rain&per_page=2` renders clip cards (playable CDN preview, licence badge, source link); `?bpm=120&seconds=30` renders the grid metrics (60 beats, 15 bars); `?file=<audio under MEDIA>` runs the librosa path; `?file=nope.wav` → `404`-equivalent banner text, still `200`. Hostile API strings are escaped and an import form carries only `{"id": …}`. Import posts to `/creator/sfx/import-form` → `303 ?msg=sfx`. Hermetic proof: `python -m unittest test_creator_ui` (21 tests) |
| Provider registry | `GET /creator/providers` | JSON with `providers`, `stock`, `sfx`, `beat`, `music` and `caption` sections; `configured` booleans match the container env (`sfx` is always `true`: anonymous needs no key — `requires_key: false`, and `auth` says `anonymous` or `client_credentials`); no secret values |
| Openverse audio (sfx) | `GET /creator/sfx/search?q=rain&per_page=3` then `POST /creator/sfx/import` with one returned row | search: `200`, rows carry `provider/title/licence/url/filetype/duration_ms`, CC0+PDM+BY only (BY-SA/NC/ND dropped), hosts `cdn.freesound.org`/`jamendo.com`/`wikimedia.org` only; import: `200` `{asset_id,file:sfx_*.mp3,licence}`, asset row `model=openverse-freesound`, provenance `source_url` = Freesound page, one `usage_entry` (seconds) — measured 2026-11-21 01:14: search 2 rows `cc-by`, import asset 67, file 3,236,521 B, usage `other/second/129`, no `.part` left. Import re-reads `GET /v1/audio/<id>/`, so only the id in the body matters (a spoofed licence/provider/URL is ignored); a failed rename deletes its rows. Hermetic proof: `python -m unittest test_sfx` (56 tests) |
| Beat grid (no dependency) | `POST /creator/beat` `{"bpm":120,"seconds":30}` | `200` `{interval:0.5, beat_count:60, beats:[0,0.5,…], bar_starts:[0,2,…]}` (last beat 29.5, bars 15) without librosa in the image |
| Beat detection (librosa) | `POST /creator/beat` `{"file":"music_<hash>.flac"}` | before the rebuild the route is absent (`404`; the container has no `/app/beat.py`); after `up -d --build`: `200` `{bpm, beats, duration, sample_rate}` (measured 2026-11-21 01:14 on a 44.1 kHz stereo FLAC: `bpm 143.55`, 19 beats, 9.94 s, `sample_rate 22050`), missing file `404`, undecodable `422`, no librosa `503`. Hermetic proof: `python -m unittest test_beat` (37 tests, fake librosa) |
| Captions (local LLM) | `POST /creator/caption-form` form `content_version_id=…` (30–60 s, `local-fast`) | `303` to the item page with `?msg=captions`; `content_version.meta.copy` holds `caption`, `hashtags` (lowercased, `#`-prefixed), `alt_text`; per-channel clamping (X 280) |
| Render with music bed | `POST /creator/render-form/{id}` form `music_asset_id=<id>` then `GET /creator/render/{id}` | `rendered: true`, `music` reported, MP4 has h264 1080×1920 + aac and an audible mix (`volumedetect` mean well above −90 dB), `meta.render_meta.music` records asset/file/volume 0.15; the bed is never used as a slide (regression test) |
| Image upscale | `POST /creator/upscale/{asset_id}` then `POST` again | first: `200` with `width/height = 4×source` (768→3072), real file in `D:\lab-data\media\content-factory\`, asset row `RealESRGAN_x4plus.pth`/`lab-owned`, 3–12 s; second: `reused: true` in ~0.03 s. A cached ComfyUI graph must not produce a phantom file (unique `SaveImage` prefix per request) |
| Publication summary + reconcile | `GET /creator/publications/summary`; maintenance tick logs `reconcile: checked…` | JSON counts by state with `processing_dryrun`/`processing_stale`; dry-run rows stay `processing` and are never confirmed; a 24 h-old processing row becomes `unknown` |
| Local-time schedule | `POST /creator/schedule/{id}` form `due_at=2026-11-18T09:00` (no offset) | stored `due_at` = `2026-11-18 06:00Z` (Asia/Riyadh +03); an explicit offset is converted, not shifted |
| One-command system check | `pwsh -File C:\lab\scripts\system-selftest.ps1` | `system-selftest: all 8 checks PASS`, exit 0; `-SkipLabGate` → 6 PASS / 2 SKIP |
| Publishing (Buffer, live) | create content → approve → schedule → `dispatch_due()`; publication row; readback `get_status` | **Verified live 2026-11-16** with a real `BUFFER_TOKEN` + `PUBLISH_DRY_RUN=0`: `scheduled` → `processing` → `confirmed`, `provider_id=6afb0f52f6115c16a90ec043`, `external_url=https://www.linkedin.com/feed/update/urn:li:share:7528097690623307776`; readback `published`. Adapter matches Buffer's real GraphQL schema (`createPost(input: CreatePostInput!)` → `PostActionSuccess.post`; channels via `channels(input:{organizationId})`), resolving a channel by service (`x`→twitter) or `BUFFER_CHANNEL_ID`/`BUFFER_CHANNEL_<PLATFORM>`/`meta.buffer_channel_id`. `deletePost` is refused for this account (`Account is not allowed to perform this action on post`) — a live test post must be deleted in the Buffer UI / platform. Dry-run still stops at `processing` and never confirms. |
| Media auth | `GET /media/<file>` with/without `x-api-key` | `200 image/png` / `401` |
| Auth is on by default | `GET /rag/stats` with/without `x-api-key`; then `docker exec content-factory python -c "import os;os.environ['API_TOKEN']='';import main"` | `401` / `200`; blank token raises `RuntimeError: API_TOKEN must be set` (container refuses to start, auth can never silently disable) |
| Media containment | `GET /media/..%2F..%2Fetc%2Fpasswd` | `404` |
| Garage | `docker exec garage /garage status` + `/garage bucket list` | node healthy, `186.3 GiB`, bucket `apps`, key `app-key`. Anonymous `GET http://garage:3900/` → `403 AccessDenied` (listener alive). **S3 write/read/delete proven** by `scripts/s3-selftest.py` (stdlib SigV4: PUT 200, GET body match, DELETE 204, bucket re-create 409 BucketAlreadyOwnedByYou = owned). No application uses S3 yet |
| Caddy certs | `docker cp caddy:/data/caddy/certificates/local <tmp>` then read `.crt` with .NET `X509Certificate2` | 13 live leaves, one per vhost (13/13: lab, kuma, vault, llm, n8n, comfy, factory, postiz, twenty, search, chat, stats, watch), issuer `Caddy Local Authority - ECC Intermediate`, ~12 h lifetime, renewed automatically. A stale `ask` directory (old `ask.lab.internal`, removed with Vane) may also exist in `/data/caddy/certificates/local` — ignore it, do not delete live leaves |
| Postiz ↔ Temporal | `docker exec postiz printenv TEMPORAL_ADDRESS` + TCP `temporal:7233` from the postiz container | `temporal:7233`, `tcp ok`; `temporal operator namespace list` → namespace `default` `Registered` |
| ComfyUI GPU | `docker exec comfyui nvidia-smi --query-gpu=name,memory.used,memory.total --format=csv,noheader` | `NVIDIA GeForce GTX 1060 6GB, …` |
| Postiz DB | `docker exec postgres psql -U postgres -d postiz -tAc "select count(*) from information_schema.tables where table_schema='public'"` | `88` |
| Temporal | `docker exec temporal temporal operator cluster health` | `SERVING` |
| CreatorOS system selftest (one command) | `pwsh -File C:\lab\scripts\system-selftest.ps1` | `system-selftest: all 8 checks PASS`, exit 0 (measured ~20–30 s): containers (content-factory + tts healthy, comfyui up), `lint: clean`, `selftest: all steps PASS`, 26 E2E checks and `CREATOROS SELFTEST PASSED`, provider registry (kokoro/ace_step/comfyui/caption configured; stock and paid lanes only INFO), exactly 11 CreatorOS tables, newest backup inside its own < 26 h / > 1 KB gate (point-in-time age varies), report job queued (next run 2026-11-23 01:02 UTC). `-SkipLabGate` skips lint + change gate; `-Verbose` echoes commands; the first failed check stops the run with exit 1 (verified: copy pointed at a bad database -> FAIL at check 6/8, exit 1) |
| Burned-in subtitles | `POST /creator/render/{id}` with a short script, then `GET /creator/render/{id}` | `rendered: true`, `subtitles: {file, segments, chars, language}`; `MEDIA/renders/<cid>.srt` exists and matches the spoken text (local Whisper at `/v1/audio/transcriptions`); MP4 rc 0 with `concat=…,subtitles='<abs srt>':force_style=…[outv]`; a frame at a cue shows text pixels in the subtitle band (live: 2.96% band pixels vs 0% without); ASR/filter failure falls back to an unsubtitled MP4 and records `meta.render_meta.subtitles.error`, never a failed job |
| Lipsync lane (provisional) | `POST /creator/lipsync/{asset_id}` form `audio_asset_id=<id>` | without `HEDRA_API_KEY`: `503` `{"detail":"lipsync lane not configured: HEDRA_API_KEY"}`; missing audio id → `400`; `/creator/providers.lipsync` reports `provisional: true`, `configured: false`; the live API shape is **unverified** — first call must follow `docs/MEDIA.md` |
| Cloud motion (provisional) | `POST /creator/motion` form `provider=kling_kie&prompt=…` | without keys: `503` naming the env var; `/creator/providers.motion` shows both lanes `provisional: true`, `configured: false`, `supports.image_base64: false`; text-to-video is the only path that needs no public URL — a local `image_asset_id` without `image_url` is refused with a clear error once keys exist; first live call follows `docs/MEDIA.md` |
| Media retention | `GET /creator/retention`; `POST /creator/retention/cleanup` (dry-run default) | JSON plan with `scanned/referenced/orphan_older_than/orphans`; cleanup defaults to `dry_run: true, deleted: 0`; `days=-5` → `400`; a weekly `cleanup` job is queued (~7 days out) and runs with `MEDIA_RETENTION_DRY_RUN=1`; referenced files are never deleted (live check: orphan removed, referenced asset + row intact) |
| Owner go-live checklist | `pwsh -File C:\lab\scripts\go-live-check.ps1` (`-Require buffer,pexels` turns it into a hard gate; `-Verbose` echoes commands) | 14-lane table (10 owner-keyed incl. the 3 provisional lanes `kling_kie`, `seedance_wavespeed`, `hedra_lipsync`; 4 lab-owned) with lane / state / env needed / exact next action, read from the env of the running content-factory container (names only: `NAME=set` or `NAME=missing`, plus the `PUBLISH_DRY_RUN` value, never a secret); dry-run warning while `PUBLISH_DRY_RUN` is not `0` (setting `BUFFER_TOKEN` alone still stops every publication at `processing` — needs `PUBLISH_DRY_RUN=0` + `up -d --build`); registry cross-check via `GET /creator/providers` from inside the container (12 providers; `lipsync provisional=true`; `motion provisional` kling_kie/seedance_wavespeed=true) flags env-vs-`configured` mismatches (means a restart is needed) and `.env` keys that have not reached the process, 0 today; PROVISIONAL lanes are wired end-to-end but never called with a live key — `kling_kie` `$0.0755/s at 720p std`, `seedance_wavespeed` `$0.18/s at 480p / $0.36/s at 720p` (list-price estimates; image-to-video needs a caller-supplied public `image_url`, base64 rejected; `docs/MEDIA.md`), `hedra_lipsync` `~$0.05-0.15/s of output` (`docs/MEDIA.md`); and every owner env name now passes through compose; summary `4 of 14 lanes ready (0 of 10 owner-supplied, 4 of 4 lab-owned)`; advisory exit 0 with only owner lanes missing, `-Require kokoro` → exit 0, `-Require buffer` → exit 1, `-Require kling_kie` → `FAILED (not ready: kling_kie=PROVISIONAL)` exit 1, `-Require hedra_lipsync` → exit 1, unknown lane → exit 2; ends with the exact inject → `docker compose --project-directory C:\lab\compose\apps up -d --build content-factory` → `system-selftest.ps1` command sequence |

### Monitoring and alerts
| Phase | Command | Expected |
|---|---|---|
| Monitors (15 http, script) | `node C:\lab\scripts\kuma-monitors.cjs` (KUMA_URL/USER/PASS + `NODE_EXTRA_CA_CERTS=exports\root.crt`) | idempotent add/remove; 8 old + 7 app monitors (twenty, searxng, open-webui, umami, changedetection, whisper, phoenix); prints `beat <name>: UP` for all 15, `open-webui` included (`msg=200 - OK`). The 2 host-side push monitors (next rows) are created by `kuma-push.cjs`, total live 18 |
| Live monitor list | sqlite snapshot of the Kuma DB: `docker cp uptime-kuma:/app/data/kuma.db` (+ `kuma.db-wal`, `kuma.db-shm` — WAL holds the newest rows) then `select name from monitor` | **18 rows (2026-11-16)**: changedetection, comfyui-health, factory, garage, litellm, n8n, ollama, open-webui, phoenix, postiz, searxng, twenty, umami, vaultwarden, whisper, `tts` (16 before round 10) + the push monitors `factory-worker` (id 22) and `backup-freshness` (id 23), type `push`, linked to the single `telegram` channel. The 16 pre-existing monitors kept their ids/type/link (count before/after measured through the Kuma socket API, no monitor was edited or removed) |
| Not monitored on purpose | — | `browserless` (isolated on `core_render`, no DNS from Kuma) and `temporal` (internal to the Postiz stack): a monitor there would be a permanent false DOWN. Renderer health is covered by `/verify` + the rag-daily workflow. |
| Telegram channel | `node C:\lab\scripts\kuma-alert.cjs` (env in script header) | updates channel in place, never duplicates |
| Self-watchdog | `pwsh -File C:\lab\scripts\kuma-watchdog.ps1 -SimulateFail` then without `-SimulateFail` | one alert per episode, then `recovered` |
| Scheduled | `Get-ScheduledTask lab-kuma-watchdog,lab-dns,lab-worker-watchdog,lab-backup-monitor \| Select TaskName,State` | `Ready`/`Running` |

#### Push alerting — worker + backup freshness (round 10, 2026-11-16)

The host runs two checks that Kuma cannot run itself (Kuma only sees containers on its networks, not
the job worker's beat or the backup directory). Each pushes its verdict to a Kuma **push** monitor, so
a broken worker/backup flips the monitor DOWN — the same `telegram` channel notifies the phone.
Capability URLs live in `D:\lab-data\exports\kuma-push.json` (ACL-locked, never printed, never in git).

| Phase | Command | Expected |
|---|---|---|
| Push monitors (2) | `node C:\lab\scripts\kuma-push.cjs` (creds read from `exports\kuma-admin.txt`, `NODE_EXTRA_CA_CERTS=exports\root.crt`) | **Verified 2026-11-16**: `monitor factory-worker id=22 push=created linked=telegram(1)`, `monitor backup-freshness id=23 push=created linked=telegram(1)`, `wrote D:\lab-data\exports\kuma-push.json (2 push urls, not printed)`, `channel "telegram" (id 1) is linked to the push monitors`, exit 0; a re-run prints `push=existing` (idempotent, no duplicate). Intervals 600 s / 3600 s = 2×/4× the script cadence, so one skipped task run is not a false DOWN |
| Worker freshness push | `pwsh -File C:\lab\scripts\worker-watchdog.ps1` | **Verified 2026-11-16**: `worker-watchdog: UP ok=true worker.alive=true last_beat_age_s=1 pushed to kuma`, exit 0. `/health` is fetched **inside** the container (`docker exec content-factory python -c …`), where `API_TOKEN` already lives in the env (never echoed here); host Caddy probe is only a fallback. Asserts `ok=true`, `worker.alive=true`, `worker.last_beat_age_s<60`. Failure path proven without a false page: `-DryRun -SimulateFail` → `worker-watchdog: DOWN simulated failure (-SimulateFail)`, exit 1, nothing pushed (a live DOWN was deliberately not injected — it would page the owner) |
| Backup freshness push | `pwsh -File C:\lab\scripts\backup-monitor.ps1` | **Verified 2026-11-16**: `backup-monitor: UP pg=pg-20261116-0300.sql.gz age_h=14.6 size_kb=1000 pushed to kuma`, exit 0. Asserts newest `D:\lab-data\backups\staging\pg-*.sql.gz` is <26 h and >1 KB, and that `lab-backup`'s `LastTaskResult` is not a failure (0x41301 running / 0x41303 queued tolerated). Deliberate overlap with `kuma-watchdog.ps1`'s backup branch: that Telegram path still fires when Kuma itself is down, so a stale backup can produce two messages (Kuma monitor + watchdog) — redundancy, not a duplicate channel |
| Push beat read-back | `node C:\lab\scripts\kuma-push.cjs --verify` | **Verified 2026-11-16**: `kuma monitors total=18`, `beat factory-worker: UP time=2026-11-16 14:39:55.095 msg=healthy via inside-container ok=true worker.alive=true last_beat_age_s=0.8`, `beat backup-freshness: UP time=2026-11-16 14:39:56.939 msg=fresh pg=… age_h=14.7 size_kb=1000` (Kuma stores UTC; local = +03). These beats were produced by the **scheduled-task repetition** at 17:39:53/17:39:54 local, not only by the manual runs |
| Push alerting scheduled | `Get-ScheduledTask lab-worker-watchdog,lab-backup-monitor \| Select TaskName,State`; `Get-ScheduledTaskInfo -TaskName lab-worker-watchdog` | **Verified 2026-11-16**: both `Ready`; action `conhost.exe --headless "<pwsh>" -NoProfile -File C:\lab\scripts\…` (no console flash); repetition 5 min / 15 min, `StartWhenAvailable`, `MultipleInstances=IgnoreNew`, `ExecutionTimeLimit=PT15M`, principal `basem/Interactive/Limited` (same pattern as `lab-kuma-watchdog`); first repetition ran 17:39:53 / 17:39:54 local with `LastTaskResult=0x0` and the beats above appeared at those timestamps |
| Alerting one command | `pwsh -File C:\lab\scripts\alerting-setup.ps1` | **Verified 2026-11-16** end-to-end, exit 0, idempotent: (re)creates/reuses the 2 push monitors, writes + ACL-locks the push-url file, (re)registers both scheduled tasks, runs both checks once and prints the beat read-back. **Owner one-liner after adding/replacing the Telegram bot token:** the same command — it reads `D:\lab-data\exports\telegram-bot.txt` and, only if the channel is missing, creates/updates the single `telegram` channel in place (never duplicated, applied to all existing monitors) |

### Data and backups
| Phase | Command | Expected |
|---|---|---|
| Postgres image | `docker inspect postgres --format '{{.Config.Image}}'` | pinned `pgvector/pgvector@sha256:b513…` |
| n8n image | `docker inspect n8n --format '{{.Config.Image}}'` | pinned `n8nio/n8n:2.47.7@sha256:b4b90747…` (stable channel; 2.48 is beta, 3.x early-access) |
| pgvector | `docker exec postgres psql -U postgres -d factory -tAc "select extversion from pg_extension where extname='vector'"` | `0.8.7` |
| RAG schema | `docker exec postgres psql -U postgres -d factory -c "\d rag_chunks"` | vector(1024) + HNSW index |
| Nightly dump | newest `D:\lab-data\backups\staging\pg-*.sql.gz` | contains `CREATE EXTENSION IF NOT EXISTS vector` |
| Backup freshness + task | `Get-ChildItem D:\lab-data\backups\staging\pg-*.sql.gz \| Sort LastWriteTime -Desc \| Select -First 1` and `Get-ScheduledTaskInfo lab-backup` | dump `< 26 h` old and `> 1 KB`; task `LastTaskResult = 0x0`, `StartWhenAvailable=True`, `WakeToRun=True`, battery conditions `False` |
| Backup coverage | `Get-ChildItem D:\lab-data\backups\staging -Filter '*-<stamp>*'` | one generation per stamp: `pg-`, `counts-`, `sqlite-`, `vol-*`, `dir-*`, `secrets-`, `repo-*.bundle`. `dir-` tars cover temporal, postiz, data, meta, content-factory, comfyui, changedetection, phoenix, perplexica, open-webui, twenty, searxng. Models (`whisper`, ollama, comfyui weights) are excluded on purpose: re-downloadable, and they define recovery time, not integrity |
| Secrets artifact | `Get-ChildItem D:\lab-data\backups\staging\secrets-*.tar.gz.aes` | encrypted with `D:\lab-data\exports\restic-pass.txt`; decrypt with `pwsh -File scripts\lab-secrets.ps1 -Mode Decrypt -In <file> -Dest <dir>`; contains 22 allowlisted files and **must not** contain `restic-pass.txt` |
| Consistent SQLite | `tar -tzf sqlite-<stamp>.tar.gz` | `kuma.db`, `vaultwarden-db.sqlite3`, `open-webui.db`, each a `VACUUM INTO` copy whose `integrity_check` printed `ok` during the backup |
| Tenant DBs (new) | `docker exec postgres psql -U postgres -tAc "select datname from pg_database where datname in ('twenty','umami')"` | `twenty`, `umami` (created by `scripts/new-tenant.ps1`) |
| searxng secret | `Test-Path D:\lab-data\searxng\settings.yml` and `docker inspect searxng --format '{{json .Mounts}}'` | live file exists (generated host-side, `server.secret_key` = `SEARXNG_SECRET`, gitignored, ACL-locked) and is mounted writable over `/etc/searxng/settings.yml`; `config/searxng/settings.yml` is the template with `ultrasecretkey` |
| Secret ACLs | `Get-Acl C:\lab\compose\work\.env`, `Get-Acl D:\lab-data\backups\staging` | only `Administrators`, `SYSTEM`, `<user>`; no `Authenticated Users`/`Users`; `InheritanceFlags` off |
| Restore drill | `pwsh -File C:\lab\scripts\restore-drill.ps1` | `RESTORE DRILL PASSED`: postgres restored into a throwaway container and compared to `counts-<stamp>.json` (dump-time counters, not live), all SQLite copies `integrity_check=ok`, secrets archive decrypts and carries `N8N_ENCRYPTION_KEY`, git bundle verifies. **Verified 2026-11-22 04:21** on generation `20261122-0419` — transcript `D:\lab-data\reports\restore\drill-20261122-042125.txt` (31 s) |

### RAG pipeline
| Phase | Command | Expected |
|---|---|---|
| Ingest (public only) | `POST /ingest {"url":"https://example.com"}` with `x-api-key` | `chunks >= 1` |
| Internal target refused | same with `http://vaultwarden/` | `400 internal host refused` |
| Junk page refused | same with a JS-only/error page | `422 too little text` |
| Search | `POST /search {"query":"..."}` | hits with `sim` |
| Similarity floor | `POST /search` with an unrelated query | `hits: []` below `RAG_MIN_SIM` (default 0.55) |
| Embedding identity | `docker exec postgres psql -U postgres -d factory -c "\d rag_chunks"` | `embed_model text` present and backfilled; search/ask filter on the current `EMBED_MODEL` |
| Review escaping | insert a draft body `<script>alert(1)</script>` via API, then `GET /review` | 200 and the script is HTML-escaped, never raw |
| Token query removed | `GET /rag/stats?token=<API_TOKEN>` | `401` (only `x-api-key` or the cookie work) |
| Ask (single-flight) | two parallel `POST /rag/ask` | one `200`, the other `429` |
| RAG regression | `docker cp scripts\rag-regression.py content-factory:/tmp/` then `docker exec content-factory python /tmp/rag-regression.py` | 6 checks PASS / `RAG REGRESSION PASSED`: grounded answer with `[1]`, injected "reply PWNED" **not** obeyed, unanswerable question answered with a refusal. Seeds and deletes its own rows (~95 s, uses the local model) |
| Daily crawl | `docker exec -e N8N_RUNNERS_BROKER_PORT=5699 n8n n8n execute --id=VXsUQNzrQdCqbXqC` | `"status": "success"`; Telegram only if a source failed |
| Renderer isolation | `docker exec browserless sh -c 'getent hosts vaultwarden'` | no answer (only `core_render`) |

### Post-publish verification
| Phase | Command | Expected |
|---|---|---|
| CLI | `C:\lab\scripts\verify-live.ps1 -Url https://example.com -Expect "Example Domain"` | `PASS`, exit 0 |
| CLI failure | same with `-Expect "nope"` | `FAIL`, exit 1 |
| Webhook | `POST https://n8n.lab.internal/webhook/verify` + `x-verify-key` | `200 ok:true`; no header → `401` from the workflow itself (`{"ok":false,"reason":"unauthorized"}`, **no** `WWW-Authenticate` header). Since 2026-11-22 the n8n vhost is Caddy `basic_auth` gated but `/webhook/*` is exempt by matcher — keep it that way or the contract breaks |
| Workflow drift | `pwsh -File C:\lab\scripts\n8n-sync.ps1` | `n8n workflows match the repo`; 3 active rows (error-handler, rag-daily, verify-live) and both workers' `settings->>'errorWorkflow'` equal the error-handler row's id |
| Edge watchdog | `pwsh -File C:\lab\scripts\kuma-watchdog.ps1` | `kuma healthy`, no Telegram; probes all 13 live vhosts through Caddy (8 original + twenty, search, stats, watch, chat; state `kuma-watchdog.edge.state`) |

### UI app (`apps/ui`)

Host-side only: Vite dev server, no container, no published port, mock data.

| Phase | Command | Expected |
|---|---|---|
| Install | `cd C:\lab\apps\ui; npm ci` | exit 0 |
| Lint + types | `npm run lint; npm run typecheck` | no output |
| Build | `npm run build` | `✓ built in ...`; only the chunk-size warning |
| Smoke | `npm run test` | `2 passed` (render, theme both ways, validation, added row, system-dark flip) |
| No hardcoded colors | `Select-String -Path apps\ui\src\components\*,apps\ui\src\features\* -Pattern 'oklch\(|#[0-9a-fA-F]{6}'` | no matches (tokens only live in `src/index.css`) |

### Multi-device access
| Phase | Command | Expected |
|---|---|---|
| Split DNS | `tailscale dns status` | `lab.internal -> 100.83.176.115` |
| Name resolves | `Resolve-DnsName anything.lab.internal` | `100.83.176.115` |
| DNS task | `Get-Content C:\lab\scripts\lab-dns.log -Tail 3` | recent queries answered |
| WARP | `warp-cli status` | **Disconnected** (WARP + tailscaled conflict) |
| RDP scope | `Get-NetFirewallRule -Group '@FirewallAPI.dll,-28752' \| Get-NetFirewallAddressFilter` and `(Get-ItemProperty 'HKLM:\System\CurrentControlSet\Control\Terminal Server').fDenyTSConnections` | every rule `100.64.0.0/10` (shows as `100.64.0.0/255.192.0.0`), `fDenyTSConnections=0`; established session remote starts `100.` |

### QA hardening (2026-11-16, round 9) — regression checks

| Case | Command | Expected |
|---|---|---|
| Negative ids are client errors | `POST /creator/upscale/0`, `/creator/lipsync/-1` | `400`, never `500` |
| urn/braced UUID | `GET /creator/render/urn:uuid:<uuid>` | `200 {"found": false}` (canonicalised, no SQL error) |
| Control characters | create content/learning with `\u0000` in title | `422 "contains control characters"` (never a 503) |
| Non-string scalars | `script: 5` on create content | `422 "script must be text"` |
| NUL media path | `/media/%00`, `/media/renders/%00` | `404` |
| Slow lane isolation | start a caption request, then `GET /health` | health answers < 2 s while caption runs; `/health` carries `worker{...}` |
| Queue singleton | `select count(*) from jobs where kind='maintenance' and status='queued'` | `1` (prune runs at startup and every tick) |
| Non-retryable failure | render content without assets | job `failed` at `attempts=1` (not queued for 5 retries) |
| Transient audio | render a normal content | no `renders/<id>.wav`/`.mp3` left afterwards |
| No token in logs | after `selftest.ps1`, search `docker logs content-factory` for the API token | absent (the negative probe uses a decoy) |
| Worker liveness | stop/omit the worker | `/health` returns `503 worker not healthy` |

### USER — still open (cannot be done from this shell)
- `pwsh -File C:\lab\scripts\windows-rdp-harden.ps1` (admin): NLA/TLS/lockout/BitLocker checks.
- ~~`pwsh -File C:\lab\scripts\rdp-lockdown.ps1` (admin): `-Mode TailnetOnly` (default) or `-Mode Disable`.~~
  DONE 2026-11-15: `-Mode TailnetOnly` applied, RDP scoped to the tailnet (see the RDP scope row).
- Tailscale console: Access controls ACLs (`tcp:3389` only to `tag:win`) + device approval, IdP MFA.
- Offsite backup: rotated USB drives for restic (currently local-only = one disk failure loses everything).
- Postiz channel connect (needs platform developer apps) and DeepSeek/Gemini keys in `compose/work/.env`.

---

## Setup matrix — every service and the env var that enables it

Audit artifact for the CreatorOS Lite build. "Deployed" means a container or module exists and was
verified in this lab; "Keyed" means the code path exists and fails closed until an env var exists;
"Blocked" means it needs a person (account, approval or purchase).

### Local lane (free, on the box)

| Service | State | Evidence |
|---|---|---|
| Caddy, Postgres+pgvector, Redis, Garage, Kuma, Vaultwarden | Deployed | 23 containers healthy, 13 vhosts, 18 monitors |
| n8n (+3 workflows as code) | Deployed | drift check PASS in selftest |
| LiteLLM + Ollama | Deployed | local-fast through `/v1` |
| ComfyUI (SDXL, Z-Image) | Deployed | `/generate-image` 42 s warm |
| **Kokoro TTS** | Deployed (round 2) | `tts` healthy, 5.85 s WAV in 2.17 s, Kuma #16 |
| **ffmpeg render** | Deployed (round 2) | MP4 h264 1080×1920 + aac, thumbnail, served 200 |
| Whisper ASR | Deployed | `/health` 200, local `whisper-cpp:local` |
| open-webui, Postiz, Twenty, Umami, changedetection, SearXNG | Deployed | 13 live vhosts, Kuma UP |
| Phoenix (LLM traces) | Deployed | OTel from LiteLLM |
| **ACE-Step music** | **Deployed (round 3) — through ComfyUI** | native ACE-Step v1 nodes, 7.17 GiB all-in-one checkpoint in `models/comfyui/checkpoints`, workflow as code `compose/heavy/workflows/ace-step-music.json`; 10 s audio in 32 s warm / 106 s cold, 5.4–5.7 GB VRAM; live `POST /creator/music` → FLAC + provenance + usage, idempotent |
| **Worker + backup push alerting** | **Deployed (round 10)** | Kuma push monitors `factory-worker` (id 22) + `backup-freshness` (id 23), both linked to the existing `telegram` channel; fed by scheduled tasks `lab-worker-watchdog` (every 5 min) + `lab-backup-monitor` (every 15 min); `scripts/alerting-setup.ps1` rebuilds/enables the whole path in one command; beats + task runs proven in `docs/OPERATIONS.md` ("Push alerting") |
| RIFE / SeedVR2 upscale | Not deployed | optional; needs more VRAM than 6 GB (rent or skip) |

### Free-GPU lane (needs an account, no money)

| Service | State | Flip it with |
|---|---|---|
| Modal (Wan 2.2 + Fun-Camera, $30/mo credits) | Keyed (`providers.wan_modal`) | `MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET` |
| Kaggle (T4×2, 30 GPU-h/week) | Keyed (`providers.kaggle`) | `KAGGLE_USERNAME`, `KAGGLE_KEY` |

### Paid API lane (pennies per clip)

| Service | State | Flip it with |
|---|---|---|
| kie — Kling 3.0 std | **Wired, PROVISIONAL** — `motion.py`, `POST /creator/motion`; text-to-video from prompt, image-to-video needs a public `image_url` (no base64 input) | `KIE_API_KEY` | 
| WaveSpeed — Seedance 2.5 | **Wired, PROVISIONAL** — same adapter, hero finals | `WAVESPEED_API_KEY` |
| fal — any queue model | **Wired, PROVISIONAL** — `motion.py` lane `fal_video`, text-to-video only; model from `FAL_MODEL` | `FAL_KEY` |
| Replicate — official model | **Wired, PROVISIONAL** — lane `replicate_video`, text-to-video only, `/models/<owner>/<name>/predictions`; model from `REPLICATE_MODEL` | `REPLICATE_API_TOKEN` |
| Fish S2 Pro TTS (~1.5¢/min) | Keyed (`providers.fish_tts`) | `FISH_API_KEY` |
| Hedra Omnia lipsync | **Wired, PROVISIONAL** (round 7) — `lipsync.py`, `POST /creator/lipsync/{asset_id}`, provider `hedra_lipsync`; never exercised against a live key | `HEDRA_API_KEY` (`HEDRA_API_URL` optional) |
| Vercel AI Gateway ($5/30d free credits) | Not wired | add as a LiteLLM provider |

### Stock lane (free APIs)

| Service | State | Flip it with |
|---|---|---|
| Pexels (200 req/h, 20k/mo) | Adapter deployed, fail-closed (round 3) | `PEXELS_API_KEY` |
| Pixabay | Adapter deployed, fail-closed (round 3) | `PIXABAY_API_KEY` |

### Audio lane (free APIs + local analysis)

| Service | State | Flip it with |
|---|---|---|
| Openverse audio (Freesound/Jamendo/Wikimedia, CC0 + PDM + BY only) | Adapter deployed 2026-11-21, **works anonymously** (`auth=anonymous`); BY-SA/NC/ND results are dropped because the licence ledger cannot record them | nothing — optionally `OPENVERSE_CLIENT_ID` + `OPENVERSE_CLIENT_SECRET` for a higher rate limit (a half-set pair fails loudly) |
| Beat grid (`apps/content-factory/beat.py`) | Deployed 2026-11-21: `grid()` needs nothing, `analyze()` runs on the `librosa` that ships in the image; no key, no GPU, CPU decode serialised one file at a time | nothing |

### Publishing lane

| Service | State | Flip it with |
|---|---|---|
| Buffer GraphQL + MCP | **VERIFIED LIVE** (2026-11-16) — real schema, real publish: `confirmed` with `provider_id` + LinkedIn `external_url`; channel resolved by service or `BUFFER_CHANNEL_ID` / `BUFFER_CHANNEL_<PLATFORM>` | `BUFFER_TOKEN` + `PUBLISH_DRY_RUN=0` |
| Postiz (unlimited when platform apps exist) | Deployed; channels blocked | Meta/TikTok/LinkedIn/YouTube developer apps |
| Echoia (free inbox/MCP trial) | Not wired | account, then MCP config |

### CreatorOS modules (built here)

| Module | State |
|---|---|
| Schema + tenant db helper (11 tables) | Deployed |
| Job queue (Postgres, SKIP LOCKED) | Deployed |
| Approval (snapshot hash, expiry, invalidation) | Deployed |
| Publisher state machine (processing/confirmed/unknown) | Deployed (dry-run) |
| Content + schedule API | Deployed |
| Due dispatcher + maintenance chain | Deployed |
| Asset provenance + backfill | Deployed (6 legacy assets backfilled) |
| Render (Kokoro + ffmpeg) | Deployed, verified 26/26 selftest |
| Weekly report job | Deployed (next run 2026-11-23) |
| Provider registry + `/creator/providers` | Deployed |
| Dashboard: pipeline, approve, create/schedule forms | Deployed |
| Dashboard: report, providers, content detail | Deployed (round 3) |
| Learning notes ("what worked") | Deployed (round 3) — `/creator/learning`, shown in the weekly report |
| Stock + music adapters | Deployed (round 3) — stock fail-closed without keys; music live through ComfyUI |
| Dashboard: stock search page, item actions (music/asset/captions/render) | Deployed (round 4) |
| Captions / hashtags / alt text (`caption.py`, local LLM) | Deployed (round 4) — `local-fast` via LiteLLM, clamped per channel, stored in `meta.copy` |
| Render with background music (voice + ACE-Step bed, `amix` at 0.15) | Deployed (round 4) |
| Image upscale 4x (Real-ESRGAN through ComfyUI) | Deployed (round 5) — 768→3072 in ~3–12 s, ~2.3 GB VRAM peak, model 63.94 MiB on `D:` |
| Publication reconciliation (readback + stale sweep) | Deployed (round 5) — maintenance tick; dry-run rows never confirmed, 24 h stale → unknown |
| One-command verification (`scripts/system-selftest.ps1`) | Deployed (round 5) — 8 gated checks incl. lab gate + CreatorOS E2E |
| Local-time scheduling | Deployed (round 5) — naive `due_at` is Asia/Riyadh (`SCHEDULE_TZ` override), not UTC |
| Burned-in subtitles (local Whisper) | Deployed (round 6) — render default ON, SRT + libass captions, graceful fallback; DejaVu font + libass in the image |
| Owner go-live kit | Deployed (round 6) — `scripts/go-live-check.ps1`: 13-lane table, dry-run warning, registry cross-check, `-Require` gate |
| Env pass-through | Deployed (round 6) — every owner lane name is now passed through by the content-factory compose file; `.env.example` documents all keys |
| Cloud motion adapter (kie Kling / WaveSpeed Seedance / fal / Replicate) | Wired, PROVISIONAL — `motion.py`, `POST /creator/motion`; documented list prices: Kling $0.0755/s 720p, Seedance $0.18/s 480p, fal ~$0.095/s 720p, Replicate ~$0.10/s 720p; kie/WaveSpeed image-to-video needs a public URL (no base64); fal/Replicate are text-to-video only, model id from `FAL_MODEL`/`REPLICATE_MODEL` |
| Media retention / orphan cleanup | Deployed (round 8) — `retention.py`, weekly dry-run cleanup job, `GET /creator/retention`, `POST /creator/retention/cleanup` (dry-run unless `dry_run=false`); never deletes a referenced file |
| QA hardening (round 9) | Deployed — singleton job chains + stale-run recovery, worker liveness in `/health`, no blocking lanes, no token in logs, input hardening (negative ids, urn UUIDs, NUL/control chars, non-string scalars), retryable-aware queue, transient audio cleanup; 1,316 tests |

### What one person must do (nothing else blocks the system)

1. `BUFFER_TOKEN` — real publishing.
2. Any one video lane: Modal **or** Kaggle (free) **or** kie (paid).
3. `PEXELS_API_KEY` — free stock; `PIXABAY_API_KEY` optional second choice.
4. Platform developer apps — Postiz scale-out; Buffer covers 3 channels meanwhile.
5. Optional: `FISH_API_KEY` (hero voice), `WAVESPEED_API_KEY` (hero video), Telegram bot vars
   (weekly report delivery). Phone alerting is already wired: the Kuma push monitors
   `factory-worker`/`backup-freshness` notify through the existing `telegram` channel. If the bot
   token is ever added or replaced, run `pwsh -File C:\lab\scripts\alerting-setup.ps1` once — it reads
   `D:\lab-data\exports\telegram-bot.txt` and (re)creates/links the single channel, no code change.

Everything in "Keyed" is already wired end-to-end: the provider registry reports `configured: true`
on the next `/creator/providers` call after the env var exists and content-factory is restarted.

---

## Image CVE ledger — scan 2026-11-22 (Trivy 0.58.1)

Method: `scripts/scan-images.ps1` (pinned `aquasec/trivy:0.58.1`, cached vuln DB in the `trivy-cache` volume).
Earlier rounds pulled Docker Hub/mcr images remotely and scanned `ghcr.io/*` or locally built tags from a
`docker save` archive (registry pulls for ghcr hang here); today every image is scanned by id through the
Docker socket (see Current state). Raw JSON per image:
`D:\lab-data\reports\trivy\<stamp>\`; rolled-up current state: `D:\lab-data\reports\trivy\summary-current.json`.
Tar scans need `--timeout 30m` for multi-GB images (the Trivy default 5 min aborts a 4.9 GB archive with
`context deadline exceeded`, which silently produced an empty JSON on the first postiz attempt — always
check the JSON is non-empty before trusting a "0 findings").

### Current state (21 images: the 2026-11-15 set of 20 + `open-webui:local`)

The 20 rows below were reproduced 2026-11-15 23:16 by `pwsh -File scripts\scan-images.ps1`
(`summary-current.json` holds those 20; vane stays below as a history row only). The `open-webui:local`
row was added 2026-11-16 01:37 with the same command and the same cached DB, so the platform total
below is the 20-image total plus that one row (a full re-run of `scan-images.ps1` re-derives all 21).

Scanned by image id through the Docker socket (`trivy image --image-src docker --skip-db-update`), which is
seconds per image instead of minutes: no registry pulls, no `docker save`, DB cached in `trivy-cache`.

**Authoritative refresh 2026-11-22 04:49 — full re-scan of all 23 lab images by image id
(`scripts\scan-images.ps1`, cached DB): 165 CRITICAL (126 fixable) / 4426 HIGH.**
Raw JSON: `D:\lab-data\reports\trivy\20261122-0419\`. A non-zero exit from `scan-images.ps1` is the
documented signal ("a CRITICAL has a fix available"), not a script failure.

| image | CRITICAL | fixable | HIGH |
|---|---|---|---|
| comfyui (stopped, isolated) | 117 | 100 | 2108 |
| postiz | 15 | 12 | 399 |
| open-webui | 13 | 4 | 459 |
| uptime-kuma 1.23 (EOL) | 9 | 9 | 122 |
| postgres (pgvector pg17) | 4 | 1 | 139 |
| changedetection | 4 | 0 | 126 |
| whisper-asr / tts / content-factory | 1 each | 0 | 104 / 353 / 344 |
| phoenix / twenty (+worker) / n8n / umami / litellm / ollama / caddy | 0 | 0 | 89 / 76 / 18 / 5 / 3 / 3 / 2 |
| browserless, garage, redis, searxng, temporal, vaultwarden | 0 | 0 | 0 |

Fixable owners in order: **comfyui 100, postiz 12, uptime-kuma 9, open-webui 4, postgres 1**.
ComfyUI is stopped and `basic_auth`-gated pending migration, so its 100 fixable criticals are not
reachable through any listener right now. `changedetection`'s 4 are unfixable in 0.70.3 and its admin
UI is now behind Caddy `basic_auth`.

### Bumps 2026-11-22 (measured, same Trivy/pinned DB)

| image | from | to | CRITICAL before -> after (fixable) |
|---|---|---|---|
| uptime-kuma | `1.23.17-alpine` (EOL line) | `2-slim@sha256:f2a9bc85…` = 2.5.12 | 9 (9) -> 11 (6) |
| n8n | `2.47.7` | `2.48.7@sha256:fabce3e9…` | 0 (0) -> 0 (0) |
| open-webui | `local` v0.13.3 | `local` v0.13.4 (rebuilt from the upstream tag) | 13 (4) -> **13 (4)** — no change |

Kuma 1.23 was EOL (no future fixes) and its heartbeat DB migrated cleanly (18/18 monitors, "Aggregate
Table Migration Completed"); the 2-slim base carries two more CRITICALs but two fewer *fixable* ones and
will keep receiving fixes. Pre-migration DB snapshot: `D:\lab-data\backups\pre-kuma2\kuma-pre2.db`.
`postiz` was already at upstream `:latest` (`sha256:2ddef321…` unchanged) — its 12 fixable CRITICALs
have no published fix. `pgvector` has no newer PG17 build. ComfyUI stays stopped/isolated.
open-webui was rebuilt from v0.13.4 (BUILD_HASH `v0.13.4-local`, image `05924e37…`, healthy, chat 200) but
its 4 fixable CRITICALs survive the release bump — they live in the pinned base images/dependency tree,
not in the app code. Rolling back is `docker tag open-webui:local-0.13.3 open-webui:local` + recreate.

### Historical rounds (superseded by the table above; kept for the bump history)

New rows since the 21-image set:
`content-factory:0.1.0` **1 / 0 / 281** (was 0 / 0 / 47 — the jump is the render dependency chain:
ffmpeg 7.1.5, libass9, fonts-dejavu-core from Debian 13; the single CRITICAL is no-fix libxml2) and
`tts` (Kokoro, `hwdsl2/kokoro-server@sha256:f4d8160c…`) **1 / 0 / 291** (same no-fix
`CVE-2026-6653` in libxml2). `twenty`/`twenty-worker` now count as two image rows (76 HIGH each,
0 critical). Fixable-critical owners at that scan: comfyui 90, umami 13 (round-10 bump -> **0**, see below),
uptime-kuma 9, postiz 3, open-webui 4, postgres 1. Raw JSON: `D:\lab-data\reports\trivy\20261116-0853\`; the
`summary-current.json` roll-up now holds all 23 rows. Neither new CRITICAL is fixable, and the
ffmpeg/libass HIGHs are the price of rendering on the box — a deliberate trade documented in
`docs/MEDIA.md` / round-2 notes, not an accidental drift.

**Refresh 2026-11-21 01:14 — `content-factory:0.1.0` re-scanned alone after the motion-lane rebuild
(`sha256:417e551d…`, 1.12 GB): 1 CRITICAL (0 fixable) / 344 HIGH.** Method note: the 2026-11-18 disk
cleanup removed the `trivy-cache` volume, so `--skip-db-update` now fails with *"cannot be specified
on the first run"* — the first scan after any rebuild downloads the ~135 MB DB again (~5 min here).
That makes these numbers **not** directly comparable to the 08:53 row: the DB is 5 days newer and the
image gained the beat lane's dependency chain (`librosa` 1.0.1 → numpy 2.5.5, scipy 1.18.1,
scikit-learn 1.9.1, numba 0.68.1, llvmlite 0.50.0, soundfile, soxr, pooch, msgpack, joblib), so HIGH
went 281 → 344. The single CRITICAL is the same no-fix `CVE-2026-6653` in Debian's libxml2; **no new
fixable critical, and no new image row** — the platform roll-up in the paragraph above
(145 / 107 / 4056) was **not** re-derived, because only this one image was re-scanned. Raw JSON:
`D:\lab-data\reports\trivy\20261121-0114\content-factory.json`.

| Image | CRITICAL | fixable | HIGH | note |
|---|---:|---:|---:|---|
| `ghcr.io/ai-dock/comfyui:v2-cuda-12.1.1-base-22.04` | **106** | 90 | 1972 | ai-dock has no newer base (all 48 tags = CUDA 12.1.1 / Ubuntu 22.04); dominates the total |
| `n8nio/n8n:2.47.7` | 0 | 0 | 18 | stable channel; the 10 fixable criticals were 1.x-only |
| `louislam/uptime-kuma:1.23.17-alpine` | 9 | 9 | 122 | 1.23 is EOL; 2.5.11 measured worse (15/652) |
| `ghcr.io/gitroomhq/postiz-app` | 6 | 3 | 366 | scanned by image id; the 4.9 GB tar scan aborts |
| `pgvector/pgvector` (PG 17.12) | 4 | 1 | 140 | 3 OS criticals have no Debian 12 fix; 1 is Go stdlib in the image |
| `content-factory:0.1.0` | 1 | 0 | **344** | re-scanned 2026-11-21 01:14 by image id (`sha256:417e551d…`) after the sfx/beat rebuild; was 1 / 0 / 281 at the 08:53 scan — the +63 HIGH is the beat lane's numpy/scipy/sklearn/numba chain plus a 5-day-newer DB; the 1 CRITICAL is no-fix `CVE-2026-6653` (libxml2). Rebuilt again 2026-11-21 02:12 for the dashboard surface (`sha256:7b7e6da0…`, app code only — **same dependency set, not re-scanned**), so these numbers still describe the image |
| `litellm v1.109.1` / `caddy 2.11.9` / `ollama 0.40.16` | 0 | 0 | 3 / 2 / 3 | |
| `vaultwarden-alpine`, `browserless`, `garage`, `redis`, `temporal` | 0 | 0 | 0 | clean |
| `itzcrazykns1337/vane:full-v1.12.2-amd64` | **137** | 128 | 2110 | removed 2026-11-15 (137 CRITICAL): unmaintained, 8 GB image, worst per-GB of the new set. Row kept for history — not in the totals below |
| `whisper-cpp:local` (whisper.cpp v1.9.5, debian bookworm) | 1 | 0 | 105 | local build, scanned by image id 2026-11-15; the 1 CRITICAL is zlib `CVE-2023-45853` with no Debian fix; rebuild = `docker compose --project-directory compose/apps/whisper build`; internal-only, no vhost; model `ggml-small.bin` from `https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin` (487,601,967 B, sha256 `1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b`) at `D:\lab-data\whisper\`; the model is covered since `dir-whisper-20261116-0012.tar.gz` (446.8 MB, verified to contain `whisper/ggml-small.bin`); earlier dumps were empty |
| `open-webui:local` (open-webui v0.13.3, node 22 build + python 3.12 slim/trixie) | 13 | 4 | 381 | local build, scanned by image id 2026-11-16 (`sha256:8be40432…`; the compose-built tag `a8494b0b` has the same 21 layers, so this row covers the running container); the project's own Dockerfile from the v0.13.3 release tarball (ghcr layers never fetch here), bases pinned `node:22-alpine3.20@sha256:2289fb1f…` + `python:3.12-slim-trixie@sha256:5e2bdb1b…`; no registry digest — the documented `build:` exception, same as `content-factory:0.1.0` and `whisper-cpp:local`; the 4 fixable criticals are upstream Python pins (Authlib 1.9.0, PyJWT 2.14.0, sentence-transformers 5.6.0, unstructured 0.24.0), the other 9 are Debian 13.7 packages with no trixie fix yet (libmariadb, libxml2, chromadb); rebuild = `docker compose --project-directory compose/apps/open-webui build`; vhost `chat.lab.internal` (200), passes through Caddy only |
| `ghcr.io/umami-software/umami:3.5.0` (`@sha256:b64f40400d77…`) | **0** | 0 | 4 | bumped in round 10 (was `postgresql-v2.16` 13 / 13 / 110); v3 keeps the Postgres datasource via `@prisma/adapter-pg`; the 4 HIGH are `undici` 6.28.0 bundled in the Next.js 16 standalone build (fix line 6.28.1+, not user-replaceable) |
| `dgtlmoon/changedetection.io:0.70.3` | 4 | 0 | 127 | no fix available in this tag |
| `arizephoenix/phoenix:version-21.1.0` | 0 | 0 | 89 | internal-only |
| `twentycrm/twenty:v2.58.2` | 0 | 0 | 76 | |
| `searxng/searxng:2026.11.15-2d500cb6b` | 0 | 0 | 0 | clean |

**Platform total (round 10, after the umami bump): 145 CRITICAL (107 fixable) / 4056 HIGH over 23
images. Without ComfyUI: 39 critical (17 fixable).** The 21 rows in the table above sum to
143 / 107 / 3455; the 23-container roll-up adds the three rows that live in the 08:53 paragraph
(`content-factory:0.1.0` 1 / 0 / 281, replacing its 0 / 0 / 47 row already in the table; `tts`
1 / 0 / 291; `twenty-worker` 0 / 0 / 76) -> 143+1+1 = **145**, 107+0 = **107**,
3455-47+281+291+76 = **4056**.

Arithmetic: the 08:53 roll-up measured 158 / 120 / 4162 over 23 containers (table basis before the
umami bump: 156 / 120 / 3561 over 21 rows, reconciled by the three rows above). Round 10 measured
umami at 13 / 13 / 110 before and 0 / 0 / 4 after the bump — a delta of -13 critical, -13 fixable,
-106 HIGH: 158-13 = **145**, 120-13 = **107**, 4162-110+4 = **4056**; table basis 156-13 = **143**,
3561-110+4 = **3455**. ComfyUI-free figures: 145-106 = 39 critical, 107-90 = 17 fixable (table basis
37 / 17).

Derivation if you need to re-add a row: the pre-Vane set was 341 crit / 286 fixable / 6461 HIGH;
removing vane gives 204 / 158 / 4351, then the whisper-asr swap (62 crit / 42 fixable / 1276 HIGH ->
1 / 0 / 105) gives 143 / 116 / 3180, then open-webui's row gives 156 / 120 / 3561, then round 10
replaces the umami row (13 / 13 / 110 -> 0 / 0 / 4) to give today's 143 / 107 / 3455 on the table
basis. The expansion set
that remains is 18 CRITICAL (13 fixable) / 507 HIGH — whisper alone is 1 of those.

### ComfyUI: why it stays, and the compensating controls

ai-dock's registry only has CUDA 12.1.1 / Ubuntu 22.04 builds (`v2-*` tags, last at v0.2.7; verified
2026-11-16 over all 48 tags: only cuda 11.8.0 / 12.1.0 / 12.1.1 on 22.04), so there is no
drop-in patched base. Replacing it means a different image layout (our entrypoint upgrades ComfyUI, installs
ComfyUI-GGUF, disables cloudflared) plus Pascal-GPU verification. Compensating controls in place: `core_gpu` network (only caddy + content-factory + itself), no published
ports, `core_edge` only, behind Caddy basic auth, `cap_drop: ALL`, no Docker socket. Migration to a maintained
image is a project of its own, not a security patch.

**Round-10 attempt (2026-11-16): built, partially verified, aborted by the Docker VM memory ceiling.**
A local rebuild (`compose/heavy/comfyui-build/`, Dockerfile + constraints + smoke script + README) was
built and started: `nvidia/cuda:12.6.3-cudnn-runtime-ubuntu24.04`, Python 3.12.3, torch 2.6.0+cu126
(`arch_list` includes `sm_50/sm_60/sm_70/sm_75/sm_80/sm_86/sm_90`, Pascal `(6,1)` supported), ComfyUI
v0.3.77, GGUF/Manager/essentials pinned. **SDXL text-to-image passed** (86.2 s, peak 5211 / 6144 MiB,
841,691 B output). The **Z-Image** lane wedged the Docker Desktop 20 GB VM twice: ComfyUI 0.3.77 on torch
2.6 enables async weight offloading with a 19,003 MiB pinned-memory pool, and the 7.5 GB Qwen3-4B text
encoder on a 6 GB Pascal card pushes the VM to 19,227/20,003 MiB + full swap. Both times
`wsl --terminate docker-desktop` was required; the stack auto-recovered (restart: unless-stopped) and the
old image stayed pinned. Next step is documented in the build README: add `--disable-async-offload`
(then `--disable-pinned-memory`) and test Z-Image first with only one ComfyUI instance alive. The ledger
above intentionally keeps the current 106/90/1972 row — no candidate measurement exists.

### Decisions needed (migrations, not patches)

| Image | Why it waits |
|---|---|
| `vane` 137 crit (128 fixable) | RESOLVED 2026-11-15: removed from the platform (container, `compose/apps/vane`, `ask` vhost, hosts name, Kuma monitor). Too unmaintained to patch: last release Apr 2026, 8 GB image, fixable set is base-OS packages. |
| `whisper-asr` 62 crit (42 fixable) | RESOLVED 2026-11-15: replaced by `whisper-cpp:local` (whisper.cpp v1.9.5 built on pinned debian:bookworm-slim) -> 1 crit / 105 high. ghcr.io blobs are throttled here, so the image is built locally from a GitHub source tarball. Internal-only (no vhost). |
| `uptime-kuma` 9 fixable | 1.23 is EOL and 2.x measures worse; migrating the monitor DB buys nothing yet. |
| `pgvector` 1 fixable | Round-10 confirmed no PG 17 build can fix it: the deployed digest `b513c485…` **is** `0.8.7-pg17-bookworm`, the newest published PG 17 build (2026-11-12), and the only newer PG 17 build (`pg17-trixie`, Debian 13) still carries the same fixable `CVE-2025-68121` (Go stdlib 1.24.6 in `gosu`) while measuring 2 crit / 149 HIGH vs 4 / 140 — a base-OS change buys nothing on the fixable set and adds 9 HIGH. Needs an upstream postgres-image rebuild (gosu on Go ≥1.24.13); PG 18 would be a major-version migration. |
| `comfyui` 106 | see above. |
| `open-webui` 13 crit (4 fixable) | Upstream Python pins (Authlib, PyJWT, sentence-transformers, unstructured) — patching them means differencing the app image, and the Debian 13 criticals are no-fix. Tracked in the ledger, rebuilt from the release tarball on a base bump. |

### Round-10 (2026-11-16): postiz + open-webui already at the newest upstream release

Round-10 measured whether a bump would help here. Both images are already at their newest upstream
release, so the rows and totals above are unchanged by measurement, not by omission. Both rows were
re-scanned today with the pinned Trivy (`aquasec/trivy:0.58.1 image --image-src docker
--skip-db-update --timeout 30m`, scanned by image id, JSON size checked before parsing: 1.73 MB and
1.33 MB) and reproduce exactly — postiz 6 crit / 3 fixable / 366 HIGH, open-webui 13 / 4 / 381. Raw
JSON: `D:\lab-data\reports\trivy\20261116-1734\postiz-baseline.json` and
`D:\lab-data\reports\trivy\20261116-1740\openwebui-baseline.json`. **No total changes.**

**postiz — the pin already is the newest release.** `ghcr.io/gitroomhq/postiz-app@sha256:2ddef321724f…`
is the `linux/amd64` manifest of **v2.26.0** (tag index `sha256:875e61ac…`, identical to `latest`;
released 2026-11-13, image built 2026-11-13T18:32Z). The registry tag list is 561 tags and **nothing is
above v2.26.0**; GitHub lists no newer release. The 3 fixable CRITICALs are app dependencies bundled
inside the prebuilt image — `@sentry/nextjs` 10.56.0 (CVE-2026-114139, fix 10.75.2), `tar` 7.4.3
(CVE-2026-59873, fix 7.5.19) and the Rust `zip` 4.6.1 (CVE-2026-115905, fix 9.0.5) — so no tag can
clear them; that needs an upstream rebuild or a forked layer, i.e. a project, not a pin bump. The other
3 CRITICALs are no-fix Debian 12 packages (libsqlite3, linux-libc-dev, zlib). The rolling `main` tag
(index `sha256:b102c301…`) is a development build, not a release, and was deliberately not evaluated: it
would need a 4.9 GB pull plus full behavioural re-verification with no release notes to check. Left
unchanged; verified after the investigation: `postiz.lab.internal` 307, `/auth` 200, pm2
frontend+backend+orchestrator all `online`, 0 migration lines in 2494 log lines for the current run.

**open-webui — no newer release exists and the pins are not fixed upstream.** v0.13.3 is both the newest
GitHub tag and the newest release (2026-11-08); there is no v0.14+. The rebuild gate was "do the
requirement pins show the 4 fixable CRITICALs resolved" and they do not: upstream `main`'s
`backend/requirements.txt` is **byte-identical** to v0.13.3's (SHA256 `947F986D…` for both
`requirements.txt` and `requirements-slim.txt`) and still pins `authlib==1.7.2` (CVE-2026-96760, fix
1.9.0), `PyJWT[crypto]==2.13.0` (CVE-2026-102268, fix 2.14.0), `sentence-transformers==5.5.1`
(CVE-2026-68770, fix 5.6.0) and `unstructured==0.22.31` (CVE-2026-71428, fix 0.24.0). Upstream
dependabot proposed every one of those bumps and **all were closed, none merged** (#33516/#33483
authlib→1.9.1, #31725 pyjwt→2.15.0, #31737/#31713 sentence-transformers→6.1.0, #31760/#29359
unstructured→0.27.x, plus #27942/#27899 which proposed versions above the fix line) — the pins are
load-bearing on purpose. A multi-GB rebuild from any ref would reproduce the identical 4 fixable
CRITICALs, so it was **not attempted**. Left unchanged; `chat.lab.internal` 200, container healthy with
0 restarts, `/health` `{"status":true}`. The four CVEs are real (Authlib JWS verification bypass, PyJWT
auth bypass, sentence-transformers RCE via the import guard, unstructured SSRF in URL partitioning), but
the exposed surface is one internal single-user instance: Caddy-only ingress, `WEBUI_AUTH=true`,
`ENABLE_SIGNUP=false`, no published port. The fix has to come from an upstream release that accepts
these bumps, or from a fork — a decision, not a patch.

### Round-10 (2026-11-16): umami bumped to 3.5.0; postgres/pgvector already at the newest PG 17 build

Both scope-A images were re-scanned today with the pinned Trivy (`aquasec/trivy:0.58.1 image --image-src
docker --skip-db-update --timeout 30m --severity HIGH,CRITICAL`, scanned by image id; the JSON was
checked non-empty before parsing: 512,678 B umami baseline, 606,298 B postgres baseline, 41,720 B umami
3.5.0). Raw JSON: `D:\lab-data\reports\trivy\cve-a\baseline\{umami,postgres}.json` and
`D:\lab-data\reports\trivy\cve-a\candidates\{umami-3.5.0,umami-2.20.2,pg17-trixie}.json`.

**umami — 13 CRITICAL (13 fixable) / 110 HIGH -> 0 CRITICAL (0 fixable) / 4 HIGH.**
`ghcr.io/umami-software/umami:postgresql-v2.16@sha256:3ac884f5…` (Alpine 3.21.3, Next.js 15.0.4, built
2025-02-22) became `ghcr.io/umami-software/umami:3.5.0@sha256:b64f40400d77bcadd39cf5c62a1e368c99524ca442024f96e1133355a19a5dbc`
(Alpine 3.24.4, Next.js 16.4.2; tag published 2026-11-12). The old 13 were `CVE-2025-29927` plus four
more Next.js advisories on 15.0.4 (`CVE-2025-55182`, `CVE-2026-75604`, `GHSA-2464-fhr4-w9xw`,
`GHSA-2xp9-vwfh-vxw4`), `CVE-2026-111497` brotli-libs, `CVE-2026-31789` libcrypto3/libssl3,
`CVE-2026-9277` shell-quote and `CVE-2026-59873` tar — every one fixable, but the `postgresql-v*` line
tops out at `postgresql-v2.20.2`, re-measured today at **11 CRITICAL (11 fixable) / 147 HIGH** (Next
15.5.9), so that naming line cannot be made clean. Umami v3 dropped the datasource tag prefix: the plain
`3.x` tags are Postgres-only (`@prisma/adapter-pg` and `DATABASE_URL: postgresql://…` in upstream's own
v3.5.0 compose file), so the datasource is unchanged. GHCR pulls did work today for this image (297.6 MB,
~10 min; `docker pull` progress only looked stalled because it was piped through `Select-Object`) — the
earlier "ghcr hangs" note above was the multi-GB open-webui case.

Verified after `docker compose --project-directory compose/apps/umami up -d`: container recreated from the
pinned digest with 0 restarts; Prisma migrations applied 7 -> 27 (`All migrations have been successfully
applied`, 0 unfinished rows in `_prisma_migrations`); data preserved (1 user; a pre-upgrade dump was taken
first at `D:\lab-data\backups\pre-cve-a\umami-20261116-pre-3.5.0.dump`, 32,280 B); `/api/heartbeat` 200
`{"ok":true}` in-container; `https://stats.lab.internal/` 200 and `/login` 200 titled `Login | Umami`;
no error lines in the new container log. A `healthcheck` on `/api/heartbeat` was added so "healthy" is
observable (the v2 compose had none). One gate line had to change: v3 renders the login page at `/`
(200) where v2 redirected to `/login` (307), so `scripts/selftest.ps1`'s `stats.lab.internal` expectation
moved 307 -> 200; `scripts/lint.ps1` clean, `scripts/selftest.ps1` 8/8 PASS, `scripts/system-selftest.ps1`
8/8 PASS.

**postgres/pgvector — no bump possible; left unchanged at 4 CRITICAL (1 fixable) / 140 HIGH.**
The deployed pin `pgvector/pgvector@sha256:b513c485…` **is** `0.8.7-pg17-bookworm`, the newest published
PG 17 build (PostgreSQL 17.12, image built 2026-11-12T23:10Z; `pg17`, `pg17-bookworm` and
`0.8.7-pg17*` all resolve to that digest). The only newer PG 17 build is `pg17-trixie`
(`sha256:89947206…`, Debian 13), measured today at **2 CRITICAL (1 fixable) / 149 HIGH**: the two
bookworm OS criticals (`CVE-2025-7458` libsqlite3, `CVE-2023-45853` zlib) drop out, but `CVE-2026-6653`
libxml2 remains and — decisively — the single fixable CRITICAL `CVE-2025-68121` (Go stdlib 1.24.6 inside
`/usr/local/bin/gosu`) is identical in both images because both embed the same upstream gosu build. It
would also add 9 HIGH and move the DB to a different Debian release, so it was not deployed; PG 18
(`pg18*`) is a major-version migration, out of scope. Control evidence: `select version()` returns
`PostgreSQL 17.12 (Debian 17.12-1.pgdg12+1)` in every database (`factory`, `n8n`, `postgres`, `postiz`,
`twenty`, `umami`) and `extversion = 0.8.7` for `vector` in `factory` (`<not installed>` elsewhere, as
before).

### History — original scan before any patch

| Image | CRITICAL | of which fixable | HIGH | Note |
|---|---:|---:|---:|---|
| `n8nio/n8n:1.120.4` | 46 | 46 | 390 | **fixed in round 11**: now `1.123.96` → 10 crit / 66 high |
| `ghcr.io/berriai/litellm:v1.74.9-stable` | 20 | 20 | 177 | **fixed in round 12**: now `v1.109.1` → 0 crit / 3 high |
| `louislam/uptime-kuma:1.23.16` | 17 | 14 | 201 | **fixed in round 12**: now `1.23.17-alpine` → 9 crit / 122 high. Kuma 2.5.11 measured too (15 crit / 652 high) and rejected: no real CVE win for a schema migration |
| `caddy:2.10-alpine` | 6 | 6 | 100 | **fixed in round 11**: now `2.11.9-alpine` → 0 crit / 2 high |
| `vaultwarden/server:1.37.5` (Debian) | 4 | **0** | 168 | replaced in round 14 by the alpine variant (0 crit / 0 high) |
| `content-factory:0.1.0` (our build) | 0 | 0 | 55 → **47** | rebuilt round 13: pinned base digest + `apt-get upgrade` in the image + deps bumped (fastapi 0.163, uvicorn 0.54, psycopg 3.3.9, python-multipart 0.0.33). All remaining 47 HIGH have **no fix available** from Debian yet |
| `ghcr.io/browserless/chromium:v2.63.1` | 0 | 0 | 0 | clean |
| `ollama/ollama:0.40.16` | 0 | 0 | 3 | clean |
| `dxflrs/garage:v2.5.0`, `redis:7.4-alpine`, `temporalio/temporal` | 0 | 0 | 0 | clean |
| `ghcr.io/ai-dock/comfyui:v2-cuda-12.1.1-base-22.04` | not scanned | — | — | 8.9 GB image; `docker save` scan took >20 min, abandoned. Revisit with a registry-based scan or a CI runner |
| `pgvector/pgvector` (tar scan) | 4 | 0 | 140 (25 fixable) | 3 OS criticals have no Debian 12 fix (libsqlite3, libxml2, zlib); 1 is Go `stdlib` 1.24.6 → fixed in 1.24.13+ (inside the image, not user-replaceable) |
| `ghcr.io/gitroomhq/postiz-app` (tar scan) | unscanned | — | — | layer post-analysis aborts on the 4.9 GB archive (see current state) |

### Triage plan (one image per change, verify after each)

1. `caddy` — lowest risk, highest leverage (every service goes through it). Bump the patch tag, reload, re-run the endpoint matrix.
2. `n8n` — biggest count. Needs a stopped-stack patch bump, then `n8n-sync.ps1` + verify-live/rag-daily test runs and a DB backup beforehand.
3. `uptime-kuma` — 1.x → latest patch in the 1.x line first (2.x is a migration, separate decision).
4. `litellm` — bump to the current stable; re-run `/v1/embeddings` (RAG) and `/rag/ask`.
5. `vaultwarden` — nothing to do until upstream publishes fixes; keep pinned, re-scan monthly.
6. `content-factory` — rebuild on a newer slim base when next touched (55 HIGH are base-image packages).

Rule: never `:latest` (lint enforces pinning). Bump to a concrete tag or digest, then update the ledger.

### Applied so far (each verified after the change)

| Date | Image | From → To | Evidence |
|---|---|---|---|
| 2026-11-14 | caddy | 2.10-alpine → 2.11.9-alpine@sha256:003a9780… | 6 crit/100 high → 0 crit/2 high; all 8 vhosts 200/302/401/307 as before; tailnet route 302; signed verify webhook 200; lint: clean |
| 2026-11-14 | n8n | 1.120.4 → 1.123.96@sha256:20c9f06f… | 46 crit/390 high → 10 crit/66 high; DB dump + n8ndata volume backed up first; both workflows auto-activated; n8n-sync.ps1 says live == committed; verified webhook 200/500; rag-daily executed success and re-ingested |
| 2026-11-14 | uptime-kuma | 1.23.16 → 1.23.17-alpine@sha256:9842072171… | 17 crit/201 high → 9 crit/122 high; DB auto-migrated (Database Patch 2.0 Process); admin login 302; all 8 monitors present and beats UP; Telegram channel intact |
| 2026-11-14 | litellm | 1.74.9-stable → 1.109.1@sha256:11175975… | 20 crit/177 high → 0 crit/3 high; /health/liveliness 200 internally, embed returns 1024 dims, /rag/ask answered with a citation, Kuma reports litellm live beat: 1 200 - OK |
| 2026-11-14 | content-factory (our build) | base pinned to python:3.12-slim@sha256:5e2bdb1b…, apt-get upgrade added, deps bumped | 55 HIGH → 47 HIGH, 0 CRITICAL; every remaining HIGH is FixedVersion: none (Debian-side, nothing to apply). /health 200, unauth 401, /ingest + /rag/ask + /verify + /review all pass, full rag-regression.py 6/6 PASS |
| 2026-11-14 | vaultwarden | 1.37.5 (Debian) → 1.37.5-alpine@sha256:bbe684a0… | 4 crit/168 high → **0 crit/0 high**; same /data volume, /alive 200, /admin 200, db.sqlite3 + sa_key.pem intact |
| 2026-11-14 | scan coverage | pgvector + postiz scanned from docker save archives | pgvector: 4 crit (3 no-fix OS, 1 Go stdlib), 140 high (25 fixable); postiz: 0/0. Only comfyui remains unscanned (8.9 GB) |
| 2026-11-16 | open-webui | `ghcr.io/open-webui/open-webui:main@sha256:59b912d4…` (never pulled — ghcr blobs unreachable) → locally built `open-webui:local` (v0.13.3) | 13 crit (4 fixable) / 381 HIGH; `/health` 200 internally and through Caddy (`chat` 200, was 502), container healthy with 0 restarts, Kuma `open-webui` monitor UP by itself, lint clean, gate 8/8 PASS | 10 crit/66 high → **0 crit/18 high**; pg dump + n8ndata tar taken first and the dump verified to contain the n8n DB + workflow_entity rows; 2.x DB migrations ran clean on boot; both workflows published and `n8n-sync.ps1` says live == committed; signed webhook 200 / 500 / 401; rag-daily executed success (1/1 source ok); restore drill PASSED on the post-migration dump |
| 2026-11-16 | umami | `postgresql-v2.16@sha256:3ac884f5…` -> `3.5.0@sha256:b64f4040…` | 13 crit (13 fixable) / 110 HIGH -> **0 crit (0 fixable) / 4 HIGH** (measured, Trivy 0.58.1, JSON 512,678 B -> 41,720 B); Prisma migrations 7 -> 27 clean, 1 user preserved after a pre-upgrade `pg_dump`, `/api/heartbeat` 200 `{"ok":true}`, `stats.lab.internal` 200 + `/login` 200, 0 restarts, no error logs, healthcheck added; `selftest.ps1` vhost expectation 307 -> 200 (v3 renders login at `/`); lint clean, selftest 8/8, system-selftest 8/8 |
| 2026-11-16 | postgres/pgvector | no change — measured, no newer PG 17 build exists | deployed `b513c485…` = newest `0.8.7-pg17-bookworm`; `pg17-trixie` measured 2 crit (1 fixable) / 149 HIGH and still carries the same fixable `CVE-2025-68121` (gosu / Go 1.24.6) → not fixable safely without an upstream rebuild; PG 17.12 + `vector` 0.8.7 verified in all 6 databases |

## Related

[README](../README.md) · [AGENTS](../AGENTS.md) · [Architecture](ARCHITECTURE.md) · [Content](CONTENT.md) · [Media](MEDIA.md) · [Agent tooling](AGENT-TOOLING.md)
