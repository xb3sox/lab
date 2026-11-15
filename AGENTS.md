# AGENTS.md — read this before touching C:\lab

Self-hosted, local-first lab on a Windows 11 Pro desktop (i7-8700K, 32 GB, GTX 1060 6 GB),
shared with daily human use. Docker Desktop/WSL2 (capped 20 GB / 10 vCPU), Tailscale-only ingress,
Docker Compose only. 22 containers in 13 stacks: `compose/core` (Caddy, Postgres+pgvector, Redis,
Uptime Kuma, Vaultwarden, Garage S3), `compose/work` (n8n, LiteLLM, Ollama, browserless),
`compose/heavy` (ComfyUI), `compose/apps/<tenant>` (content-factory, postiz+temporal, twenty+worker,
searxng, umami, changedetection, whisper-asr, phoenix, vane; `open-webui` compose exists, image still
pulling -> 23rd container). Caddy is the
single front door (`tls internal`, `*.lab.internal`); everything else uses `expose:` and `core_edge`/
`core_data`. Repo `C:\lab` (git, branch main), data `D:\lab-data` (never in git). Workflows are code.

## Read order

1. `AGENTS.md` (this file)
2. `docs/HANDOFF.md` — current state, invariants, gotchas, next work
3. `docs/VERIFICATION.md` — how to prove each phase still works
4. `docs/RUNBOOK.md` — only when rebuilding from bare Windows (order, restore, traps)

## Hard rules

- Only Caddy publishes ports: `127.0.0.1:80`, `127.0.0.1:443`, `100.83.176.115:443` (Tailscale).
  Everything else is `expose:`-only. Adding a published port is a bug, not a feature.
- Every service: `cap_drop: [ALL]`, `no-new-privileges`, and only the `cap_add` it proves it needs.
  Never mount `docker.sock`, never `privileged`.
- New services follow the same template rules: copy `compose/apps/_template`, `expose:` only,
  digest-pinned image, data under `D:\lab-data\<app>` (or `media\<app>`), and that dir added to
  `scripts/backup.ps1`.
- Pin every image by `tag@sha256` (`@sha256` alone is fine). Never `:latest`. Read
  `docs/SECURITY-SCAN.md` before touching any image; update it after a bump.
- Never print, commit, or move secrets. `.env` files, `config/caddy/auth.caddyfile`,
  `config/garage/garage.toml`, `D:\lab-data\exports\*` stay untracked and unprinted.
- Workflows are code: edit `apps/verify/workflow-*.json` (keep the `id` field), commit, then run
  `scripts/n8n-sync.ps1`. Never edit workflows in the n8n UI — that is how drift starts.
- Validate before any restart: `scripts/lint.ps1` clean and
  `docker compose --project-directory C:\lab\compose\<stack> config --quiet` exits 0.
- Do not rebuild or re-architect. Add capability, keep one tool per job (no second workflow
  engine, vector DB, or automation runner).
- The stack is running. Do not restart containers or scheduled tasks unless asked.
- User-owned blockers — do not attempt: platform developer apps (Meta/X/LinkedIn/TikTok/YouTube ->
  Postiz channels), DeepSeek + Gemini keys, offsite USB drives (see HANDOFF "User-owned blockers").

## Verify

```powershell
pwsh -File C:\lab\scripts\lint.ps1            # compiled invariants; must print `lint: clean`
pwsh -File C:\lab\scripts\stack.ps1 status    # health + RAM per container
```

Then work through `docs/VERIFICATION.md`. Baseline: `docker ps -q | Measure` = 22 (23 once
`open-webui` pulls), no unhealthy, only caddy publishes. Scheduled-task export of the DNS server runs
`conhost.exe --headless node.exe scripts\lab-dns.js`; the old `lab-dns-run.ps1` wrapper is gone.

## Backups and restore drill

- Nightly 03:00, task `lab-backup` -> `D:\lab-data\backups\staging`: `pg_dumpall --clean` + volume
  and host-dir tars (pgdata excluded on purpose; the dump is the restore path). Manual: `scripts/backup.ps1`.
- Restore drill: `pwsh -File C:\lab\scripts\restore-drill.ps1` must print `RESTORE DRILL PASSED`
  with counts equal live. Re-run after any schema change.
- Offsite restic/USB is NOT done: one disk = total loss, RPO 24 h. Never claim backups are offsite.

## Docs map

`README.md` layout + docs map; `docs/HANDOFF.md` state and next work; `docs/VERIFICATION.md` proof
commands; `docs/ARCHITECTURE.md` design (layers, modes, storage, budget); `docs/SECURITY-SCAN.md`
image CVE state and triage before any image change.
