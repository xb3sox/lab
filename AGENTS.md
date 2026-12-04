# AGENTS.md — rules for any agent in C:\lab

Local-first lab on a shared Windows 11 desktop (i7-8700K, 32 GB, GTX 1060 6 GB). Docker Desktop/WSL2
(20 GB / 10 vCPU), Compose only, Tailscale-only ingress. Repo `C:\lab` (branch `main`), data
`D:\lab-data` (never in git). One CLI: `C:\lab\lab.ps1 help`.

Read: this file → `README.md` (state, services, open work) → the `docs/RUNBOOK.md` section you need.
Re-verify, never trust prose.

## Hard rules

- **Ports.** Only Caddy publishes: `127.0.0.1:80/443`, `100.83.176.115:443`. Everything else `expose:`.
  One exception: `ollama` on `127.0.0.1:11434` for the SWAY extension (`OLLAMA_ORIGINS`); lint allows only that.
- **Containers.** `<<: *hard` anchor: `cap_drop: [ALL]`, `no-new-privileges`, only proven `cap_add`
  (allowlist in `scripts/lint.ps1`). Never `docker.sock`, never `privileged`.
- **Images.** `tag@sha256` (or `@sha256`), never `:latest`. Local builds (`content-factory:0.1.0`,
  `whisper-cpp:local`, `open-webui:local`) use `build:` with digest-pinned bases. Rebuild those, never pull.
  Never `docker image prune` / `system prune --all`: digest pins look dangling and get deleted.
- **New service.** Copy `compose/apps/_template`, add it to `include:` in `compose/compose.yaml` (never `name:` in an
  included file: it renames volumes), data under `D:\lab-data\<app>` + `scripts/backup.ps1`, Caddy block,
  `scripts/admin/hosts-admin.ps1`, Kuma monitor in `scripts/kuma-monitors.cjs`.
- **Auth.** Apps without their own auth sit behind Caddy `(lab-auth)` (`n8n` except `/webhook/*`, which
  carries `x-verify-key`). Never gate `factory` (breaks n8n → factory). n8n keeps a claimed owner.
- **content-factory.** Auth is `x-api-key` or the `cf_token` cookie, never `?token=`. Only `/health` and
  `/health/comfy` are open. Cookie writes must be same-origin (`_same_origin` in `main.py`).
- **Secrets never in URLs**: Caddy and uvicorn log full paths. Negative auth tests use a decoy.
- **Workflows are code.** Edit `apps/verify/workflow-*.json` (keep `id`), commit, `lab.ps1 sync n8n`.
  Every workflow keeps `settings.errorWorkflow` = error-handler. Never edit in the n8n UI.
- **Agent tools**: servers listed in `config/agents/toolchain.json`, installed by `lab.ps1 agents` (official
  `claude`/`codex mcp add`), checked by `lab.ps1 test agents`. Skill packs: `npx skills add`. Lab skills are
  links, never copies. No second driver for a surface; `enabled:false` removes a server. Keys stay `${VAR}`.
- **One tool per job.** No second workflow engine, vector DB, publisher or runner. Do not re-architect.
  Recorded exceptions (owner, 2026-12-05): Postiz + Buffer split publishing by network (table below);
  `postiz-temporal` is Postiz-internal, never a lab scheduler.
- **`browserless` must run**: RAG ingestion renders through it.
- **Canary** (`canary-push.ps1`) gates on the Docker engine + the six `core` containers, not just host
  reachability: Kuma lives in Docker, so a dead engine must still alert from outside.
- **Before any restart**: `lab.ps1 lint` clean and `docker compose --project-directory C:\lab\compose config --quiet` = 0.
  The stack is live: do not restart containers or tasks unless asked.
- **Host tasks** (`lab-dns`, `lab-tick`, `lab-nightly`) run via `conhost.exe --headless`; never
  `-WindowStyle Hidden`, never S4U. Register with `lab.ps1 tasks`.
- **Network.** WARP stays disconnected (kills tailnet ingress). Never install Caddy's root CA on phones
  (no Name Constraints). CLI tools use `NODE_EXTRA_CA_CERTS=D:\lab-data\exports\root.crt`.
  Hosts names only via `scripts/admin/hosts-admin.ps1` (admin).

