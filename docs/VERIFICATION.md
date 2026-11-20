# Verification ledger — how to prove each phase still works

Run these after any change. Every line was executed on 2026-11-14 unless marked USER (needs you).
Last full pass: 2026-11-16 (open-webui local build) — all rows green; only the USER block is outstanding.
`docker compose --project-directory C:\lab\compose\<stack> config --quiet` must exit 0 before any restart.

## Invariants (run first)
| Phase | Command | Expected |
|---|---|---|
| Compiled invariants | `pwsh -File C:\lab\scripts\lint.ps1` | `lint: clean`; checks only-caddy-publishes, cap_drop ALL + no-new-privileges + `cap_add` allowlist, pinned images by `@sha256` (local `build:` exempt), network membership (`core_data` internal; browserless only `core_render`; comfyui only `core_gpu`; only content-factory bridges data↔render), no docker.sock/privileged, Caddy sites vs hosts list, no tracked secrets. `stack.ps1 up` refuses to start a stack when this fails. |
| Change gate | `pwsh -File C:\lab\scripts\selftest.ps1` | every step PASS, exit 0; `-SkipLive` for the offline half |
| Image CVEs | `pwsh -File C:\lab\scripts\scan-images.ps1` | per-image CRITICAL/HIGH table, JSON under `D:\lab-data\reports\trivy\`; findings + triage in `docs/SECURITY-SCAN.md` |

## Stack and routing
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

## Content factory, generation and storage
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
| Lipsync lane (provisional) | `POST /creator/lipsync/{asset_id}` form `audio_asset_id=<id>` | without `HEDRA_API_KEY`: `503` `{"detail":"lipsync lane not configured: HEDRA_API_KEY"}`; missing audio id → `400`; `/creator/providers.lipsync` reports `provisional: true`, `configured: false`; the live API shape is **unverified** — first call must follow `docs/APP-LIPSYNC.md` |
| Cloud motion (provisional) | `POST /creator/motion` form `provider=kling_kie&prompt=…` | without keys: `503` naming the env var; `/creator/providers.motion` shows both lanes `provisional: true`, `configured: false`, `supports.image_base64: false`; text-to-video is the only path that needs no public URL — a local `image_asset_id` without `image_url` is refused with a clear error once keys exist; first live call follows `docs/APP-MOTION.md` |
| Media retention | `GET /creator/retention`; `POST /creator/retention/cleanup` (dry-run default) | JSON plan with `scanned/referenced/orphan_older_than/orphans`; cleanup defaults to `dry_run: true, deleted: 0`; `days=-5` → `400`; a weekly `cleanup` job is queued (~7 days out) and runs with `MEDIA_RETENTION_DRY_RUN=1`; referenced files are never deleted (live check: orphan removed, referenced asset + row intact) |
| Owner go-live checklist | `pwsh -File C:\lab\scripts\go-live-check.ps1` (`-Require buffer,pexels` turns it into a hard gate; `-Verbose` echoes commands) | 14-lane table (10 owner-keyed incl. the 3 provisional lanes `kling_kie`, `seedance_wavespeed`, `hedra_lipsync`; 4 lab-owned) with lane / state / env needed / exact next action, read from the env of the running content-factory container (names only: `NAME=set` or `NAME=missing`, plus the `PUBLISH_DRY_RUN` value, never a secret); dry-run warning while `PUBLISH_DRY_RUN` is not `0` (setting `BUFFER_TOKEN` alone still stops every publication at `processing` — needs `PUBLISH_DRY_RUN=0` + `up -d --build`); registry cross-check via `GET /creator/providers` from inside the container (12 providers; `lipsync provisional=true`; `motion provisional` kling_kie/seedance_wavespeed=true) flags env-vs-`configured` mismatches (means a restart is needed) and `.env` keys that have not reached the process, 0 today; PROVISIONAL lanes are wired end-to-end but never called with a live key — `kling_kie` `$0.0755/s at 720p std`, `seedance_wavespeed` `$0.18/s at 480p / $0.36/s at 720p` (list-price estimates; image-to-video needs a caller-supplied public `image_url`, base64 rejected; `docs/APP-MOTION.md`), `hedra_lipsync` `~$0.05-0.15/s of output` (`docs/APP-LIPSYNC.md`); and every owner env name now passes through compose; summary `4 of 14 lanes ready (0 of 10 owner-supplied, 4 of 4 lab-owned)`; advisory exit 0 with only owner lanes missing, `-Require kokoro` → exit 0, `-Require buffer` → exit 1, `-Require kling_kie` → `FAILED (not ready: kling_kie=PROVISIONAL)` exit 1, `-Require hedra_lipsync` → exit 1, unknown lane → exit 2; ends with the exact inject → `docker compose --project-directory C:\lab\compose\apps up -d --build content-factory` → `system-selftest.ps1` command sequence |

## Monitoring and alerts
| Phase | Command | Expected |
|---|---|---|
| Monitors (15 http, script) | `node C:\lab\scripts\kuma-monitors.cjs` (KUMA_URL/USER/PASS + `NODE_EXTRA_CA_CERTS=exports\root.crt`) | idempotent add/remove; 8 old + 7 app monitors (twenty, searxng, open-webui, umami, changedetection, whisper, phoenix); prints `beat <name>: UP` for all 15, `open-webui` included (`msg=200 - OK`). The 2 host-side push monitors (next rows) are created by `kuma-push.cjs`, total live 18 |
| Live monitor list | sqlite snapshot of the Kuma DB: `docker cp uptime-kuma:/app/data/kuma.db` (+ `kuma.db-wal`, `kuma.db-shm` — WAL holds the newest rows) then `select name from monitor` | **18 rows (2026-11-16)**: changedetection, comfyui-health, factory, garage, litellm, n8n, ollama, open-webui, phoenix, postiz, searxng, twenty, umami, vaultwarden, whisper, `tts` (16 before round 10) + the push monitors `factory-worker` (id 22) and `backup-freshness` (id 23), type `push`, linked to the single `telegram` channel. The 16 pre-existing monitors kept their ids/type/link (count before/after measured through the Kuma socket API, no monitor was edited or removed) |
| Not monitored on purpose | — | `browserless` (isolated on `core_render`, no DNS from Kuma) and `temporal` (internal to the Postiz stack): a monitor there would be a permanent false DOWN. Renderer health is covered by `/verify` + the rag-daily workflow. |
| Telegram channel | `node C:\lab\scripts\kuma-alert.cjs` (env in script header) | updates channel in place, never duplicates |
| Self-watchdog | `pwsh -File C:\lab\scripts\kuma-watchdog.ps1 -SimulateFail` then without `-SimulateFail` | one alert per episode, then `recovered` |
| Scheduled | `Get-ScheduledTask lab-kuma-watchdog,lab-dns,lab-worker-watchdog,lab-backup-monitor \| Select TaskName,State` | `Ready`/`Running` |

### Push alerting — worker + backup freshness (round 10, 2026-11-16)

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

## Data and backups
| Phase | Command | Expected |
|---|---|---|
| Postgres image | `docker inspect postgres --format '{{.Config.Image}}'` | pinned `pgvector/pgvector@sha256:b513…` |
| n8n image | `docker inspect n8n --format '{{.Config.Image}}'` | pinned `n8nio/n8n:2.47.7@sha256:b4b90747…` (stable channel; 2.48 is beta, 3.x early-access) |
| pgvector | `docker exec postgres psql -U postgres -d factory -tAc "select extversion from pg_extension where extname='vector'"` | `0.8.7` |
| RAG schema | `docker exec postgres psql -U postgres -d factory -c "\d rag_chunks"` | vector(1024) + HNSW index |
| Nightly dump | newest `D:\lab-data\backups\staging\pg-*.sql.gz` | contains `CREATE EXTENSION IF NOT EXISTS vector` |
| Backup freshness + task | `Get-ChildItem D:\lab-data\backups\staging\pg-*.sql.gz \| Sort LastWriteTime -Desc \| Select -First 1` and `Get-ScheduledTaskInfo lab-backup` | dump `< 26 h` old and `> 1 KB`; task `LastTaskResult = 0x0`, `StartWhenAvailable=True`, `WakeToRun=True`, battery conditions `False` |
| Backup coverage | `Get-ChildItem D:\lab-data\backups\staging -Filter 'dir-*-<stamp>.tar.gz'` | `dir-` tars for `temporal`, `postiz`, `data`, `meta`, `content-factory`, `comfyui`, `changedetection`, `whisper`, `phoenix`, `perplexica`, `open-webui`, `twenty` next to the `vol-` tars (measured on the 2026-11-15 20:45 run, which already has `dir-twenty-*` and `dir-whisper-*`; the model is covered since `dir-whisper-20261116-0012.tar.gz` — 446.8 MB, verified to contain `whisper/ggml-small.bin`; earlier dumps were empty) |
| Tenant DBs (new) | `docker exec postgres psql -U postgres -tAc "select datname from pg_database where datname in ('twenty','umami')"` | `twenty`, `umami` (created by `scripts/new-tenant.ps1`) |
| searxng secret | `Test-Path D:\lab-data\searxng\settings.yml` and `docker inspect searxng --format '{{json .Mounts}}'` | live file exists (generated host-side, `server.secret_key` = `SEARXNG_SECRET`, gitignored, ACL-locked) and is mounted writable over `/etc/searxng/settings.yml`; `config/searxng/settings.yml` is the template with `ultrasecretkey` |
| Secret ACLs | `Get-Acl C:\lab\compose\work\.env`, `Get-Acl D:\lab-data\backups\staging` | only `Administrators`, `SYSTEM`, `<user>`; no `Authenticated Users`/`Users`; `InheritanceFlags` off |
| Restore drill | `pwsh -File C:\lab\scripts\restore-drill.ps1` | `RESTORE DRILL PASSED`, counts equal live |

## RAG pipeline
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

## Post-publish verification
| Phase | Command | Expected |
|---|---|---|
| CLI | `C:\lab\scripts\verify-live.ps1 -Url https://example.com -Expect "Example Domain"` | `PASS`, exit 0 |
| CLI failure | same with `-Expect "nope"` | `FAIL`, exit 1 |
| Webhook | `POST https://n8n.lab.internal/webhook/verify` + `x-verify-key` | `200 ok:true`; no header → `401` |
| Workflow drift | `pwsh -File C:\lab\scripts\n8n-sync.ps1` | `n8n workflows match the repo`; 3 active rows (error-handler, rag-daily, verify-live) and both workers' `settings->>'errorWorkflow'` equal the error-handler row's id |
| Edge watchdog | `pwsh -File C:\lab\scripts\kuma-watchdog.ps1` | `kuma healthy`, no Telegram; probes all 13 live vhosts through Caddy (8 original + twenty, search, stats, watch, chat; state `kuma-watchdog.edge.state`) |

