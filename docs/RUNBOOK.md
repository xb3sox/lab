# RUNBOOK

Durable how-to for `C:\lab`. Rules, secrets: `AGENTS.md`. Services, URLs, dated state: `README.md`.
Every command goes through `C:\lab\lab.ps1` (`lab.ps1 help`); `scripts\admin\*.ps1` need an elevated shell.

Contents: Wiring · Rebuild from bare Windows · Restore · Known traps · Changing things · Postiz · Agent tooling

## Wiring

### Networks

| Network | Created by | Members | Internet |
|---|---|---|---|
| `core_edge` | first `up` of `compose/compose.yaml` | caddy, uptime-kuma, vaultwarden, n8n, litellm, searxng, postiz | yes |
| `core_data` | first `up` of `compose/compose.yaml` (`internal: true`) | postgres, redis, n8n, postiz, postiz-temporal | **no** |

- The old `core_render` network (browserless) is gone; Docker keeps it until `docker network rm core_render`.

### Routing

- Caddy is the only front door: 7 sites, `tls internal`, `admin off`. `config/caddy/Caddyfile` + gitignored `config/caddy/auth.caddyfile` (bcrypt snippets, imported first).
- Site -> upstream: `lab.internal` static `config/caddy/index.html` · `kuma` uptime-kuma:3001 · `vault` vaultwarden:80 · `n8n` n8n:5678 · `llm` litellm:4000 · `search` searxng:8080 · `postiz` postiz:5000.
- No vhost on purpose: postgres, redis, postiz-temporal.
- Local names: `scripts\admin\hosts-admin.ps1` writes the 7 names to the hosts file (`lint` checks Caddyfile <-> hosts parity).
- Tailnet names: `scripts\lab-dns.js` (task `lab-dns`) answers `*.lab.internal` A -> `100.83.176.115` on UDP 53, REFUSED for anything else.
- Firewall (`scripts\admin\tailnet-firewall.ps1`): `lab-tailnet-dns` UDP/53 + `lab-tailnet-https` TCP/443 from `100.64.0.0/10` only.
- Root CA for CLI tools: `docker cp caddy:/data/caddy/pki/authorities/local/root.crt D:\lab-data\exports\root.crt`.

### Data layout

| Where | What | Backed up as |
|---|---|---|
| named volumes on the Docker VHD (C:) | `core_pgdata`, `core_redisdata`, `core_kumadata`, `core_vaultdata`, `core_caddy_data` (internal CA), `core_caddy_config`, `work_n8ndata` | `vol-*` tars (`core_*`/`work_*` minus `caddy_config`, `pgdata`); Postgres = the dump |
| `D:\lab-data\searxng\settings.yml` | generated live SearXNG settings | `dir-searxng` |
| `D:\lab-data\postiz\uploads` | Postiz uploaded media | `dir-uploads` |
| `D:\lab-data\postiz\config` | Postiz runtime config (regenerated) | no |
| `D:\lab-data\archive` | retired apps (CreatorOS DB dump + media, open-webui, whisper, ollama models, garage objects) | no: final copies, kept by hand |
| `D:\lab-data\backups\staging` | nightly generations | offsite restic |
| `D:\lab-data\exports` | credentials, CA, push URLs, restic password | inside `secrets-*.tar.gz.aes` (except `restic-pass.txt`) |

- Unused leftovers of removed apps (`models\comfyui`, `media\{comfyui,twenty}`, `changedetection`, `phoenix`, `perplexica`, `temporal`): delete by hand if unwanted. Postgres still holds the retired `factory` database. C: and D: share one SSD.

## Rebuild from bare Windows

Inputs: the repo (`git clone https://github.com/xb3sox/lab.git C:\lab`, or `git clone repo-<stamp>.bundle C:\lab`), one backup generation (whole `staging` folder, or the offsite restic repo), and `restic-pass.txt` from offline storage. `C:\lab` is hardcoded everywhere.

