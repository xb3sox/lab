# AI Content Factory — self-hosted lab

Host: Windows 11 Pro · i7-8700K · 32 GB · GTX 1060 6 GB · 1 TB SATA SSD
Local-first. Tailscale-only ingress. Docker Compose, no Kubernetes. Shared with daily desktop use.

**23 containers in 4 compose projects (core, work, heavy, apps) · 13 Caddy sites, 13 live vhosts · 18 Uptime Kuma monitors, all UP.**
Vane was removed 2026-11-15 (137 CRITICAL, unmaintained). `open-webui` is a local build
(`open-webui:local`, v0.13.3) because its ghcr layers do not fetch from this host.

## Two roots

| Path | Holds |
|---|---|
| `C:\lab` | repo: compose, config, scripts, docs, app source |
| `D:\lab-data` | `models` `media` `objects` `backups` `exports` `reports` — never in git, never on C: |

## Layout

| Path | Purpose |
|---|---|
| `compose/core` | Caddy, Postgres+pgvector, Redis, Uptime Kuma, Vaultwarden, Garage (always on) |
| `compose/work` | n8n, LiteLLM, Ollama, browserless |
| `compose/heavy` | ComfyUI (on demand, GPU serialized) |
| `compose/apps/<name>` | one tenant per app, copy `_template` |
| `config` | Caddyfile, Postgres init SQL, LiteLLM config |
| `apps` | application source (+ `apps/verify/workflow-*.json` = the n8n workflows, as code; `apps/ui` = host-side Vite dashboard, see its README) |
| `scripts` | stack.ps1, backup.ps1, lint.ps1, selftest.ps1, hosts-admin.ps1, compact-docker-disk.ps1, ... |
| `docs` | architecture, verification, CVE ledger, rebuild runbook |

`docker ps` also lists project `turbostarter` (2 containers) from `C:\Users\basem\Desktop\Dev\sway`:
a dev project outside this repo, not managed by `stack.ps1`. The lab owns the other 23.
Stack map and the rules each stack follows: [`compose/README.md`](compose/README.md).

## Services and URLs

Every URL goes through Caddy (`tls internal`, `*.lab.internal`). "internal" means no vhost — reach it
by container name. Expected codes are the live baseline (see `docs/VERIFICATION.md`).

| Service | URL | Note |
|---|---|---|
| landing page | https://lab.internal | static page listing every service |
| Uptime Kuma | https://kuma.lab.internal | 302 (login) |
| Vaultwarden | https://vault.lab.internal | 200; `/admin` is Caddy basic-auth gated |
| LiteLLM | https://llm.lab.internal | 401 (HTTP basic auth) |
| ComfyUI | https://comfy.lab.internal | 401 (HTTP basic auth) |
| n8n | https://n8n.lab.internal | 200 |
| content-factory | https://factory.lab.internal | 401 (API token; see endpoints) |
| Postiz | https://postiz.lab.internal | 307 |
| Twenty (CRM) | https://twenty.lab.internal | 200 (`twenty` + `twenty-worker`, DB `twenty`) |
| SearXNG | https://search.lab.internal | 200 (private metasearch) |
| Umami | https://stats.lab.internal | 307 (DB `umami`) |
| changedetection | https://watch.lab.internal | 200 (page-change watcher) |
| open-webui | https://chat.lab.internal | 200 (local `open-webui:local` build, v0.13.3) |
| whisper-asr | internal `http://whisper-asr:9000` | no vhost; local `whisper-cpp:local` build |
| phoenix | internal `http://phoenix:6006` | no vhost; LiteLLM OTel trace collector |
| tts | internal `http://tts:8880` | no vhost; Kokoro TTS (CPU), OpenAI-compatible `/v1/audio/speech`, `/health` |

Stacks: `core` (caddy, postgres, redis, uptime-kuma, vaultwarden, garage) · `work` (n8n, litellm,
ollama, browserless) · `heavy` (comfyui) · `apps/content-factory` · `apps/postiz` (postiz + temporal) ·
`apps/twenty` (twenty + twenty-worker) · `apps/searxng` · `apps/umami` · `apps/changedetection` ·
`apps/whisper` · `apps/phoenix` · `apps/open-webui` (local build, `open-webui:local`) · `apps/tts`
(Kokoro TTS, CPU).

Object storage: Garage v2 at `http://garage:3900`, region `garage`, bucket `apps`. MinIO was dropped
(stopped publishing images 23 Oct 2025).

## Docs map