## UI app (`apps/ui`)

Host-side only: Vite dev server, no container, no published port, mock data.

| Phase | Command | Expected |
|---|---|---|
| Install | `cd C:\lab\apps\ui; npm ci` | exit 0 |
| Lint + types | `npm run lint; npm run typecheck` | no output |
| Build | `npm run build` | `✓ built in ...`; only the chunk-size warning |
| Smoke | `npm run test` | `2 passed` (render, theme both ways, validation, added row, system-dark flip) |
| No hardcoded colors | `Select-String -Path apps\ui\src\components\*,apps\ui\src\features\* -Pattern 'oklch\(|#[0-9a-fA-F]{6}'` | no matches (tokens only live in `src/index.css`) |

## Multi-device access
| Phase | Command | Expected |
|---|---|---|
| Split DNS | `tailscale dns status` | `lab.internal -> 100.83.176.115` |
| Name resolves | `Resolve-DnsName anything.lab.internal` | `100.83.176.115` |
| DNS task | `Get-Content C:\lab\scripts\lab-dns.log -Tail 3` | recent queries answered |
| WARP | `warp-cli status` | **Disconnected** (WARP + tailscaled conflict) |
| RDP scope | `Get-NetFirewallRule -Group '@FirewallAPI.dll,-28752' \| Get-NetFirewallAddressFilter` and `(Get-ItemProperty 'HKLM:\System\CurrentControlSet\Control\Terminal Server').fDenyTSConnections` | every rule `100.64.0.0/10` (shows as `100.64.0.0/255.192.0.0`), `fDenyTSConnections=0`; established session remote starts `100.` |

## QA hardening (2026-11-16, round 9) — regression checks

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

## USER — still open (cannot be done from this shell)
- `pwsh -File C:\lab\scripts\windows-rdp-harden.ps1` (admin): NLA/TLS/lockout/BitLocker checks.
- ~~`pwsh -File C:\lab\scripts\rdp-lockdown.ps1` (admin): `-Mode TailnetOnly` (default) or `-Mode Disable`.~~
  DONE 2026-11-15: `-Mode TailnetOnly` applied, RDP scoped to the tailnet (see the RDP scope row).
- Tailscale console: Access controls ACLs (`tcp:3389` only to `tag:win`) + device approval, IdP MFA.
- Offsite backup: rotated USB drives for restic (currently local-only = one disk failure loses everything).
- Postiz channel connect (needs platform developer apps) and DeepSeek/Gemini keys in `compose/work/.env`.
