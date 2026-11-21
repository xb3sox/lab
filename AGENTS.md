# AGENTS.md — rules for any agent touching C:\lab

Self-hosted, local-first lab on a Windows 11 Pro desktop (i7-8700K, 32 GB, GTX 1060 6 GB),
shared with daily human use. Docker Desktop/WSL2 (capped 20 GB / 10 vCPU), Tailscale-only ingress,
Docker Compose only. Repo `C:\lab` (git, branch `main`), data `D:\lab-data` (never in git).
Workflows are code.

Baseline — re-verify, never trust prose: **23 containers in 4 compose projects (core, work, heavy, apps) · 13 Caddy sites, 13 live
vhosts · 18 Uptime Kuma monitors, all UP · 145 CRITICAL (107 fixable) / 4056 HIGH over 23 images
(refresh 2026-11-16 17:50: umami bumped to 3.5.0 `13 -> 0` criticals; ComfyUI is 106/90/1972 and
needs a local rebuild, see `compose/heavy/comfyui-build/README.md`).**
`open-webui` is a local build (`open-webui:local`, v0.13.3). Details and tables: `README.md`
(services, URLs) and `docs/ARCHITECTURE.md` (wiring, data, monitoring).

## Read order

1. `AGENTS.md` (this file) — rules you may not break
2. `README.md` — what exists, services + URLs, how to use it
3. `PLAN.md` — open work in priority order; the ONLY next-steps list, `README.md` points here
4. `docs/ARCHITECTURE.md` — networks, routing, data layout, monitoring, backups, gotchas (and the
   rebuild order when you are restoring from bare Windows)
5. `docs/OPERATIONS.md` — command-by-command proof for every phase, the setup matrix, and the image
   CVE ledger (read before touching any image)
6. `docs/CONTENT.md` — the CreatorOS Lite pipeline, publishing and the operator quickstart
7. `docs/MEDIA.md` — motion, music, speech, lipsync and upscale lanes
8. `docs/AGENT-TOOLING.md` — the agent tool manifest, shared skills and the automation suites

## Hard rules

- Only Caddy publishes ports: `127.0.0.1:80`, `127.0.0.1:443`, `100.83.176.115:443` (Tailscale).
  Everything else is `expose:`-only. Adding a published port is a bug, not a feature.
- Every service: `cap_drop: [ALL]`, `no-new-privileges`, and only the `cap_add` it proves it needs.
  Never mount `docker.sock`, never `privileged`.
- New service: copy `compose/apps/_template`, `expose:` only, digest-pinned image, data under
  `D:\lab-data\<app>` (or `media\<app>`), and that dir added to `scripts/backup.ps1`. Also add the
  Caddy block, the name to `scripts/hosts-admin.ps1`, and a Kuma monitor to `scripts/kuma-monitors.cjs`.
- Pin every image by `tag@sha256` (`@sha256` alone is fine). Never `:latest`. Read
  `docs/OPERATIONS.md` before touching any image; update it after a bump. Locally built images
  (`content-factory:0.1.0`, `whisper-cpp:local`, `open-webui:local`) have no registry digest: a
  `build:` block is the documented exception, and their Dockerfiles pin the base images by digest.
- Never print, commit, or move secrets (list under **Secrets**). Never put a secret in a URL or query
  string: the reverse proxy and uvicorn access logs record the whole path, so a negative auth test must
  use a decoy (see `scripts/selftest.ps1`).
- Workflows are code: edit `apps/verify/workflow-*.json` (keep the `id` field), commit, then run
  `scripts/n8n-sync.ps1` (import -> `n8n publish:workflow` -> restart -> diff against Postgres).
  Keep both workflows wired to `settings.errorWorkflow` (`workflow-error-handler.json`).
  Never edit workflows in the n8n UI — that is how drift starts.
- content-factory auth is `x-api-key` (or the `cf_token` cookie set out of band), never `?token=`:
  the query form was removed because it leaked the token into logs and browser history. `/health` and
  `/health/comfy` are the only unauthenticated routes.
- Validate before any restart: `scripts/lint.ps1` clean and
  `docker compose --project-directory C:\lab\compose\<stack> config --quiet` exits 0.
