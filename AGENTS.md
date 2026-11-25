# AGENTS.md — rules for any agent touching C:\lab

Self-hosted, local-first lab on a Windows 11 Pro desktop (i7-8700K, 32 GB, GTX 1060 6 GB),
shared with daily human use. Docker Desktop/WSL2 (capped 20 GB / 10 vCPU), Tailscale-only ingress,
Docker Compose only. Repo `C:\lab` (git, branch `main`), data `D:\lab-data` (never in git).
Workflows are code.

Baseline: **re-verify, never trust prose.** The dated counts (containers, vhosts, monitors, CVEs) live in
`README.md` → **State at handoff**; the per-image CVE detail lives in `docs/OPERATIONS.md` → Image CVE
ledger. Read them there, do not copy them into another file. Tables: `README.md` (services, URLs) and
`docs/ARCHITECTURE.md` (wiring, data, monitoring).

## Read order

Always (≈30 KB together):

1. `AGENTS.md` (this file) — rules you may not break
2. `README.md` → **State at handoff** and **Open work** (not the done-history)
3. `docs/INDEX.md` — one row per job, so you open a section instead of a file

Then load only what the task needs (these are reference manuals, 52–112 KB each; grep, do not
read whole):

| Task | Doc | Section |
|---|---|---|
| rebuild/restore, networks, data layout, traps | `docs/ARCHITECTURE.md` | the matching Step / Known traps |
| prove a phase, bump an image, CVE ledger | `docs/OPERATIONS.md` | Verification ledger / Setup matrix / Image CVE ledger |
| CreatorOS pipeline, publishing, API bodies | `docs/CONTENT.md` | the endpoint/step section |
| motion, music, TTS, lipsync, upscale | `docs/MEDIA.md` | that lane only |
| MCP servers, skills, CLI probes, e2e | `docs/AGENT-TOOLING.md` | capability matrix / that surface |

Default context budget: AGENTS + README state + INDEX ≈ 30 KB (≈7.5k tokens). Do not open the
whole of ARCHITECTURE/OPERATIONS/CONTENT/MEDIA to answer one question.

## Hard rules

- Only Caddy publishes ports: `127.0.0.1:80`, `127.0.0.1:443`, `100.83.176.115:443` (Tailscale).
  Everything else is `expose:`-only. Adding a published port is a bug, not a feature.
  **One exception:** `ollama` on `127.0.0.1:11434` (loopback only, never tailnet/LAN) for the SWAY
  browser extension (`OLLAMA_ORIGINS`, commit `c72771c`). `scripts/lint.ps1` allows exactly that
  bind; any other ollama port still fails. Pin `OLLAMA_ORIGINS` to SWAY's extension id once it is fixed.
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
  `/health/comfy` are the only unauthenticated routes. Cookie-authenticated writes must be same-origin
  (`_same_origin` in `main.py`): sibling `*.lab.internal` sites are same-site, so `SameSite` alone
  would let them approve posts.
- Gate vhosts without app-level auth at Caddy: `n8n` (except `/webhook/*`, which carries its own
  `x-verify-key`) and `watch` are behind the `(lab-auth)` snippet in `config/caddy/auth.caddyfile`.
  Gate new tenants the same way instead of trusting the app's default login. n8n must keep a claimed
  owner: `isInstanceOwnerSetUp` must be `true` (`n8n audit` + `/rest/settings` prove it).
- Paid/external provider keys stay out of the plaintext `.env` while there is no budget gate; the
  encrypted archive is the store. Keep ComfyUI on demand.
- **`browserless` must run**: RAG ingestion renders pages through it — parked, every URL fails with
  `render: ConnectError`. It is a functional dependency, not an optional lane.
- The external canary (`lab-canary`) gates on the Docker engine plus the six always-on `core`
  containers, not just host reachability: Kuma lives inside Docker, so without that gate a dead
  engine pinged green forever (it did, 2026-11-22).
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
- Scheduled tasks (`lab-backup`, `lab-dns`, `lab-kuma-watchdog`, `lab-canary`) run through
  `conhost.exe --headless`; never `-WindowStyle Hidden` (Windows Terminal still flashes) and never
  S4U (needs admin).
- Do not install Caddy's root CA on phones: the internal CA has no Name Constraints, so enrolling it
  grants machine-wide HTTPS interception power, and its key lives in the `core_caddy_data` volume.
  CLI tools use `NODE_EXTRA_CA_CERTS=D:\lab-data\exports\root.crt`.
- WARP stays disconnected on this host: connected, tailscaled cannot sync and all tailnet ingress dies.
- Never re-enable the Cloudflare quick tunnels in the ComfyUI image (`chmod -x /usr/bin/cloudflared`
  in the entrypoint is deliberate).
