# Handoff — self-hosted AI content factory (Windows 11)

## Your job
Continue building the platform. It is running and healthy. Do not rebuild it, do not
re-architect. Add capability, keep it clean, keep one tool per job.

## Host
- Windows 11 Pro, i7-8700K, 32 GB RAM, GTX 1060 6 GB (Pascal, CC 6.1, no fp8/bf16).
- Docker Desktop (WSL2). WSL capped: `~/.wslconfig` -> memory=20GB, processors=10, swap=4GB,
  networkingMode=mirrored, dnsTunneling=true.
- Repo: `C:\lab` (git, branch main). Data: `D:\lab-data`.
- Shell: PowerShell 7 (`pwsh`). No admin rights in the agent shell.

## Routing
- Caddy is the ONLY published port: `127.0.0.1:80`, `127.0.0.1:443`, `100.83.176.115:443` (Tailscale).
- Everything else uses `expose:` and joins `core_edge` / `core_data` networks.
- TLS: Caddy `tls internal`; root CA exported to `D:\lab-data\exports\root.crt`.
- Hostnames live in `C:\Windows\System32\drivers\etc\hosts` (needs admin to edit; script exists:
  `C:\lab\scripts\hosts-admin.ps1`). Current: lab, kuma, vault, llm, n8n, comfy, factory, postiz.

## Running stacks (13 containers, all healthy)
- `compose/core`: caddy, postgres, redis, uptime-kuma, vaultwarden, garage
- `compose/work`: ollama, litellm, n8n
- `compose/heavy`: comfyui
- `compose/apps/content-factory`: FastAPI app
- `compose/apps/postiz`: postiz + temporal (dev server, sqlite)

Endpoints: n8n 200, vault 200, kuma 302, factory 401 (auth), postiz 307, lab 200, llm 401 and comfy 401 (HTTP basic auth, creds in D:\lab-data\exports\app-basic-auth.txt).

## Monitoring and UX
- `lab.internal` = static landing page (`config/caddy/index.html`), lists every service.
- Uptime Kuma admin created; 6 monitors use INTERNAL container names (`http://n8n:5678` etc.)
  because the container cannot resolve `*.lab.internal` from the Windows hosts file.
- Alerts live: Kuma channel `telegram` (bot @besohermesbot), isDefault, linked to all monitors.
  Token file: `D:\lab-data\exports\telegram-bot.txt`. Channel: `scripts/kuma-alert.cjs`
  (node, env KUMA_URL/KUMA_USER/KUMA_PASS/TG_TOKEN, NODE_EXTRA_CA_CERTS=exports\root.crt).
  The script is idempotent: it updates the existing channel by name. Never add a second one —
  Kuma does not enforce unique names and duplicates fire every alert twice.
- Kuma self-watchdog: scheduled task `lab-kuma-watchdog` every 5 min runs
  `scripts/kuma-watchdog.ps1`; one Telegram message per outage episode + one on recovery.
  State in `D:\lab-data\exports\kuma-watchdog.state`, chat id cached in `telegram-chat.txt`.
  Gap that remains: if the Windows host itself dies, nothing alerts (needs offsite, see below).

## Data
- Postgres 17, one container, one DB+role per tenant: `postgres`, `n8n`, `factory`, `postiz`.
- Garage v2.5.0 S3 at `garage:3900`, region `garage`, bucket `apps`, key `app-key`.
- Models on `D:\lab-data\models\comfyui` (SDXL Lightning checkpoint, Z-Image GGUF + encoder + VAE).
- Ollama models on `D:\lab-data\models\ollama` (qwen3.5:4b, qwen3:4b-instruct, qwen2.5:3b/0.5b, qwen3-embedding:0.6b).
- Media: `D:\lab-data\media\content-factory`, `D:\lab-data\media\comfyui`, `D:\lab-data\media\postiz`.
- Backups: `D:\lab-data\backups\staging`, nightly task `lab-backup` (03:00). Restore drill PASSED.

## Secrets (never commit, never print)
- `compose/core/.env`, `compose/work/.env`, `compose/apps/content-factory/.env`, `compose/apps/postiz/.env`
- `config/caddy/auth.caddyfile` (gitignored): bcrypt hashes for the gated `comfy` and `llm` vhosts.
  Command-line creds: `D:\lab-data\exports\app-basic-auth.txt`. Regenerate: `docker exec caddy caddy
  hash-password --plaintext '<pass>'` and paste the hash in literally. Do not move hashes into `.env`:
  compose interpolates `$` there and mangles bcrypt.
- `config/garage/garage.toml` (gitignored)
- Account credentials: `D:\lab-data\exports\postiz-admin.txt`, `D:\lab-data\exports\vault-account.txt`, `D:\lab-data\exports\kuma-admin.txt`
- DeepSeek + Gemini keys: NOT set yet. Add to `compose/work/.env`, then restart `litellm`.

## API surface (content-factory)
`POST /brands` · `POST /generate` · `POST /generate-image` (engine: sdxl|zimage) ·
`GET /drafts?status=` · `GET /assets?status=` · `POST /drafts/{id}/review` ·
`POST /assets/{id}/review` · `GET /review` (HTML approval UI) · `GET /media/{file}` · `GET /health`

All except `/health` require `x-api-key`, `?token=` or the `cf_token` cookie (`API_TOKEN` in .env).
Status values are constrained to pending|approved|rejected by DB CHECK constraints.

## Invariants — do not break
1. Only Caddy publishes ports.
2. No container mounts the Docker socket; `cap_drop: [ALL]` plus only the caps a service proves it needs.
3. Pin every image (tag or digest). Never `:latest`.
4. One tool per job: n8n = glue, Temporal = durable jobs (inside Postiz only), Playwright = web,
   Maestro = mobile (host, not Docker), Garage = object storage, pgvector when RAG starts.
   Do not add a second workflow engine, vector DB, or automation runner.