- Do not rebuild or re-architect. Add capability, keep one tool per job (no second workflow
  engine, vector DB, or automation runner).
- Agent tooling has one source: `config/agents/toolchain.json`, rendered to every agent by
  `scripts/sync-agents.ps1` and verified by `sync-agents.ps1 -Verify` + `e2e.ps1 -Verify`. Never
  hand-edit an agent's MCP config, never add a second copy of a skill (they are junctions), and never
  register a second driver for a surface that already has one. A server declared `enabled:false` is
  written disabled to DSH and removed from the CLI agents — that is how leftovers get cleaned, not by
  editing four files. Plugin-owned capability (`openmotion` MCP, `office*`/`dsh-doc` skills) is
  reported by the verifier, never copied into the shared roots. Details: `docs/AGENT-TOOLING.md`.
- The stack is running. Do not restart containers or scheduled tasks unless asked.
- Scheduled tasks (`lab-backup`, `lab-dns`, `lab-kuma-watchdog`) run through
  `conhost.exe --headless`; never `-WindowStyle Hidden` (Windows Terminal still flashes) and never
  S4U (needs admin).
- Do not install Caddy's root CA on phones: the internal CA has no Name Constraints, so enrolling it
  grants machine-wide HTTPS interception power, and its key lives in the `core_caddy_data` volume.
  CLI tools use `NODE_EXTRA_CA_CERTS=D:\lab-data\exports\root.crt`.
- WARP stays disconnected on this host: connected, tailscaled cannot sync and all tailnet ingress dies.
- Never re-enable the Cloudflare quick tunnels in the ComfyUI image (`chmod -x /usr/bin/cloudflared`
  in the entrypoint is deliberate).
