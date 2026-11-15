# AI Content Factory — self-hosted platform

Host: Windows 11 Pro · i7-8700K · 32 GB · GTX 1060 6 GB · 1 TB SATA SSD
Local-first. Tailscale-only ingress. Docker Compose, no Kubernetes. Shared with daily desktop use.
22 containers today (23 once `open-webui` finishes pulling its image).

## Two roots

| Path | Holds |
|---|---|
| `C:\lab` | repo: compose, config, scripts, docs, app source |
| `D:\lab-data` | `models` `media` `backups` `exports` — never in git, never on C: |

## Layout

| Path | Purpose |
|---|---|
| `compose/core` | Caddy, Postgres, Redis, Uptime Kuma, Vaultwarden, Garage (always on) |
| `compose/work` | n8n, LiteLLM, Ollama, browserless |
| `compose/heavy` | ComfyUI (on demand, GPU serialized) |
| `compose/apps/<name>` | one tenant per app, copy `_template` |
| `config` | Caddyfile, Postgres init SQL, LiteLLM config |
| `apps` | application source |
| `scripts` | stack.ps1, hosts-admin.ps1 (14 hostnames; run it as admin to write the Windows hosts file) |
| `docs` | architecture and runbooks |

## Services (service expansion)

Every URL goes through Caddy (`tls internal`); "internal" means no vhost — reach it by container name.
The 6 new hostnames are in `scripts/hosts-admin.ps1` but **not yet in the Windows hosts file** (needs admin).

| Service | URL | Purpose |
|---|---|---|
| twenty | https://twenty.lab.internal | CRM (twenty + twenty-worker, DB `twenty`) |
| searxng | https://search.lab.internal | private metasearch |
| umami | https://stats.lab.internal | web analytics (DB `umami`) |
| changedetection | https://watch.lab.internal | page-change watcher |
| vane | https://ask.lab.internal | AI answer/search UI over local models |
| open-webui | https://chat.lab.internal (502 until it pulls) | chat UI for LiteLLM/Ollama |
| whisper-asr | internal only (`http://whisper-asr:9000`) | speech-to-text |
| phoenix | internal only (`http://phoenix:6006`) | LLM trace collector (LiteLLM OTel) |

## Docs map

| Doc | Answers |
|---|---|
| `AGENTS.md` | read first: hard rules, verify, backups, blockers |
| `docs/HANDOFF.md` | what exists now, current state, gotchas, next work |
| `docs/VERIFICATION.md` | command-by-command proof that each phase still works |
| `docs/RUNBOOK.md` | rebuild the lab from bare Windows (order, restore, known traps) |
| `docs/ARCHITECTURE.md` | design: layers, modes, tenant model, storage, budget |
| `docs/SECURITY-SCAN.md` | image CVE state and triage, before any image change |

## Core stack

```powershell
C:\lab\scripts\stack.ps1 up core
C:\lab\scripts\stack.ps1 status
```

Then, once, as admin:

```powershell
C:\lab\scripts\hosts-admin.ps1 (5 hostnames) |
```

Install Caddy's local root CA on each client so `*.lab.internal` is trusted:

```powershell
docker cp caddy:/data/caddy/pki/authorities/local/root.crt C:\lab\caddy-root.crt
Import-Certificate -FilePath C:\lab\caddy-root.crt -CertStoreLocation Cert:\CurrentUser\Root
```

Object storage: Garage v2 at `http://garage:3900`, bucket `apps`. MinIO was dropped (stopped publishing images 23 Oct 2025).

## Tenant apps

| App | URL | DB | Notes |
|---|---|---|---|
| content-factory | factory.lab.internal | factory | `API_TOKEN` required on everything except `/health`; send it as `x-api-key` (the `?token=` link was removed) |

Endpoints: `POST /brands` `POST /generate` `POST /generate-image` (`engine`: `sdxl`|`zimage`)
`GET /drafts?status=` `GET /assets?status=` `POST /drafts/{id}/review` `POST /assets/{id}/review` `GET /review` `GET /media/{file}`

Copy `compose/apps/_template` for the next one. See its README.

## Rules

- Only Caddy publishes ports: `127.0.0.1:80`, `127.0.0.1:443`, `100.83.176.115:443`. Everything else: `expose:` only.
- One Postgres container, one database + role per tenant.
- Databases use named volumes. Only models, media and backups live on `D:\lab-data`.
- Pin image tags. Never `:latest` — Pascal kernels break silently on upgrade.
- Core auto-starts. Work and heavy are started on demand.

