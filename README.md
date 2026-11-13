# AI Content Factory — self-hosted platform

Host: Windows 11 Pro · i7-8700K · 32 GB · GTX 1060 6 GB · 1 TB SATA SSD
Local-first. Tailscale-only ingress. Docker Compose, no Kubernetes. Shared with daily desktop use.

## Two roots

| Path | Holds |
|---|---|
| `C:\lab` | repo: compose, config, scripts, docs, app source |
| `D:\lab-data` | `models` `media` `backups` `exports` — never in git, never on C: |

## Layout

| Path | Purpose |
|---|---|
| `compose/core` | Caddy, Postgres, Redis, MinIO, Uptime Kuma, Vaultwarden, Syncthing |
| `compose/work` | n8n, LiteLLM, Ollama |
| `compose/heavy` | ComfyUI, Paperless-ngx, Forgejo, Actual (on demand, GPU serialized) |
| `compose/apps/<name>` | one tenant per app, copy `_template` |
| `config` | Caddyfile, Postgres init SQL, LiteLLM config |
| `apps` | application source |
| `scripts` | stack.ps1, backup, restore, hardening |
| `docs` | architecture and runbooks |

## Stack up

```powershell
cd C:\lab\compose\core
Copy-Item ..\..\.env.example .env    # fill secrets
docker compose --profile core up -d
```

## Rules

- Only Caddy publishes a port (`127.0.0.1:443`). Everything else: `expose:` only.
- One Postgres container, one database + role per tenant.
- Database and MinIO use named volumes. Only model weights and media are bind-mounted from `D:\lab-data`.
- Pin image tags. Never `:latest` — Pascal kernels break silently on upgrade.
- Core auto-starts. Work and heavy are started on demand.
