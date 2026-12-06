# RUNBOOK

How-to for `C:\lab`. Rules and secrets: `AGENTS.md`. State and URLs: `README.md`.
Everything goes through `C:\lab\lab.ps1` (`lab.ps1 help`); `scripts\admin\*.ps1` need an elevated shell.

## Wiring

| Network | Members | Internet |
|---|---|---|
| `core_edge` | caddy, uptime-kuma, vaultwarden, n8n, litellm, searxng, postiz | yes |
| `core_data` (`internal: true`) | postgres, redis, n8n, postiz, postiz-temporal | **no** |

Both are created by the first `up` of `compose/compose.yaml`; never by hand.

- **Caddy** is the only front door: 7 sites, `tls internal`, `admin off`. `config/caddy/Caddyfile` + gitignored
  `auth.caddyfile` (bcrypt snippets). Sites: `lab.internal` (static `index.html`) · `kuma` · `vault` · `n8n` · `llm` ·
  `search` · `postiz`. No vhost: postgres, redis, postiz-temporal.
- **Names**: local via `scripts\admin\hosts-admin.ps1` (lint checks Caddyfile ↔ hosts parity); tailnet via
  `scripts\lab-dns.js` (task `lab-dns`, `*.lab.internal` → `100.83.176.115`, REFUSED otherwise).
- **Firewall**: `scripts\admin\tailnet-firewall.ps1` (UDP 53 + TCP 443 from `100.64.0.0/10` only).
- **Root CA** for CLI tools: `docker cp caddy:/data/caddy/pki/authorities/local/root.crt D:\lab-data\exports\root.crt`.

| Data | Backed up as |
|---|---|
| volumes `core_{pgdata,redisdata,kumadata,vaultdata,caddy_data,caddy_config}`, `work_n8ndata` | `vol-*` tars (not `pgdata`/`caddy_config`); Postgres = the dump |
| `D:\lab-data\searxng\settings.yml` | `dir-searxng` |
| `D:\lab-data\postiz\uploads` | `dir-uploads` |
| `D:\lab-data\exports` (creds, CA, push URLs) | inside `secrets-*.tar.gz.aes` (never `restic-pass.txt`) |
| `D:\lab-data\backups\staging` | offsite restic |
| `D:\lab-data\archive` (retired apps, `factory` DB dumps) | no: final copies, kept by hand |

## Rebuild from bare Windows

Inputs: the repo (`git clone https://github.com/xb3sox/lab.git C:\lab` or a `repo-<stamp>.bundle`), one backup
generation, and `restic-pass.txt` from offline storage. `C:\lab` is hardcoded.

