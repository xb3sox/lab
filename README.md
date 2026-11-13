# AI Content Factory — self-hosted platform

Host: Windows 11 Pro · i7-8700K · 32 GB · GTX 1060 6 GB · 1 TB SATA SSD
Local-first. Tailscale-only ingress. Docker Compose, no Kubernetes.

## Layout

| Path | Purpose |
|---|---|
| `compose/platform` | Caddy, Postgres, Redis, MinIO, Uptime Kuma |
| `compose/ai` | Ollama, LiteLLM, ComfyUI (on demand) |
| `compose/automation` | n8n |
| `compose/apps` | per-product FastAPI / Next.js stacks |
| `config` | Caddyfile, Postgres init SQL, LiteLLM config |
| `apps` | application source |
| `scripts` | backup, restore, hardening |
| `docs` | architecture and runbooks |
| `data` | model weights + generated media (bind-mounted, git-ignored) |

## Stack up

```powershell
cd C:\AI-Content-Factory\compose\platform
Copy-Item ../../.env.example .env   # fill secrets
docker compose up -d
```

## Rules

- Only Caddy publishes a port (`127.0.0.1:443`). Everything else: `expose:` only.
- One Postgres container, one database + role per app.
- Database and MinIO use named volumes. Only model weights are bind-mounted.
- Pin image tags. Never `:latest` — Pascal kernels break silently on upgrade.
- Deferred: Langfuse, Metabase (RAM budget). See `docs/ARCHITECTURE.md`.