- Hosts file: `scripts/hosts-admin.ps1` carries 12 names and needs admin. It matches names exactly,
  removes stale `*.lab.internal` entries (e.g. the removed Vane's `ask`) and adds the bare
  `lab.internal`; the live file now holds all 12 exact entries (`127.0.0.1 lab.internal`, no `ask`).
  Do not add any other name by hand.

## Spend, approvals and emergency stop

- **Nothing spends or publishes without an explicit human "yes" in the conversation.** Publishing is
  **LIVE since 2026-11-23** (owner said "go live"): `PUBLISH_DRY_RUN=0`, `PUBLISH_PROVIDER=buffer`
  (free plan: LinkedIn, X, Instagram). The only plaintext external key is `BUFFER_TOKEN` (free,
  cannot spend). Posts WITH media go to the owner's Telegram (`publisher.TelegramHandoff`, row `confirmed`, provider `telegram:<id>` = delivered, owner taps Share) because Buffer only takes public URLs and the lab has none. Every post still needs a human approval at `/review`; the auto-scheduler only picks
  the slot. Stop: set `PUBLISH_DRY_RUN=1` in `compose/apps/content-factory/.env` and recreate
  content-factory. Metricool MCP = analytics only (`createScheduledPost`/`updateScheduledPost` denied).
  Postiz and Temporal were removed 2026-11-23; Buffer is the only publisher. Every paid key stays out of `.env`.
- **Budget enforcement does not exist yet** (LiteLLM has no `DATABASE_URL`, so no spend store). Before
  any paid lane is re-enabled: decrypt the archive, add ONE key, add a `litellm` DB + `DATABASE_URL`,
  restart litellm, set `max_budget`. Order matters; the key goes last.
- **Approval gates that already exist:** content-factory `/assets/{id}/review` +
  `/drafts/{id}/review` (human approves before publication), n8n `errorWorkflow` on every workflow,
  `scripts/sandbox-run.ps1` for generated code.
- **Emergency stop:** `stack.ps1 -Action stop -Mode apps` then `-Mode work`. That parks every tenant and
  worker while `core` (Caddy, Postgres, Redis, Kuma, Vaultwarden, Garage) keeps running, so TLS,
  monitoring and the vault stay up and the stop is instantly reversible with `-Action start`. `down`
  removes containers and is NOT the emergency stop.
- **Queue TTL (fixed 2026-11-22):** `worker-watchdog.ps1` expires any content-factory job queued longer
  than 24 h (`status=queued` -> `failed`, `last_error='expired: …'`), so abandoned jobs stop inflating
  `/health.queued`. Two jobs stuck since 2026-11-16 were expired this way. It is idempotent; raise the
  window with `-MaxQueuedAgeH` only for a deliberate long-running job.

## Secrets — never print, commit, or move

- `compose/core/.env`, `compose/work/.env`, and `compose/apps/{content-factory,searxng,twenty,umami,open-webui}/.env`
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
- Account credentials: `D:\lab-data\exports\{app-basic-auth,vault-account,kuma-admin}.txt`,
  `telegram-bot.txt` / `telegram-chat.txt`, and `healthchecks-ping.txt` (the external canary's ping
  URL — anyone holding it can suppress a host-death alert by faking pings).
- `D:\lab-data\exports\restic-pass.txt` — restic repository password. **The one secret that must also
  live offline.** It is deliberately NOT inside the encrypted secrets archive. All of the above are
  packaged (encrypted) by `scripts/lab-secrets.ps1` into `secrets-<stamp>.tar.gz.aes` in the nightly
  staging, using this file as the passphrase.
- Cloud and paid provider keys are DISABLED as of 2026-11-22 (spending lock): the values were removed
  from the plaintext `.env` files and exist only in the encrypted secrets archive. Publishing is live via Buffer (see Spend, above).
  Re-enabling any lane is a deliberate act: decrypt the archive, restore one key, and enforce a budget
  first. `N8N_BLOCK_ENV_ACCESS_IN_NODE` stays `false` because both workflows read `$env.*` through
  expressions; migrating them to n8n credentials is the documented follow-up.
- ACLs: every secret file, `D:\lab-data\exports` and `backups\staging` is inheritance-disabled and
  granted only to `Administrators`, `SYSTEM`, the interactive user. Re-apply after creating one:
  `icacls <path> /inheritance:r /grant:r "BUILTIN\Administrators:(F)" "NT AUTHORITY\SYSTEM:(F)" "$env:USERNAME:(F)"`.
  `Authenticated Users: Modify` is the inherited default here — that is what this fixes.

## Verify

```powershell
pwsh -File C:\lab\scripts\lint.ps1            # -> lint: clean (13 compose files, 12 Caddy sites)
pwsh -File C:\lab\scripts\selftest.ps1        # change gate: every step PASS, exit 0 (-SkipLive = offline half)
# content-factory unit suite (needs a venv; the image itself carries no pytest):
#   uv venv $env:TEMP\cf-tests ; uv pip install -r apps\content-factory\requirements.txt pytest
#   & "$env:TEMP\cf-tests\.venv\Scripts\python.exe" -m pytest apps\content-factory -q
pwsh -File C:\lab\scripts\stack.ps1 status    # health + RAM per container
pwsh -File C:\lab\scripts\sync-agents.ps1 -Verify   # agent toolchain: servers + skills, per agent
pwsh -File C:\lab\scripts\e2e.ps1 -Verify           # CLI probes + MCP registration + live DSH status
pwsh -File C:\lab\scripts\restore-drill.ps1         # newest generation: postgres + sqlite + secrets + bundle
pwsh -File C:\lab\scripts\lab-secrets.ps1           # rebuild the encrypted secrets artifact into staging
```

Then work through `docs/OPERATIONS.md` in order. Expected baseline: 18 lab containers running (21 declared, 3 parked in `config/lab-tier.json`),
no unhealthy, only caddy publishes. The DNS task runs `conhost.exe --headless node.exe scripts\lab-dns.js`;
the old `lab-dns-run.ps1` wrapper is gone.

## Backups and restore drill

- Nightly 03:00, task `lab-backup` -> `D:\lab-data\backups\staging`, one stamped generation:
  `pg-<stamp>.sql.gz` (pg_dumpall --clean; the restore path — pgdata is excluded on purpose),
  `counts-<stamp>.json` (dump-time counters the drill compares against), `sqlite-<stamp>.tar.gz`
  (consistent `VACUUM INTO` copies of kuma/vaultwarden/open-webui), `vol-*` and `dir-*` tars,
  `secrets-<stamp>.tar.gz.aes` (encrypted gitignored secrets + operator credentials; see
  `scripts/lab-secrets.ps1`), `repo-<stamp>.bundle` (git bundle of C:\lab). Prune is
  completeness-guarded: it refuses to delete older generations if the newest one is missing an
  artifact class. Manual: `scripts/backup.ps1`.
- Restore drill: `pwsh -File C:\lab\scripts\restore-drill.ps1` must print `RESTORE DRILL PASSED`:
  postgres restored into a throwaway container and compared to `counts-<stamp>.json` (dump-time, NOT
  live), every SQLite copy must pass `integrity_check`, the secrets archive must decrypt with the
  restic password and contain `N8N_ENCRYPTION_KEY`, and the git bundle must verify. Save the
  transcript under `D:\lab-data\reports\restore\`. Re-run after any schema change.
- The restic repository password (`D:\lab-data\exports\restic-pass.txt`) is the single secret that must
  also exist OFFLINE. It is never inside the secrets archive (that would be circular). Lose it and the
  external repository is unrecoverable.
- `scripts/kuma-watchdog.ps1` watches the edge (every vhost through Caddy) and the backup state;
  `scripts/backup-monitor.ps1` pushes freshness to Kuma every 15 min.
- Offsite restic is LIVE: repository `G:\My Drive\lab-restic` (Google Drive mount; Drive sync is the
  offsite leg), task `lab-offsite` daily 03:30, `restic check --read-data-subset=5%` each run. Verified
  2026-11-22: restore from Drive + full drill passed. The `rclone:` backend is configured but unusable
  until a private OAuth client_id exists (shared id is rate-limited and retires in 2026). The password
  file `D:\lab-data\exports\restic-pass.txt` must also exist offline.

## Blockers — user-owned, do not attempt

- TikTok/YouTube/Pinterest posting: needs a paid Buffer plan or a free-channel swap (Metricool posting needs its paid plan).
- DeepSeek + Gemini API keys.
- **Product delivery decisions**: hosting/deploy target, payments, auth provider, sending domain for
  real email. None exists yet; nothing in this repo renders them, and adding a local stand-in would
  be the duplicate-driver mistake in another form.
- **Paid/account MCP keys**: Figma seat (dev-mode MCP), Sentry, 21st (`TWENTYFIRST_API_KEY`, server is
  wired `enabled:false` until the key exists), Context7 (already connected through the claude.ai
  account). Cloud video keys: `KIE_API_KEY`, `WAVESPEED_API_KEY`, `HEDRA_API_KEY`.
- Admin-only steps from this shell: `hosts-admin.ps1`, `tailnet-firewall.ps1`, `rdp-lockdown.ps1`,
  `windows-rdp-harden.ps1`.
- Tailscale console: ACLs, device approval, MFA — the edge is reachable by any tailnet device.
- ComfyUI migration decision: drop it, keep it with compensating controls, or invest.
- First-run UI setup and the open work list live in `README.md` ("Open work, in priority order") — done
  by the human.