| Doc | Answers |
|---|---|
| `AGENTS.md` | read first: hard rules, verify commands, secrets, blockers |
| `PLAN.md` | open work in priority order — the only next-steps list in the repo |
| `README.md` (this file) | what exists, services + URLs, how to use it |
| [docs/AGENT-TOOLING.md](docs/AGENT-TOOLING.md) | the one agent-tool manifest: MCP servers, shared skills, CLI probes, one tool per phase |
| [docs/AGENTS-AUTOMATION.md](docs/AGENTS-AUTOMATION.md) | agent automation: web/desktop/Android suites, MCP sync, `scripts/e2e.ps1` |
| `docs/ARCHITECTURE.md` | how it is wired: networks, routing, data layout, monitoring, backups, gotchas |
| `docs/VERIFICATION.md` | command-by-command proof that each phase still works |
| `docs/SECURITY-SCAN.md` | image CVE ledger + decisions, read before any image change |
| `docs/RUNBOOK.md` | rebuild the lab from bare Windows (order, restore, known traps) |
| [`docs/SETUP-MATRIX.md`](docs/SETUP-MATRIX.md) | every recommended service (local, free-GPU, paid, stock, publish) and the exact env var that turns it on |
| [`docs/QUICKSTART.md`](docs/QUICKSTART.md) | operator walkthrough: create → approve → render → publish, API cookbook, troubleshooting, go-live |
| [`docs/CREATOROS-LITE.md`](docs/CREATOROS-LITE.md) | the content/product system built on top: pipeline, approval, publish, render, music, report |
| [`docs/APP-TTS.md`](docs/APP-TTS.md) · [`docs/APP-MUSIC.md`](docs/APP-MUSIC.md) | the two media lanes: Kokoro TTS container, ACE-Step music through ComfyUI |
| [`docs/MOTION-LANE.md`](docs/MOTION-LANE.md) | motion/sound shortlist decisions: Openverse SFX + beat grid adapters, what was rejected and why |

## Use it

```powershell
C:\lab\scripts\stack.ps1 status              # every stack, grouped by project + RAM per container
C:\lab\scripts\stack.ps1 list                # declared inventory (4 projects), no Docker needed
C:\lab\scripts\stack.ps1 audit               # drift: missing services, orphans, unhealthy, foreign projects
C:\lab\scripts\stack.ps1 up all              # lint, then every stack (core auto-starts at login; work/heavy are on demand)
C:\lab\scripts\stack.ps1 up core             # one group: core | work | heavy
C:\lab\scripts\stack.ps1 up twenty           # one tenant inside the apps project (scoped services)
```

`*.lab.internal` needs either the Caddy root CA trusted on this host (per-user) or `curl --resolve`:

```powershell
docker cp caddy:/data/caddy/pki/authorities/local/root.crt D:\lab-data\exports\root.crt
Import-Certificate -FilePath D:\lab-data\exports\root.crt -CertStoreLocation Cert:\CurrentUser\Root
```

Do **not** install that CA on phones (the CA has no Name Constraints; see `AGENTS.md`) — on phones
accept the browser warning or use `tailscale cert`. On this host, import it into
`Cert:\CurrentUser\Root` (per-user, as above), not as a machine-wide anchor.

Hostname resolution: `scripts/hosts-admin.ps1` (admin) carries 13 names for this host. The script
matches names exactly, adds the bare `lab.internal` and removes stale entries; the live file now holds
all 13 exact entries, including `127.0.0.1 lab.internal` and no `ask.lab.internal`.
`curl --resolve` and the tailnet DNS server work regardless.

## Tenant apps

| App | URL | DB | Notes |
|---|---|---|---|
| content-factory | factory.lab.internal | factory | `API_TOKEN` required on everything except `/health` and `/health/comfy`; send it as `x-api-key` (or the `cf_token` cookie set out of band; `?token=` was removed) |

Content-factory endpoints — `POST /brands` `GET /brands` `POST /generate` `POST /generate-image`
(`engine`: `sdxl`|`zimage`) `GET /drafts?status=` `GET /assets?status=` `POST /drafts/{id}/review`
`POST /assets/{id}/review` `GET /review` (HTML approval UI) `GET /media/{file}` `GET /health`
`GET /health/comfy`, RAG: `POST /ingest {url,limit?}` `POST /rag/ingest-due {limit?}`
`GET /rag/sources` `POST /rag/sources {url}` `GET /rag/stats` `POST /search {query,k?}`
`POST /rag/ask {question,k?,model?}`, and browser checks: `POST /verify {url,expect}` `POST /screenshot {url}`.
Guards and limits are in `docs/ARCHITECTURE.md` ("content-factory API") — read them before
touching `/ingest` or the review UI.

## Open work

The single next-steps list is `PLAN.md` → **"Open work, in priority order"** (8 items, priority order).
Read it there, not here: this file only says what exists and how to use it.
`AGENTS.md` → "Blockers" lists the items that need the human first.

## Rules

Summarised; `AGENTS.md` is authoritative.

- Only Caddy publishes ports: `127.0.0.1:80`, `127.0.0.1:443`, `100.83.176.115:443`. Everything else: `expose:` only.
- One Postgres container, one database + role per tenant.
- Databases use named volumes. Only models, media, objects, backups, exports, reports and per-app host dirs live on `D:\lab-data`.
- Pin image tags (`tag@sha256`). Never `:latest` — Pascal kernels break silently on upgrade.
  Locally built images have no registry digest to pin; `build:` makes them exempt in `lint.ps1`
  (`content-factory:0.1.0`, `whisper-cpp:local`, `open-webui:local`).
- Core auto-starts. Work and heavy are started on demand.