| # | Step | Check |
|---|---|---|
| 1 | Docker Desktop (WSL2); `.wslconfig` `[wsl2]` `memory=20GB processors=10 swap=4GB networkingMode=mirrored dnsTunneling=true autoMemoryReclaim=gradual sparseVhd=true`, `[experimental] hostAddressLoopback=true`; `wsl --shutdown` | `docker info` shows 10 CPUs / ~21 GB |
| 2 | Tailscale up with `100.83.176.115`; WARP disconnected | `tailscale ip -4`; `warp-cli status` = Disconnected |
| 3 | Node.js, PowerShell 7, git, restic (`winget install restic.restic`); `cd C:\lab\scripts; npm install socket.io-client@4.8.4` (Kuma scripts, no package.json) | versions print |
| 4 | Data dirs: `searxng`, `postiz\config`, `postiz\uploads`, `backups\staging`, `exports`, `reports\trivy` under `D:\lab-data` | all paths exist |
| 5 | Secrets: `lab.ps1 secrets -Mode Decrypt -In <staging>\secrets-<stamp>.tar.gz.aes -Dest <dir>`, copy each file back to its path; re-apply the ACL recipe (`AGENTS.md`) to each | `.env` files exist in `compose\core`, `compose\work`, `compose\apps\{searxng,postiz}`; `auth.caddyfile` exists |
| 6 | SearXNG live settings: restore `dir-searxng`, or regenerate from `config/searxng/settings.yml` replacing `ultrasecretkey` with `SEARXNG_SECRET` from its `.env` (never echo it), write `D:\lab-data\searxng\settings.yml` UTF-8 no BOM, ACL-lock | file exists (not a directory) |
| 7 | (networks are created by the first `up`; nothing by hand) | `docker network ls` |
| 8 | Elevated: `scripts\admin\hosts-admin.ps1`, `scripts\admin\tailnet-firewall.ps1`; optional `rdp-lockdown.ps1 -Mode TailnetOnly`, `windows-rdp-harden.ps1` | hosts file has the 7 names on `127.0.0.1` |
| 9 | Restore volumes + Postgres + host dirs ([Restore](#restore)) | drill-style counts match |
| 10 | `lab.ps1 lint`, then `lab.ps1 up core` | 5 containers; `https://lab.internal/` 200 |
| 11 | `lab.ps1 up work` | litellm + n8n running |
| 12 | `lab.ps1 up apps` | 10 containers, none unhealthy, ports only on caddy |
| 13 | `lab.ps1 sync n8n` | `n8n workflows match the repo.` |
| 14 | Kuma ([Monitoring setup](#monitoring-setup)); `lab.ps1 alerts` | all monitors UP |
| 15 | Tasks: `lab.ps1 tasks` (lab-tick, lab-nightly), then register `lab-dns` by hand (below); Tailscale console: nameserver `100.83.176.115` for `lab.internal` + search domain | `Resolve-DnsName x.lab.internal` -> `100.83.176.115` |
| 16 | `lab.ps1 test`, `lab.ps1 backup`, `lab.ps1 drill`, `lab.ps1 offsite -Repo 'G:\My Drive\lab-restic' -Init` (fresh repo only) | `RESTORE DRILL PASSED` |

`lab-dns` task (not created by `lab.ps1 tasks`):

```powershell
$a = New-ScheduledTaskAction -Execute 'C:\Windows\System32\conhost.exe' -Argument '--headless "C:\Program Files\nodejs\node.exe" "C:\lab\scripts\lab-dns.js"'
$t = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1)
$s = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName lab-dns -Action $a -Trigger $t -Settings $s
```

### Monitoring setup

- Channel first: `node scripts\kuma-alert.cjs` with `KUMA_URL`, `KUMA_USER`, `KUMA_PASS` (from `exports\kuma-admin.txt`), `TG_TOKEN`, `NODE_EXTRA_CA_CERTS=D:\lab-data\exports\root.crt`. Updates the single `telegram` channel by name.
- `node scripts\kuma-monitors.cjs`: every service monitor as code (adds, fixes drift to the policy, deletes retired ones). Never edit monitors in the Kuma UI.
- Push monitor `backup-freshness`: `lab.ps1 alerts` (idempotent; writes `exports\kuma-push.json`).
- Host-side (`lab.ps1 tick`, every 5 min): kuma-watchdog (Kuma itself, every vhost via Caddy, Caddy port self-heal), backup-monitor (re-triggers `lab-nightly` if the dump is stale), canary-push (healthchecks.io).

**Alert policy — one message per real outage, one on recovery:**

| Source | Fires after | Telegram text starts with |
|---|---|---|
| Kuma service monitor | 3 failed retries, ~4 min | Kuma's own DOWN / UP |
| `backup-freshness` push | dump > 26 h, nightly failed, or offsite failed | Kuma DOWN / UP |
| kuma-watchdog (sites, Kuma) | 2 bad ticks, ~10 min | `lab: sites down` / `lab: Uptime Kuma is down` |
| canary | host or Docker engine dead | healthchecks.io email/app |

Restarts, recreates and the project switch finish inside these windows, so they make no noise.

## Restore

What `lab.ps1 drill` proves on the newest generation (`-Stamp`/`-Staging` pick another): dump loads into a throwaway pgvector container and matches `counts-<stamp>.json` (DBs, n8n workflows, Postiz organizations and channels); every SQLite copy passes `integrity_check`; the secrets archive decrypts and holds `N8N_ENCRYPTION_KEY` and not `restic-pass.txt`; `git bundle verify` passes. Live stack untouched; save the transcript under `D:\lab-data\reports\restore\`.

Generation = one `<stamp>` (`yyyyMMdd-HHmm`): `pg-`, `counts-`, `sqlite-`, `vol-<volume>-`, `dir-<leaf>-`, `secrets-…aes`, `repo-…bundle`. Kept 7 days; prune refuses if the newest generation lacks a class.

Set once (pwsh 7, so the SQL filter is written without a BOM):

```powershell
$b = 'D:\lab-data\backups\staging'
$stamp = (Get-ChildItem $b -Filter 'pg-*.sql.gz' | Sort-Object LastWriteTime -Desc | Select-Object -First 1).Name -replace '^pg-|\.sql\.gz$',''
```

| What | How |
|---|---|
| Named volumes | per `core_caddy_data core_kumadata core_redisdata core_vaultdata work_n8ndata`: `docker volume create $v; docker run --rm -v "${v}:/data" -v "D:/lab-data/backups/staging:/backup:ro" alpine:3.21 tar xzf "/backup/vol-$v-$stamp.tar.gz" -C /data` (before the owning stack starts) |
| Postgres | `docker compose --project-directory C:\lab\compose up -d postgres`; extract `pg-$stamp.sql.gz` with `tar.exe -xzf`; drop the lines `DROP ROLE IF EXISTS postgres;` and `CREATE ROLE postgres;`; `docker cp` it in; `docker exec postgres psql -U postgres -v ON_ERROR_STOP=1 -q -f /tmp/restore.sql`; then start work/apps |
| Prove Postgres | `select count(*) from workflow_entity` in `n8n` equals `workflows` in `counts-$stamp.json` |
| SQLite (authoritative over the volume tar copy) | extract `sqlite-$stamp.tar.gz`; with the owner stopped, replace `kuma.db` in `core_kumadata`, `db.sqlite3` in `core_vaultdata`, deleting any `-wal`/`-shm` beside it |
| Host dirs | `tar.exe -xzf "$b\dir-<leaf>-$stamp.tar.gz" -C <parent>`: `searxng` -> `D:\lab-data`; `uploads` -> `D:\lab-data\postiz` |
| Secrets | `lab.ps1 secrets -Mode Decrypt -In "$b\secrets-$stamp.tar.gz.aes" -Dest <dir>` (password = `restic-pass.txt`), copy back, re-ACL |
| Repo | `git clone "$b\repo-$stamp.bundle" C:\lab` (or `git fetch` from it into an existing clone) |

From offsite (repo `G:\My Drive\lab-restic`, tag `lab-nightly`, retention 7d/4w/6m):

```powershell
$env:RESTIC_REPOSITORY = 'G:\My Drive\lab-restic'
$env:RESTIC_PASSWORD_FILE = 'D:\lab-data\exports\restic-pass.txt'
restic restore latest --target D:\restore          # restic keeps the source path under the target
lab.ps1 drill -Staging <restored staging dir>      # prove it, then restore from that dir as above
```

- RPO 24 h. Losing `restic-pass.txt` makes the offsite repo and the secrets archive unrecoverable.

## Known traps

| Trap | Effect | Fix |
|---|---|---|
| Missing bind-mounted secret file (`auth.caddyfile`, searxng `settings.yml`) | Docker creates a directory there; container crash-loops | restore the files before the first `up`; delete the directory |
| Missing `.env` | `${VAR}` interpolates blank; services fail auth | restore it; `config --quiet` must not warn "variable is not set" |
| Hand-made `core_edge`/`core_data` | plain bridge, no `internal: true`, no compose labels | `docker network rm` them, let `compose/compose.yaml` create them |
| Restored dump carries role hashes | `POSTGRES_PASSWORD` only matters at `initdb`; services fail auth if `.env` passwords differ | keep the old `.env` values, or `ALTER ROLE <r> PASSWORD …` |
| Caddy `admin off` | config edits do nothing | `docker restart caddy` after any Caddyfile/auth change |
| Service files | `docker compose` pointed at a single service file starts a separate project and clashes on `container_name` | `lab.ps1 up <tenant>` or `--project-directory C:\lab\compose up -d <service>`; never add `name:` to a fragment (renames volumes) |
| Tailscale IP is literal | new tailnet IP breaks ingress + DNS | edit caddy `ports:` in `compose/core/compose.yaml` and `LAB_DNS_ADDR` / default in `scripts/lab-dns.js` |
| n8n 2.x | no activate toggle; CLI in the container collides on broker port 5679 | `n8n publish:workflow --id=<id>`; CLI runs add `-e N8N_RUNNERS_BROKER_PORT=5699` |
| SearXNG settings | in-container edits are lost | edit the template, regenerate the host file, `lab.ps1 restart searxng` |
| ghcr.io throttled from this host | pulls stall (postiz, litellm) | retry; never switch to `:latest` |
| `curl.exe` on Windows | schannel cannot check revocation for the private CA | `--ssl-no-revoke`; node tools use `NODE_EXTRA_CA_CERTS` |
| agent-browser | cannot read the Windows CA store, hangs | always `--ignore-https-errors` |
| Host tasks | run as the interactive user: nothing runs while logged off | known; the external canary alerts on silence |
| `lab.ps1 backup` | `backup.ps1` runs under Windows PowerShell on purpose | call it through `lab.ps1`, not `pwsh -File` |
| `docker image prune` / `system prune --all` | digest-pinned images look dangling and get deleted; re-pull is unreliable | never run them |
| First TLS call after `docker restart caddy` | Windows client may fail once | retry |
| Docker vhdx never shrinks | disk fills | `scripts\admin\compact-docker-disk.ps1` (elevated; stops Docker) |
| Missed scheduled trigger | no run, result 0 | `backup-monitor` starts `lab-nightly` when the dump is >26 h old |

## Changing things

### Add a tenant

1. Copy `compose/apps/_template` to `compose/apps/<name>`; digest-pinned image, `expose:` only, `networks: [edge, data]` (data only if it needs Postgres/Redis), no `name:`.
2. Add `- apps/<name>/compose.yaml` to `include:` in `compose/compose.yaml`.
3. DB: `pwsh -File scripts\new-tenant.ps1 -Name <name>` (own DB + role, `REVOKE ALL FROM PUBLIC`); it prints the generated password once: put it in `compose/apps/<name>/.env`, ACL-lock, add the file to the allowlist in `scripts/lab-secrets.ps1`.
4. Data dir `D:\lab-data\<name>` (or `media\<name>`) + its entry in `scripts/backup.ps1` step 4.
5. Caddy block in `config/caddy/Caddyfile` (gate with `import lab-auth` if the app has no auth), name in `scripts/admin/hosts-admin.ps1` (re-run elevated), monitor in `scripts/kuma-monitors.cjs`.
6. `lab.ps1 lint` -> `lab.ps1 up <name>` -> `docker restart caddy` -> `node scripts\kuma-monitors.cjs` -> `lab.ps1 test`.

Park instead of delete: list it under `parked` in `config/lab-tier.json`.

### Bump an image

1. One image per change. `lab.ps1 backup` first when it owns data (n8n, postgres, kuma, vaultwarden).
2. Resolve the new `tag@sha256` (never `:latest`), edit the compose file, `lab.ps1 lint` + `config --quiet`.
3. `lab.ps1 pull <tier>` -> `lab.ps1 up <tier|tenant>`.
4. Prove: `lab.ps1 test`; n8n also `lab.ps1 sync n8n`; litellm also one chat call per alias; postgres also `lab.ps1 drill`.
5. `lab.ps1 scan -Targets <container>` and compare.

CVE ledger: there is no hand-kept ledger; `lab.ps1 scan` (Trivy 0.58.1, cached DB) writes per-image JSON to `D:\lab-data\reports\trivy\<stamp>\`.
It exits 1 when any CRITICAL has a fix available: that is the prompt to bump.
An empty scan result is a failure, never "clean".

### n8n workflows as code

1. Edit `apps/n8n/workflow-*.json` (keep `id`; keep `settings.errorWorkflow` = error-handler).
2. Commit.
3. `lab.ps1 sync n8n`: imports `git show HEAD:<path>`, `publish:workflow`, restarts n8n, diffs nodes/params/connections/settings against Postgres.

| Workflow | id | Does |
|---|---|---|
| error-handler | `e9h8NdLr7Qa2Xb4Z` | Telegram on any failed run |

Retired 2026-12-05 (unpublished by `lab.ps1 sync n8n`, history kept): rag-daily `VXsUQNzrQdCqbXqC`, verify-live `vIsSWirr6zZe0s8d`.

Manual run: `docker exec -e N8N_RUNNERS_BROKER_PORT=5699 n8n n8n execute --id=<id>`.

## Postiz

Postiz and its private Temporal runtime have no published host ports. They reuse lab Postgres and Redis. Postiz uses its own database role, Temporal uses a separate role and two databases, and Postiz tokens are encrypted with a local key.

### Before activation

- The owner runs `scripts/admin/hosts-admin.ps1` as administrator. For a fresh install, temporarily add the existing Caddy lab login before opening first-run registration. Remove that gate once the owner account exists and registration is closed. The deployed site uses Postiz's own sign-in.
- Provision fresh PostgreSQL databases and owner roles `postiz` and `postiz_temporal` with distinct passwords. Create `postiz` owned by `postiz`, plus `postiz_temporal` and `postiz_temporal_visibility` owned by `postiz_temporal`. Temporal initializes its schema in those databases. Use an authenticated administrative session and interactive password entry. Keep any historical Postiz database or Temporal backup offline to avoid restoring old scheduled posts.
- Copy the Postiz environment example to the ignored app `.env`. Use a URL-encoded PostgreSQL password in `POSTIZ_DATABASE_URL` and the authenticated core Redis URL with a dedicated unused logical database in `POSTIZ_REDIS_URL`. Generate a random JWT secret and a separate 32-byte base64 encryption key. Store the encryption key in the encrypted backup. Losing it prevents decrypting existing social tokens.
- Scan the final pinned Postiz and Temporal images before activation. Review critical findings with fixes available and update the pins when a compatible patched image is available.
- Run `lab.ps1 lint` and Compose config validation with the final configuration. Start or recreate live services only with owner authorization. Verify Postiz and Temporal health, internal HTTPS, and the absence of direct host port bindings.
- Run `node scripts/kuma-monitors.cjs --postiz` with the existing Kuma configuration after Postiz is healthy. If Postiz is retired later, remove its monitor in Kuma.

### Connect an account

For a fresh install, create the owner account and close registration. The workspace API key (Settings → Developers) goes into n8n as a credential, never into workflow JSON.

1. Create or select a provider developer app. Register the callback below and save its credential pair in the ignored `compose/apps/postiz/.env`. Keep the values out of chat and Git.
2. After the approved Postiz recreate, open Postiz → **Add Channel** and finish provider consent from a browser on the tailnet.

| Provider | Callback | Variables |
| --- | --- | --- |
| [LinkedIn](https://docs.postiz.com/self-host/providers/linkedin) | `https://postiz.lab.internal/integrations/social/linkedin` | `POSTIZ_LINKEDIN_CLIENT_ID`, `POSTIZ_LINKEDIN_CLIENT_SECRET` |
| [LinkedIn Page](https://docs.postiz.com/self-host/providers/linkedin-page) | `https://postiz.lab.internal/integrations/social/linkedin-page` | Same LinkedIn pair |
| [X](https://docs.postiz.com/self-host/providers/x-twitter) | `https://postiz.lab.internal/integrations/social/x` | `POSTIZ_X_API_KEY`, `POSTIZ_X_API_SECRET` |
| [Facebook Page](https://docs.postiz.com/self-host/providers/facebook) | `https://postiz.lab.internal/integrations/social/facebook` | `POSTIZ_FACEBOOK_APP_ID`, `POSTIZ_FACEBOOK_APP_SECRET` |

Instagram needs a Meta app ([guide](https://docs.postiz.com/self-host/providers/instagram)) and media at a public URL: switch Postiz to `STORAGE_PROVIDER=cloudflare` with an R2 bucket first ([uploads](https://docs.postiz.com/self-host/configuration/uploads)). Until then Instagram has no route.

[Postiz Compose](https://docs.postiz.com/self-host/installation/docker-compose) · [Configuration](https://docs.postiz.com/self-host/configuration/reference) · [LinkedIn](https://docs.postiz.com/self-host/providers/linkedin) · [X](https://docs.postiz.com/self-host/providers/x-twitter)

## Agent tooling

- List of servers: `config/agents/toolchain.json` (`servers`; `enabled:false` = keep it off).
- Install: `lab.ps1 agents` runs `claude mcp add -s user` / `codex mcp add` for anything missing and links `C:\lab\skills` into `~/.claude/skills` + `~/.agents/skills`. `-DryRun` prints only.
- Skill packs (standard installer): `npx skills add addyosmani/agent-skills -g -a claude-code -a codex -a cursor` and the same for `usestrix/strix`. Skip duplicates with `--skill <name>`.
- Cursor has no MCP CLI: add servers in Cursor Settings -> MCP. Metricool needs a one-time `/mcp` sign-in.
- `stitch` key: `STITCH_API_KEY` User env var; Claude stores only a `${STITCH_API_KEY}` placeholder, Codex goes through `scripts/stitch-bridge.cmd`.
- Verify: `lab.ps1 test agents` (`e2e.ps1 -Verify`; writes nothing).