- Hosts file: `scripts/hosts-admin.ps1` carries 13 names and needs admin. It matches names exactly,
  removes stale `*.lab.internal` entries (e.g. the removed Vane's `ask`) and adds the bare
  `lab.internal`; the live file now holds all 13 exact entries (`127.0.0.1 lab.internal`, no `ask`).
  Do not add any other name by hand.

## Secrets — never print, commit, or move

- `compose/core/.env`, `compose/work/.env`, and `compose/apps/{content-factory,postiz,searxng,twenty,umami,open-webui}/.env`
- `config/caddy/auth.caddyfile` — bcrypt hashes for the gated `comfy`/`llm` vhosts and vault `/admin`.
  Command-line creds: `D:\lab-data\exports\app-basic-auth.txt`. Regenerate with
  `docker exec caddy caddy hash-password --plaintext '<pass>'` and paste the hash in literally.
  Do not move hashes into `.env`: compose interpolates `$` there and mangles bcrypt.
- `config/garage/garage.toml` (rpc_secret); `config/searxng/settings.yml` is a TEMPLATE that must keep
  the `ultrasecretkey` placeholder — the live secret file is `D:\lab-data\searxng\settings.yml`.
- Agent MCP configs hold the Stitch API key (or a `${env:STITCH_API_KEY}` reference):
  `~/.claude.json`, `~/.cursor/mcp.json`, `~/.dsh/dsh-mcp.json`, `~/.codex/config.toml`, plus their
  `*.bak-*` siblings. `STITCH_API_KEY` is a User environment variable. These files are
  inheritance-disabled (see the ACL recipe below); prune their backups, never commit them.
  Never pass a key via `--header`/`add-json` on a shared or logged command line, and never put one in
  a repo path (`C:\lab\.vscode\mcp.json` must keep `${env:STITCH_API_KEY}`).
- Account credentials: `D:\lab-data\exports\{app-basic-auth,vault-account,kuma-admin,postiz-admin}.txt`,
  `telegram-bot.txt` / `telegram-chat.txt`.
- DeepSeek + Gemini keys are NOT set. When added: `compose/work/.env`, then restart `litellm`.
- ACLs: every secret file, `D:\lab-data\exports` and `backups\staging` is inheritance-disabled and
  granted only to `Administrators`, `SYSTEM`, the interactive user. Re-apply after creating one:
  `icacls <path> /inheritance:r /grant:r "BUILTIN\Administrators:(F)" "NT AUTHORITY\SYSTEM:(F)" "$env:USERNAME:(F)"`.
  `Authenticated Users: Modify` is the inherited default here — that is what this fixes.

## Verify

```powershell
pwsh -File C:\lab\scripts\lint.ps1            # -> lint: clean (14 compose files, 13 Caddy sites)
pwsh -File C:\lab\scripts\selftest.ps1        # change gate: every step PASS, exit 0 (-SkipLive = offline half)
# content-factory unit suite (needs a venv; the image itself carries no pytest):
#   uv venv $env:TEMP\cf-tests ; uv pip install -r apps\content-factory\requirements.txt pytest
#   & "$env:TEMP\cf-tests\.venv\Scripts\python.exe" -m pytest apps\content-factory -q
pwsh -File C:\lab\scripts\stack.ps1 status    # health + RAM per container
pwsh -File C:\lab\scripts\sync-agents.ps1 -Verify   # agent toolchain: servers + skills, per agent
pwsh -File C:\lab\scripts\e2e.ps1 -Verify           # CLI probes + MCP registration + live DSH status
```

Then work through `docs/OPERATIONS.md` in order. Expected baseline: `docker ps -q | Measure` = 23,
no unhealthy, only caddy publishes. The DNS task runs `conhost.exe --headless node.exe scripts\lab-dns.js`;
the old `lab-dns-run.ps1` wrapper is gone.

## Backups and restore drill

- Nightly 03:00, task `lab-backup` -> `D:\lab-data\backups\staging`: `pg_dumpall --clean` + volume and
  host-dir tars (pgdata excluded on purpose; the dump is the restore path), pruned after 7 days.
  Manual: `scripts/backup.ps1`.
- Restore drill: `pwsh -File C:\lab\scripts\restore-drill.ps1` must print `RESTORE DRILL PASSED`
  with counts equal live. Re-run after any schema change.
- `scripts/kuma-watchdog.ps1` is the only thing watching the backup task (stale/short dump or failed
  `LastTaskResult`).
- Offsite restic/USB is NOT done: one disk = total loss, RPO 24 h. Never claim backups are offsite.

## Blockers — user-owned, do not attempt

- Platform developer apps (Meta, X, LinkedIn, TikTok, YouTube) -> Postiz channel connect.
- DeepSeek + Gemini API keys.
- **Product delivery decisions**: hosting/deploy target, payments, auth provider, sending domain for
  real email. None exists yet; nothing in this repo renders them, and adding a local stand-in would
  be the duplicate-driver mistake in another form.
- **Paid/account MCP keys**: Figma seat (dev-mode MCP), Sentry, 21st (`TWENTYFIRST_API_KEY`, server is
  wired `enabled:false` until the key exists), Context7 (already connected through the claude.ai
  account). Cloud video keys: `KIE_API_KEY`, `WAVESPEED_API_KEY`, `HEDRA_API_KEY`.
- Admin-only steps from this shell: `hosts-admin.ps1`, `tailnet-firewall.ps1`, `rdp-lockdown.ps1`,
  `windows-rdp-harden.ps1`.
- First-run UI setup and the open work list live in `PLAN.md` ("Open work, in priority order") — done
  by the human; `README.md` only points there.

## Docs map

| Doc | Answers |
|---|---|
| `README.md` | what the lab is, services + URLs, how to use it |
| `PLAN.md` | open work in priority order (the single next-steps list) |
| `docs/ARCHITECTURE.md` | how it is wired: networks, routing, data, monitoring, backups, gotchas, WEBRELAY, and the bare-Windows rebuild runbook |
| `docs/OPERATIONS.md` | how to prove each phase, the setup matrix (service → env var), image CVE ledger + decisions |
| `docs/CONTENT.md` | CreatorOS Lite pipeline, approval, publish, render, report; content plan; operator quickstart |
| `docs/MEDIA.md` | motion (kie/WaveSpeed/fal/Replicate), music, TTS, lipsync, upscale lanes + decisions |
| `docs/AGENT-TOOLING.md` | the one manifest (`config/agents/toolchain.json`): servers, skills, CLIs, capability matrix, web/desktop/Android suites |

