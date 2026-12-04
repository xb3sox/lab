# AGENTS.md — rules for any agent in C:\lab

Local-first lab on a shared Windows 11 desktop (i7-8700K, 32 GB, GTX 1060 6 GB). Docker Desktop/WSL2
(20 GB / 10 vCPU), Compose only, Tailscale-only ingress. Repo `C:\lab` (branch `main`), data
`D:\lab-data` (never in git). One CLI: `C:\lab\lab.ps1 help`.

Read: this file → `README.md` (state, services, open work) → the `docs/RUNBOOK.md` section you need.
Re-verify, never trust prose.

## Hard rules

- **Minimal lab** (owner, 2026-12-05): 10 containers. `core` caddy, postgres, redis, uptime-kuma,
  vaultwarden · `work` litellm, n8n · `apps` searxng, postiz, postiz-temporal. Removed: content-factory,
  open-webui, tts, whisper, garage, ollama, browserless, Buffer. Their data is in `D:\lab-data\archive`;
  Postgres keeps the `factory` DB. Re-adding any of them is a new-service change, not a restore.
- **Ports.** Only Caddy publishes: `127.0.0.1:80/443`, `100.83.176.115:443`. Everything else `expose:`.
- **Containers.** `<<: *hard` anchor: `cap_drop: [ALL]`, `no-new-privileges`, only proven `cap_add`
  (allowlist in `scripts/lint.ps1`). Never `docker.sock`, never `privileged`.
- **Images.** `tag@sha256` (or `@sha256`), never `:latest`. A local build uses `build:` with a digest-pinned base.
  Never `docker image prune` / `system prune --all`: digest pins look dangling and get deleted.
- **New service.** Copy `compose/apps/_template`, add it to `include:` in `compose/compose.yaml` (never `name:` in an
  included file: it renames volumes), data under `D:\lab-data\<app>` + `scripts/backup.ps1`, Caddy block,
  `scripts/admin/hosts-admin.ps1`, Kuma monitor in `scripts/kuma-monitors.cjs`.
- **Auth.** Apps without their own auth sit behind Caddy `(lab-auth)` (`n8n` except `/webhook/*`, which must
  check its own header key). n8n keeps a claimed owner. Postiz uses its own login.
- **Secrets never in URLs**: Caddy logs full paths. Negative auth tests use a decoy.
- **Workflows are code.** Edit `apps/n8n/workflow-*.json` (keep `id`), commit, `lab.ps1 sync n8n`.
  Every workflow keeps `settings.errorWorkflow` = error-handler. Never edit in the n8n UI.
- **Agent tools**: servers listed in `config/agents/toolchain.json`, installed by `lab.ps1 agents` (official
  `claude`/`codex mcp add`), checked by `lab.ps1 test agents`. Skill packs: `npx skills add`. Lab skills are
  links, never copies. No second driver for a surface; `enabled:false` removes a server. Keys stay `${VAR}`.
- **One tool per job.** No second workflow engine, vector DB, publisher or runner. Do not re-architect.
  Recorded exception (owner, 2026-12-05): `postiz-temporal` is Postiz-internal, never a lab scheduler.
- **Canary** (`canary-push.ps1`) gates on the Docker engine + the five `core` containers, not just host
  reachability: Kuma lives in Docker, so a dead engine must still alert from outside.
- **Before any restart**: `lab.ps1 lint` clean and `docker compose --project-directory C:\lab\compose config --quiet` = 0.
  The stack is live: do not restart containers or tasks unless asked.
- **Host tasks** (`lab-dns`, `lab-tick`, `lab-nightly`) run via `conhost.exe --headless`; never
  `-WindowStyle Hidden`, never S4U. Register with `lab.ps1 tasks`. They run `C:\lab\lab.ps1` from the
  working tree, so the checked-out branch is live.
- **Network.** WARP stays disconnected (kills tailnet ingress). Never install Caddy's root CA on phones
  (no Name Constraints). CLI tools use `NODE_EXTRA_CA_CERTS=D:\lab-data\exports\root.crt`.
  Hosts names only via `scripts/admin/hosts-admin.ps1` (admin).

## Spend and publishing

- Nothing spends or publishes without an explicit human "yes" in the conversation.
- **Publishing:** Postiz is the only publisher (LinkedIn, X, Facebook; Instagram once its Meta app and R2
  storage exist). An automation may create Postiz **drafts** only; the owner schedules them. Metricool = read-only analytics.
- **Stop publishing:** `docker stop postiz`.
- **Emergency stop:** `lab.ps1 stop apps` then `lab.ps1 stop work` (core stays up). `down` is not the stop.
- Paid keys stay out of `.env` (encrypted archive only). Before any paid lane: add a `litellm` DB +
  `DATABASE_URL`, restart litellm, set `max_budget`, then add ONE key.

## Community

- The owner reads comments and handles DMs in each network's native app. Community activity stays outside
  lab storage and automation until the owner approves an engage workflow. Instagram comment/DM automation
  needs the Meta app; LinkedIn and X have no free API for it.

## Secrets — never print, commit or move

- `compose/{core,work}/.env`, `compose/apps/*/.env` (including the retired `compose/apps/content-factory/.env`:
  it holds the Telegram, Postiz and R2 keys future n8n workflows reuse)
- `config/caddy/auth.caddyfile` (bcrypt; regenerate with `docker exec caddy caddy hash-password`, never in `.env`)
- Live `D:\lab-data\searxng\settings.yml` (repo copy is a template); retired `config/garage/garage.toml`
- Agent MCP configs (`~/.claude.json`, `~/.cursor/mcp.json`, `~/.dsh/dsh-mcp.json`, `~/.codex/config.toml`
  + `*.bak-*`); `STITCH_API_KEY` is a User env var. `.vscode/mcp.json` keeps `${env:STITCH_API_KEY}`.
- `D:\lab-data\exports\*` (account creds, Telegram, healthchecks ping URL, Kuma push URLs).
- `D:\lab-data\exports\restic-pass.txt` — restic password; must also exist offline; never inside the archive.
- ACL for any new secret file:
  `icacls <path> /inheritance:r /grant:r "BUILTIN\Administrators:(F)" "NT AUTHORITY\SYSTEM:(F)" "$env:USERNAME:(F)"`

## Verify

```powershell
C:\lab\lab.ps1 lint          # lint: clean
C:\lab\lab.ps1 test          # change gate, every step PASS (-SkipLive = offline half, pre-push hook)
C:\lab\lab.ps1 audit         # no drift, none unhealthy
C:\lab\lab.ps1 drill         # RESTORE DRILL PASSED
C:\lab\lab.ps1 test agents   # toolchain + MCP probes
```

## User-owned — do not attempt

TikTok/YouTube/Pinterest posting (paid plan); DeepSeek/Gemini/cloud-video keys; Meta developer app and R2
keys; hosting, payments, auth provider, mail domain; paid MCP keys (Figma, Sentry, 21st); running admin
scripts in `scripts\admin\`; Tailscale ACLs/MFA; first-run UI setup.