## Spend and publishing

- Nothing spends or publishes without an explicit human "yes" in the conversation.
- Publishing is LIVE: `PUBLISH_DRY_RUN=0`. Every post needs human approval at `/review`. Metricool = read-only analytics.

  | Network | Route | Note |
  |---|---|---|
  | LinkedIn, X, Facebook | Postiz | chosen per brand in Brands → Channels (`postiz_channel_id`) |
  | Instagram | Buffer | Postiz needs a reachable media URL |
  | Reels, media posts | Telegram handoff (`telegram:<id>`) | owner taps Share; `PUBLISH_MEDIA_VIA=r2` sends images/carousels via R2 to Buffer, reels stay on Telegram |

  A Postiz submission never falls back to Buffer or Telegram; "unknown" = check Postiz before resending.
  Owner decisions 2026-11-29 (Buffer/Telegram) and 2026-12-05 (Postiz split).
- **Stop publishing:** `PUBLISH_DRY_RUN=1` in `compose/apps/content-factory/.env`, recreate content-factory.
- **Emergency stop:** `lab.ps1 stop apps` then `lab.ps1 stop work` (core stays up). `down` is not the stop.
- Paid keys stay out of `.env` (encrypted archive only). Before any paid lane: add a `litellm` DB +
  `DATABASE_URL`, restart litellm, set `max_budget`, then add ONE key.

## Community

- The owner reads supported public comments in Buffer Community and handles DMs in each network's native inbox. CreatorOS keeps Engage hidden. Community activity stays outside lab storage and automation. [Buffer Community guide](https://support.buffer.com/en-us/articles/using-community-in-buffer-jvTv4uQacA)
- Buffer Free includes Community on up to three connected accounts. LinkedIn Pages receive near-real-time comments and profiles poll about every six hours. Free X coverage starts with new posts after connection. Instagram requires a professional account and covers organic comments. Check Instagram natively for ads, boosted posts, stories, and posts published via Buffer reminders. [Buffer plan limits](https://support.buffer.com/en-us/articles/buffer-pricing-and-features-6pJrOPuzIt) · [Network limits](https://support.buffer.com/en-us/articles/how-comments-work-across-each-social-network-in-buffer-community-2IEzkHcO0Q)
- Buffer documents engagement types as experimental and lists Community endpoints on its roadmap. Availability for the lab account is unverified. [GraphQL reference](https://developers.buffer.com/reference.html) · [Buffer API roadmap](https://developers.buffer.com/roadmap.html)
- Defer Chatwoot. It handles Instagram DMs, but self-hosting that connection requires a Meta app and a webhook Meta can reach. The documented native inbox list omits LinkedIn and X. The lab stays Tailscale-only and uses its existing services. [Chatwoot inbox types](https://www.chatwoot.com/hc/user-guide/articles/1677492191-adding-inboxes) · [Self-hosted Instagram requirements](https://developers.chatwoot.com/self-hosted/configuration/features/integrations/instagram-via-instagram-business-login)

## Secrets — never print, commit or move

- `compose/{core,work}/.env`, `compose/apps/*/.env`
- `config/caddy/auth.caddyfile` (bcrypt; regenerate with `docker exec caddy caddy hash-password`, never in `.env`)
- `config/garage/garage.toml`; live `D:\lab-data\searxng\settings.yml` (repo copy is a template)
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
content-factory unit tests: `uv venv $env:TEMP\cf-tests; uv pip install -r apps\content-factory\requirements.txt pytest`,
then `& "$env:TEMP\cf-tests\.venv\Scripts\python.exe" -m pytest apps\content-factory -q`.

## User-owned — do not attempt

TikTok/YouTube/Pinterest posting (paid plan); DeepSeek/Gemini/cloud-video keys; hosting, payments, auth
provider, mail domain; paid MCP keys (Figma, Sentry, 21st); admin scripts in `scripts\admin\`;
Tailscale ACLs/MFA; first-run UI setup.
