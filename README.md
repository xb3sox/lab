# AI Content Factory — self-hosted lab

Host: Windows 11 Pro · i7-8700K · 32 GB · GTX 1060 6 GB · 1 TB SATA SSD
Local-first. Tailscale-only ingress. Docker Compose, no Kubernetes. Shared with daily desktop use.

**21 containers in 12 stacks · 13 Caddy sites, 12 live vhosts · 15 Uptime Kuma monitors.**
`open-webui` compose + `.env` exist but its image has not pulled: `chat` is 502 until it does
(22nd container). Vane was removed 2026-11-15 (137 CRITICAL, unmaintained).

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
| `apps` | application source (+ `apps/verify/workflow-*.json` = the n8n workflows, as code) |
| `scripts` | stack.ps1, backup.ps1, lint.ps1, selftest.ps1, hosts-admin.ps1, ... |
| `docs` | architecture, verification, CVE ledger, rebuild runbook |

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
| open-webui | https://chat.lab.internal | **502** until its image pulls |
| whisper-asr | internal `http://whisper-asr:9000` | no vhost; local `whisper-cpp:local` build |
| phoenix | internal `http://phoenix:6006` | no vhost; LiteLLM OTel trace collector |

Stacks: `core` (caddy, postgres, redis, uptime-kuma, vaultwarden, garage) · `work` (n8n, litellm,
ollama, browserless) · `heavy` (comfyui) · `apps/content-factory` · `apps/postiz` (postiz + temporal) ·
`apps/twenty` (twenty + twenty-worker) · `apps/searxng` · `apps/umami` · `apps/changedetection` ·
`apps/whisper` · `apps/phoenix` · `apps/open-webui` (no container yet).

Object storage: Garage v2 at `http://garage:3900`, region `garage`, bucket `apps`. MinIO was dropped
(stopped publishing images 23 Oct 2025).

## Docs map

| Doc | Answers |
|---|---|
| `AGENTS.md` | read first: hard rules, verify commands, secrets, blockers |
| `README.md` (this file) | what exists, services + URLs, how to use it, open work |
| `docs/ARCHITECTURE.md` | how it is wired: networks, routing, data layout, monitoring, backups, gotchas |
| `docs/VERIFICATION.md` | command-by-command proof that each phase still works |
| `docs/SECURITY-SCAN.md` | image CVE ledger + decisions, read before any image change |
| `docs/RUNBOOK.md` | rebuild the lab from bare Windows (order, restore, known traps) |

## Use it

```powershell
C:\lab\scripts\stack.ps1 status              # health + RAM per container
C:\lab\scripts\stack.ps1 up core             # core auto-starts at login; work/heavy are on demand
C:\lab\scripts\stack.ps1 up work|heavy
docker compose --project-directory C:\lab\compose\apps\<app> up -d   # tenant stacks (stack.ps1 covers 3)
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
matches names exactly, adds the bare `lab.internal` and removes stale entries (the live file still has
the pre-fix state — 12 names plus a stale `ask.lab.internal` — until it is re-run elevated).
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

Ordered, nothing here is started (see `AGENTS.md` "Blockers" for what needs the user):

1. `open-webui` pull: retry when ghcr.io behaves (blobs are throttled to ~7 MB/min here; a local build
   like whisper's is the alternative). Then `chat` leaves 502, the 22nd container starts and its Kuma
   monitor goes green. The edge watchdog only needs `chat` added to `scripts/kuma-watchdog.ps1`.
2. First-run UI setup (containers up, unconfigured): Twenty first workspace + admin;
   Umami default admin password change; changedetection first watch; open-webui admin + signups off.
3. approved -> Postiz draft bridge (needs platform developer apps, user-owned).
4. Research pipeline: Crawlee scrape -> `embed` (LiteLLM) -> pgvector -> n8n summarise.
5. Offsite backup: restic to a rotated USB drive (user-owned; local-only today = one disk = total loss).
6. Mobile (only if an API-less flow appears): Maestro on Windows + AVD, never in Docker.
7. Hosts file: `pwsh -File C:\lab\scripts\hosts-admin.ps1` as admin (adds bare `lab.internal`, drops stale names).

## Rules

Summarised; `AGENTS.md` is authoritative.

- Only Caddy publishes ports: `127.0.0.1:80`, `127.0.0.1:443`, `100.83.176.115:443`. Everything else: `expose:` only.
- One Postgres container, one database + role per tenant.
- Databases use named volumes. Only models, media, objects, backups, exports, reports and per-app host dirs live on `D:\lab-data`.
- Pin image tags (`tag@sha256`). Never `:latest` — Pascal kernels break silently on upgrade.
- Core auto-starts. Work and heavy are started on demand.