| # | Step | Check |
|---|---|---|
| 1 | Docker Desktop (WSL2); `.wslconfig` `memory=12GB processors=10 swap=4GB networkingMode=mirrored dnsTunneling=true autoMemoryReclaim=gradual sparseVhd=true`, `[experimental] hostAddressLoopback=true` | `docker info`: 10 CPUs / ~12 GB |
| 2 | Tailscale up with `100.83.176.115`; WARP disconnected | `tailscale ip -4` |
| 3 | Node.js, PowerShell 7, git, restic; `cd C:\lab\scripts; npm install socket.io-client@4.8.4` | versions print |
| 4 | Dirs under `D:\lab-data`: `searxng`, `postiz\{config,uploads}`, `backups\staging`, `exports`, `reports\trivy` | exist |
| 5 | Secrets: `lab.ps1 secrets -Mode Decrypt -In <aes> -Dest <dir>`, copy back, ACL recipe (`AGENTS.md`) | `.env` files + `auth.caddyfile` exist |
| 6 | SearXNG: restore `dir-searxng`, or render `config/searxng/settings.yml` with `SEARXNG_SECRET` (UTF-8 no BOM, ACL-lock) | a file, not a directory |
| 7 | Elevated: `hosts-admin.ps1`, `tailnet-firewall.ps1`; optional `rdp.ps1` (tailnet-only + hardened) | hosts has 7 names |
| 8 | [Restore](#restore) volumes, Postgres, host dirs | counts match |
| 9 | `lab.ps1 lint`; `lab.ps1 up platform` → `up automation` → `up publishing` | 10 containers, ports only on caddy |
| 10 | `lab.ps1 sync n8n` · `lab.ps1 kuma` · `lab.ps1 tasks` + `lab-dns` (below); Tailscale DNS: `100.83.176.115` for `lab.internal` | all monitors UP |
| 11 | `lab.ps1 test` · `backup` · `drill` · `offsite -Repo 'G:\My Drive\lab-restic' -Init` (fresh repo only) | `RESTORE DRILL PASSED` |

```powershell
$a = New-ScheduledTaskAction -Execute 'C:\Windows\System32\conhost.exe' -Argument '--headless "C:\Program Files\nodejs\node.exe" "C:\lab\scripts\lab-dns.js"'
$t = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1)
$s = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName lab-dns -Action $a -Trigger $t -Settings $s
```

## Monitoring

- `lab.ps1 kuma` = Kuma as code (`scripts/kuma.cjs`): Telegram channel (from `exports\telegram-bot.txt`), service
  monitors (any not in code are reported), push monitor `backup-freshness` (URL → `exports\kuma-push.json`), then every
  beat read back. Idempotent. Never edit monitors in the Kuma UI.
- `lab.ps1 tick` (every 5 min): canary-push (healthchecks.io), kuma-watchdog (Kuma itself, every vhost, Caddy
  self-heal), backup-monitor (re-runs `lab-nightly` if the dump is stale).

| Source | Fires after | Message |
|---|---|---|
| Kuma monitor | 3 retries, ~4 min | Kuma DOWN / UP |
| `backup-freshness` | dump > 26 h, or nightly/offsite failed | Kuma DOWN / UP |
| kuma-watchdog | 2 bad ticks, ~10 min | `lab: sites down` / `lab: Uptime Kuma is down` |
| canary | host or Docker engine dead | healthchecks.io |

## Restore

`lab.ps1 drill` proves the newest generation without touching the live stack: the dump loads into a throwaway
Postgres and matches `counts-<stamp>.json`; SQLite copies pass `integrity_check`; the secrets archive decrypts;
`git bundle verify` passes. A generation = one `<stamp>`: `pg-`, `counts-`, `sqlite-`, `vol-*`, `dir-*`, `secrets-…aes`,
`repo-…bundle`; kept 7 days.

| What | How |
|---|---|
| Volumes | per volume, before its stack starts: `docker volume create $v; docker run --rm -v "${v}:/data" -v "D:/lab-data/backups/staging:/backup:ro" alpine:3.21 tar xzf "/backup/vol-$v-$stamp.tar.gz" -C /data` |
| Postgres | `up -d postgres`; extract `pg-$stamp.sql.gz`; drop `DROP ROLE IF EXISTS postgres;` / `CREATE ROLE postgres;`; `docker cp` in; `psql -U postgres -v ON_ERROR_STOP=1 -q -f /tmp/restore.sql` |
| SQLite (wins over the tar) | owner stopped: replace `kuma.db` / `db.sqlite3`, delete `-wal`/`-shm` |
| Host dirs | `tar.exe -xzf dir-<leaf>-$stamp.tar.gz -C <parent>` (`searxng` → `D:\lab-data`, `uploads` → `D:\lab-data\postiz`) |
| Secrets / repo | `lab.ps1 secrets -Mode Decrypt …` · `git clone repo-$stamp.bundle C:\lab` |

Offsite: `$env:RESTIC_REPOSITORY='G:\My Drive\lab-restic'; $env:RESTIC_PASSWORD_FILE='D:\lab-data\exports\restic-pass.txt';
restic restore latest --target D:\restore`, then `lab.ps1 drill -Staging <dir>`. RPO 24 h. Losing `restic-pass.txt`
loses offsite + secrets.

## Known traps

| Trap | Fix |
|---|---|
| Missing bind-mounted file → Docker makes a directory, crash-loop | restore files before the first `up`; delete the directory |
| Missing `.env` → blank vars | `config --quiet` must not warn "variable is not set" |
| Restored dump carries role hashes | keep the old `.env` passwords, or `ALTER ROLE` |
| Caddy `admin off` | `docker restart caddy` after any Caddyfile/auth change; first TLS call after may fail once |
| Compose on one fragment → separate project, name clash | `lab.ps1 up <app>` or `--project-directory C:\lab\compose`; never `name:` |
| New tailnet IP | caddy `ports:` in `compose/platform/compose.yaml` + `scripts/lab-dns.js` |
| n8n 2.x CLI collides on broker port 5679 | `docker exec -e N8N_RUNNERS_BROKER_PORT=5699 n8n n8n …` |
| SearXNG in-container edits lost | edit template, regenerate host file, `lab.ps1 restart searxng` |
| ghcr.io throttled | retry; never `:latest` |
| `curl.exe` and the private CA | `--ssl-no-revoke`; node uses `NODE_EXTRA_CA_CERTS` |
| Host tasks need a logged-in user | the external canary alerts on silence |
| `backup.ps1` is Windows PowerShell on purpose | always via `lab.ps1 backup` |
| `image prune` / `system prune --all` deletes digest pins | never run them |
| Docker vhdx never shrinks | `scripts\admin\compact-docker-disk.ps1` |

## Changing things

### Add an app

1. Copy `compose/_template` → `compose/<group>/<name>` (automation or publishing); digest-pinned image, `expose:` only, no `name:`.
2. Add it to `include:` in `compose/compose.yaml`.
3. DB (if needed), password typed by you, never echoed:
   `docker exec -it postgres psql -U postgres -c "CREATE ROLE <name> LOGIN PASSWORD '…'" -c "CREATE DATABASE <name> OWNER <name>" -c "REVOKE ALL ON DATABASE <name> FROM PUBLIC"`.
   Password → `compose/<group>/<name>/.env` (ACL-lock; add to `scripts/lab-secrets.ps1`).
4. Data dir `D:\lab-data\<name>` + `scripts/backup.ps1`.
5. Caddy block (`import lab-auth` if no own auth), `scripts/admin/hosts-admin.ps1`, monitor in `scripts/kuma.cjs`.
6. `lab.ps1 lint` → `lab.ps1 up <name>` → `docker restart caddy` → `lab.ps1 kuma` → `lab.ps1 test`.

### Bump an image

1. One image per change; `lab.ps1 backup` first if it owns data.
2. New `tag@sha256`, edit compose, `lab.ps1 lint` + `config --quiet`, `lab.ps1 pull <group>` → `lab.ps1 up <group|app>`.
3. Prove: `lab.ps1 test` (+ `sync n8n` for n8n, one chat call per alias for litellm, `drill` for postgres).
4. `lab.ps1 scan` (Trivy → `D:\lab-data\reports\trivy\<stamp>\`; exit 1 = a fixable CRITICAL; empty = failure).

### n8n workflows

Edit `apps/n8n/workflow-*.json` (keep `id` and `settings.errorWorkflow` = error-handler) → commit → `lab.ps1 sync n8n`
(imports `HEAD`, publishes, restarts n8n, diffs against Postgres). Workflows: error-handler `e9h8NdLr7Qa2Xb4Z`.Manual run: `docker exec -e N8N_RUNNERS_BROKER_PORT=5699 n8n n8n execute --id=<id>`.

## Postiz

Own login; no host ports; Postgres roles `postiz` and `postiz_temporal` (databases `postiz`, `postiz_temporal`,
`postiz_temporal_visibility`); Redis on its own logical DB; tokens encrypted with `POSTIZ_ENCRYPTION_KEY` (in the
encrypted backup; losing it loses every social token). The workspace API key goes into n8n credentials, never JSON.

Connect an account: provider app → callback below → keys in `compose/publishing/postiz/.env` (never chat/Git) →
recreate Postiz (owner yes) → **Add Channel** from a tailnet browser.

| Provider | Callback | Variables |
|---|---|---|
| LinkedIn (+ Page) | `https://postiz.lab.internal/integrations/social/linkedin` (`/linkedin-page`) | `POSTIZ_LINKEDIN_CLIENT_ID`, `_SECRET` |
| X | `https://postiz.lab.internal/integrations/social/x` | `POSTIZ_X_API_KEY`, `_SECRET` |
| Facebook Page | `https://postiz.lab.internal/integrations/social/facebook` | `POSTIZ_FACEBOOK_APP_ID`, `_SECRET` |

Instagram needs a Meta app and media at a public URL (`STORAGE_PROVIDER=cloudflare` + R2).
Docs: [compose](https://docs.postiz.com/self-host/installation/docker-compose) ·
[config](https://docs.postiz.com/self-host/configuration/reference) · [providers](https://docs.postiz.com/self-host/providers/linkedin).

## Mobile (Android)

Maestro flows in `mobile/flows/*.yaml` over `adb`; commands and rules in `mobile/README.md`.
Rebuild: Android SDK (`platform-tools`, `emulator`, an AVD such as `Pixel_8_API35`) under `%LOCALAPPDATA%\Android\Sdk`,
JDK 21 + Maestro under `%LOCALAPPDATA%\Programs\lab-tools\{jdk21,maestro}`. Check: `lab.ps1 mobile up` →
`lab.ps1 mobile test settings-smoke` → `lab.ps1 mobile down`. Reports: `D:\lab-data\reports\mobile\<stamp>\`.