5. Every new app = copy `compose/apps/_template`, run `scripts/new-tenant.ps1 -Name <app>`,
   add a Caddy block, add the hostname to `hosts-admin.ps1`.
6. Validate before restarting: `docker compose config --quiet` (stack.ps1 `up` enforces this).

## Gotchas learned the hard way
- PowerShell `-replace` with single quotes inserts literal `` `r`n `` -> corrupts YAML/Python.
  Use the editor tool for multi-line edits, or verify with `docker compose config` / `python -c ast.parse`.
- ai-dock ComfyUI runs from `/opt/ComfyUI`, not `/workspace/ComfyUI`. Port is 18188, not 8188.
- ai-dock ships 4 Cloudflare quick tunnels that expose the UI publicly. They are disabled by
  `chmod -x /usr/bin/cloudflared` in the entrypoint. Never remove that.
- ComfyUI is upgraded to v0.3.77 + ComfyUI-GGUF at container start (entrypoint). First boot takes ~1 min.
- `core_data` is `internal: true`; containers on it alone have NO internet. Ollama/litellm are on `edge`.
- Pascal has no fp8/bf16/INT4: Z-Image runs via GGUF with a 7.5 GB encoder CPU-offloaded (~3 min/image).
  SDXL Lightning is ~38 s. Use sdxl to iterate, zimage for finals.
- agent-browser (Windows) cannot read the Windows CA store and `--ca-cert` is Linux-only:
  always pass `--ignore-https-errors`. It also hangs without that flag.
- Vaultwarden ADMIN_TOKEN is plaintext (acceptable: tailnet only). Signups are disabled.
- Postiz needs Temporal; it is a `temporal server start-dev` single container pinned by digest.
- Docker builds are sandbox-blocked for contexts outside the compose dir; run ComfyUI upgrades
  through the entrypoint instead of a Dockerfile.

## Useful commands
```
C:\lab\scripts\stack.ps1 status            # health + RAM per container
C:\lab\scripts\stack.ps1 up core|work|heavy
C:\lab\scripts\new-tenant.ps1 -Name x      # creates DB + role
C:\lab\scripts\backup.ps1                  # manual backup
docker compose --project-directory C:\lab\compose\apps\<app> up -d --build
```

## Done
Host hardening, core stack, AI stack, local models, ComfyUI (2 engines), n8n, Garage,
backups + verified restore, content factory API + approval workflow + review UI,
Postiz + Temporal, admin accounts created, registrations locked, 6 uptime monitors, landing page.

## Next, in order
1. ~~**Alerts**~~ DONE: Kuma telegram channel, default + all monitors, test send verified.
2. **Multi-device access**: DNS half is BUILT, two admin actions remain.
   - `*.lab.internal` authoritative DNS runs on the host: `scripts/lab-dns.js` (no deps, UDP 53 on
     100.83.176.115, A records for the zone, REFUSED for everything else), under scheduled task
     `lab-dns` (1-min repetition, IgnoreNew, log `scripts/lab-dns.log`).
     Verified: `Resolve-DnsName kuma.lab.internal -Server 100.83.176.115` -> 100.83.176.115.
     Why not in Docker: Docker Desktop on this host cannot publish UDP on the Tailscale IP
     (verified: mapped port never answers, even on 5353), and Docker's ICS DNS holds 0.0.0.0:53.
   - USER (elevated): run `scripts/tailnet-firewall.ps1`. It allows exactly UDP/53 and TCP/443 from
     `100.64.0.0/10` on the Tailscale interface. Never use -Protocol Any: that also opens SMB 445/139
     and they are currently blocked.
   - USER (Tailscale admin console): DNS -> Split DNS -> add `lab.internal` -> nameserver
     `100.83.176.115`. MagicDNS suffix `tail3858aa.ts.net`.
   - Devices: do NOT install `D:\lab-data\exports\root.crt` on phones. The internal CA has no Name
     Constraints, so enrolling it grants machine-wide HTTPS interception power, and the CA private
     key sits in the `core_caddy_data` volume. Accept the browser warning, or use `tailscale cert`
     for a real cert on `beso-cloud.tail3858aa.ts.net` if warnings must go away.
   - USER (elevated, security): `scripts/rdp-lockdown.ps1` (default disables RDP). RDP is already
     enabled for the Private profile, and the Tailscale interface is Private, so it is tailnet-reachable.
   - Tailnet health still reports "Unable to connect to the coordination server", but MagicDNS
     resolves, `tailscale debug netmap` fetches, and TCP to `beso-cloud.tail3858aa.ts.net:443`
     works — treat the warning as daemon-level, revisit if a peer stops connecting.
3. **Playwright container** on `core_edge`, driven from n8n, for post-publish verification
   (screenshot + DOM assert that a post is live). Needs no platform keys.
4. **approved -> Postiz draft bridge** (Postiz API), once the user adds platform developer apps.
5. **Research pipeline**: Crawlee scrape -> text -> `embed` (LiteLLM) -> pgvector -> n8n summarise.
6. **Offsite backup**: restic to a rotated USB drive (currently local-only, one disk = total loss).
7. **Mobile (only if an API-less flow appears)**: Maestro on Windows + AVD, never in Docker.

## User-owned blockers (do not attempt)
- Platform developer apps (Meta, X, LinkedIn, TikTok, YouTube) -> Postiz channel connect.
- DeepSeek + Gemini API keys.
- Offsite USB drives.
