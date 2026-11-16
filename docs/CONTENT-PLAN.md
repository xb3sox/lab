# CONTENT FACTORY — final plan

Status: plan of record, 2026-11-16. Supersedes the chat threads on tools, free tiers and relay.
Runs inside the existing self-hosted lab (`C:\lab`); no new platform, no SaaS dashboard.

## Principle

Free compute you own > free UIs you scrape. Local for anything recurring; free GPU credit for
video; paid API only for hero shots. Every asset carries provenance and licence. Nothing publishes
without human approval.

## Stack of record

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
| Publish | **Buffer free + official MCP** (3 channels, 10 queued each) now; Postiz MCP at scale | $0 |
| Engagement | Echoia free trial → build inbox routes into content-factory | $0 |
| Analytics | Umami + Postiz → weekly n8n report to Telegram | $0 |

Deliberately absent: second workflow engine (Activepieces), second vector DB, extra chat UI,
Higgsfield subscription (buy one month to extract Marketing Studio templates, then cancel),
self-hosted Fish S2 Pro weights (research licence), Flux Kontext (non-commercial), any browser
relay except the optional Kling adapter in `docs/RELAY.md`.

## Pipeline

1. Brief — SearXNG + content-factory `/rag/ask` + Twenty CRM.
2. Script — Ollama; Groq/OpenRouter fallback. Prompt compiler translates one brief into
   model-specific prompts (camera codes for Wan, presets for Kling) to cut retries.
3. Stills — SDXL locally, free raster lanes, hero stills via WaveSpeed ($0.01).
4. Motion — Wan 2.2 Fun-Camera on Modal (drafts, Apache 2.0) → Kling 3.0 via kie for finals.
5. Voice — Kokoro; Fish for hero lines.
6. Music — ACE-Step; SFX from Freesound.
7. Assembly — ffmpeg/Remotion, RIFE + SeedVR2 upscale, Whisper captions.
8. Approval — content-factory `/review`; human approves every post.
9. Publish — Buffer MCP (now) / Postiz MCP (at scale). Never watermarked or non-commercial output.
10. Report — weekly Telegram; monthly licence/provenance audit.

## Build order

| Phase | Work | Done when |
|---|---|---|
| **0 (week 1)** | Accounts (Modal, Kaggle, kie, Pexels, Buffer, Fish). Postgres `assets` + `relay_sessions` tables: model, prompt, licence, source URL, hash | One stock image and one Fish VO recorded with full provenance; keys in env, ACL-locked |
| **1 (week 2)** | Local media lane: Kokoro + ACE-Step as `compose/apps`, heavy stack, GPU-serialised | One 30 s VO + one 60 s track through the API; `lint.ps1` clean |
| **2 (week 3)** | Free render farm: Modal Wan 2.2 Fun-Camera workflow + Kaggle T4 job template; n8n triggers both | One camera-move clip (≤ 5 s) rendered on Modal, one on Kaggle, both logged |
| **3 (week 4)** | Pipeline v1: brief → still → motion → assembly → approval → Buffer MCP publish | One post published end-to-end, approved before send |
| **4 (month 2)** | Brand LoRA trained on Kaggle; Remotion template library; Echoia inbox; SeedVR2 | LoRA reproduces house style; 10 templates; one DM answered with approval |

Every add: digest-pinned image · `expose:` only · data under `D:\lab-data` · backup entry ·
Kuma monitor · `lint.ps1` + `selftest.ps1` + compose `config --quiet` green before any restart.

## Cost

| Item | Monthly |
|---|---|
| Local + Modal credits + Kaggle + free raster lanes | **$0** |
| kie finals (≈20 clips × $0.35) | $7 |
| Heroes (≈5 × $0.90) + stills + hero VO | $6 |
| **Total** | **≈$13 (cap $25)** |

## Rules

- Human approves every publish; autonomy is production, not release.
- Provenance row for every asset; licence snapshot required; no watermarked or non-commercial output.
- Free tiers are auditions; finals come from Apache/MIT local models or paid APIs.
- One tool per job; no second workflow engine, vector DB or chat UI.
- No scraping to farm quotas, no account rotation, no automating client accounts.
- Only the Kling adapter is ever allowed in the relay (see `docs/RELAY.md`); AI Studio, Suno and
  Ideogram stay manual or paid.

## Blocked on the owner

1. Platform developer apps (Meta, TikTok, LinkedIn, YouTube) → required for Postiz scale-out.
2. Buffer account + API key/MCP connection → unblocks publishing today.
3. Modal, Kaggle, kie, Pexels, Fish accounts; $25/mo cap approval.
4. Approval policy: every post human-approved, or auto-publish low-risk formats only.
5. Existing lab blockers: first-run UI setups, offsite backup drive, Tailscale ACLs/MFA.

## Definition of done (30 days)

10 approved posts published via Buffer, 100% with provenance rows, ≤$25 spent, zero take-downs,
one weekly report delivered, and the render farm rerunning unattended from n8n.
