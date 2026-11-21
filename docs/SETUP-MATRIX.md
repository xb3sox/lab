# SETUP MATRIX — every recommended service, and exactly what is missing

Audit artifact for the CreatorOS Lite build. "Deployed" means a container or module exists and was
verified in this lab; "Keyed" means the code path exists and fails closed until an env var exists;
"Blocked" means it needs a person (account, approval or purchase).

## Local lane (free, on the box)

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
| **Worker + backup push alerting** | **Deployed (round 10)** | Kuma push monitors `factory-worker` (id 22) + `backup-freshness` (id 23), both linked to the existing `telegram` channel; fed by scheduled tasks `lab-worker-watchdog` (every 5 min) + `lab-backup-monitor` (every 15 min); `scripts/alerting-setup.ps1` rebuilds/enables the whole path in one command; beats + task runs proven in `docs/VERIFICATION.md` ("Push alerting") |
| RIFE / SeedVR2 upscale | Not deployed | optional; needs more VRAM than 6 GB (rent or skip) |

## Free-GPU lane (needs an account, no money)

| Service | State | Flip it with |
|---|---|---|
| Modal (Wan 2.2 + Fun-Camera, $30/mo credits) | Keyed (`providers.wan_modal`) | `MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET` |
| Kaggle (T4×2, 30 GPU-h/week) | Keyed (`providers.kaggle`) | `KAGGLE_USERNAME`, `KAGGLE_KEY` |

## Paid API lane (pennies per clip)

| Service | State | Flip it with |
|---|---|---|
| kie — Kling 3.0 std | **Wired, PROVISIONAL** — `motion.py`, `POST /creator/motion`; text-to-video from prompt, image-to-video needs a public `image_url` (no base64 input) | `KIE_API_KEY` | 
| WaveSpeed — Seedance 2.5 | **Wired, PROVISIONAL** — same adapter, hero finals | `WAVESPEED_API_KEY` |
| fal — any queue model | **Wired, PROVISIONAL** — `motion.py` lane `fal_video`, text-to-video only; model from `FAL_MODEL` | `FAL_KEY` |
| Replicate — official model | **Wired, PROVISIONAL** — lane `replicate_video`, text-to-video only, `/models/<owner>/<name>/predictions`; model from `REPLICATE_MODEL` | `REPLICATE_API_TOKEN` |
| Fish S2 Pro TTS (~1.5¢/min) | Keyed (`providers.fish_tts`) | `FISH_API_KEY` |
| Hedra Omnia lipsync | **Wired, PROVISIONAL** (round 7) — `lipsync.py`, `POST /creator/lipsync/{asset_id}`, provider `hedra_lipsync`; never exercised against a live key | `HEDRA_API_KEY` (`HEDRA_API_URL` optional) |
| Vercel AI Gateway ($5/30d free credits) | Not wired | add as a LiteLLM provider |

## Stock lane (free APIs)

| Service | State | Flip it with |
|---|---|---|
| Pexels (200 req/h, 20k/mo) | Adapter deployed, fail-closed (round 3) | `PEXELS_API_KEY` |
| Pixabay | Adapter deployed, fail-closed (round 3) | `PIXABAY_API_KEY` |

## Audio lane (free APIs + local analysis)

| Service | State | Flip it with |
|---|---|---|
| Openverse audio (Freesound/Jamendo/Wikimedia, CC0 + PDM + BY only) | Adapter deployed 2026-11-21, **works anonymously** (`auth=anonymous`); BY-SA/NC/ND results are dropped because the licence ledger cannot record them | nothing — optionally `OPENVERSE_CLIENT_ID` + `OPENVERSE_CLIENT_SECRET` for a higher rate limit (a half-set pair fails loudly) |
| Beat grid (`apps/content-factory/beat.py`) | Deployed 2026-11-21: `grid()` needs nothing, `analyze()` runs on the `librosa` that ships in the image; no key, no GPU, CPU decode serialised one file at a time | nothing |

## Publishing lane

| Service | State | Flip it with |
|---|---|---|
| Buffer GraphQL + MCP | **VERIFIED LIVE** (2026-11-16) — real schema, real publish: `confirmed` with `provider_id` + LinkedIn `external_url`; channel resolved by service or `BUFFER_CHANNEL_ID` / `BUFFER_CHANNEL_<PLATFORM>` | `BUFFER_TOKEN` + `PUBLISH_DRY_RUN=0` |
| Postiz (unlimited when platform apps exist) | Deployed; channels blocked | Meta/TikTok/LinkedIn/YouTube developer apps |
| Echoia (free inbox/MCP trial) | Not wired | account, then MCP config |

## CreatorOS modules (built here)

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

## What one person must do (nothing else blocks the system)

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
