# RUNBOOK

Durable how-to for `C:\lab`. Rules, secrets: `AGENTS.md`. Services, URLs, dated state: `README.md`.
Every command goes through `C:\lab\lab.ps1` (`lab.ps1 help`); `scripts\admin\*.ps1` need an elevated shell.

Contents: Wiring · Rebuild from bare Windows · Restore · Known traps · Changing things · content-factory · Postiz · Media lanes · Agent tooling

## Wiring

### Networks

| Network | Created by | Members | Internet |
|---|---|---|---|
| `core_edge` | first `up` of `compose/compose.yaml` | caddy, uptime-kuma, vaultwarden, garage, n8n, litellm, ollama, content-factory, open-webui, searxng, tts, whisper-asr | yes |
| `core_data` | first `up` of `compose/compose.yaml` (`internal: true`) | postgres, redis, n8n, content-factory | **no** |
| `core_render` | first `up` of `compose/compose.yaml` | browserless, content-factory | yes (plain bridge) |

- content-factory is the only container on `core_render` + `core_data`; `lint` fails any other bridge and any non-`core_render` network on browserless.
- `core_render` isolation is name isolation (no DNS for edge/data names), not a firewall.

### Routing

- Caddy is the only front door: 8 sites, `tls internal`, `admin off`. `config/caddy/Caddyfile` + gitignored `config/caddy/auth.caddyfile` (bcrypt snippets, imported first).
- Site -> upstream: `lab.internal` static `config/caddy/index.html` · `kuma` uptime-kuma:3001 · `vault` vaultwarden:80 · `n8n` n8n:5678 · `factory` content-factory:8000 · `llm` litellm:4000 · `search` searxng:8080 · `chat` open-webui:8080.
- No vhost on purpose: whisper-asr:9000, tts:8880, browserless:3000, ollama (loopback `127.0.0.1:11434` only), postgres, redis, garage.
- Local names: `scripts\admin\hosts-admin.ps1` writes the 8 names to the hosts file (`lint` checks Caddyfile <-> hosts parity).
- Tailnet names: `scripts\lab-dns.js` (task `lab-dns`) answers `*.lab.internal` A -> `100.83.176.115` on UDP 53, REFUSED for anything else.
- Firewall (`scripts\admin\tailnet-firewall.ps1`): `lab-tailnet-dns` UDP/53 + `lab-tailnet-https` TCP/443 from `100.64.0.0/10` only.
- Root CA for CLI tools: `docker cp caddy:/data/caddy/pki/authorities/local/root.crt D:\lab-data\exports\root.crt`.

### Data layout

| Where | What | Backed up as |
|---|---|---|
| named volumes on the Docker VHD (C:) | `core_pgdata`, `core_redisdata`, `core_kumadata`, `core_vaultdata`, `core_caddy_data` (internal CA), `core_caddy_config`, `work_n8ndata`, `apps_ttsdata` | `vol-*` tars (`core_*`/`work_*` minus `caddy_config`, `pgdata`); Postgres = the dump; ttsdata never |
| `D:\lab-data\models\ollama` | Ollama models | no (re-pull) |
| `D:\lab-data\media\content-factory` | `/media`: renders, uploads, music, upscales, stock | `dir-content-factory` |
| `D:\lab-data\objects\{data,meta}` | Garage S3 objects | `dir-data`, `dir-meta` |
| `D:\lab-data\open-webui` | open-webui data (`webui.db`) | `dir-open-webui` (minus `cache\`) + SQLite copy |
| `D:\lab-data\searxng\settings.yml` | generated live SearXNG settings | `dir-searxng` |
| `D:\lab-data\whisper\ggml-small.bin` | Whisper model (ro) | no (download, see Rebuild step 4) |
| `D:\lab-data\backups\staging` | nightly generations | offsite restic |
| `D:\lab-data\exports` | credentials, CA, push URLs, restic password | inside `secrets-*.tar.gz.aes` (except `restic-pass.txt`) |

- Unused leftovers of removed apps (`models\comfyui`, `media\{comfyui,twenty}`, `changedetection`, `phoenix`, `perplexica`, `temporal`; keep `postiz`, it is live): delete by hand if unwanted. C: and D: share one SSD.

## Rebuild from bare Windows

Inputs: the repo (`git clone https://github.com/xb3sox/lab.git C:\lab`, or `git clone repo-<stamp>.bundle C:\lab`), one backup generation (whole `staging` folder, or the offsite restic repo), and `restic-pass.txt` from offline storage. `C:\lab` is hardcoded everywhere.

| # | Step | Check |
|---|---|---|
| 1 | Docker Desktop (WSL2) + NVIDIA driver; `.wslconfig` `[wsl2]` `memory=20GB processors=10 swap=4GB networkingMode=mirrored dnsTunneling=true autoMemoryReclaim=gradual sparseVhd=true`, `[experimental] hostAddressLoopback=true`; `wsl --shutdown` | `docker info` shows 10 CPUs / ~21 GB |
| 2 | Tailscale up with `100.83.176.115`; WARP disconnected | `tailscale ip -4`; `warp-cli status` = Disconnected |
| 3 | Node.js, PowerShell 7, git, restic (`winget install restic.restic`); `cd C:\lab\scripts; npm install socket.io-client@4.8.4` (Kuma scripts, no package.json) | versions print |
| 4 | Data dirs: `models\ollama`, `media\content-factory`, `objects\data`, `objects\meta`, `whisper`, `open-webui`, `searxng`, `backups\staging`, `exports`, `reports\trivy` under `D:\lab-data`. Whisper model: `https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin` -> `D:\lab-data\whisper\` (sha256 `1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b`) | all paths exist |
| 5 | Secrets: `lab.ps1 secrets -Mode Decrypt -In <staging>\secrets-<stamp>.tar.gz.aes -Dest <dir>`, copy each file back to its path; re-apply the ACL recipe (`AGENTS.md`) to each | `.env` files exist in `compose\core`, `compose\work`, `compose\apps\{content-factory,searxng,open-webui}`; `auth.caddyfile`, `garage.toml` exist |
| 6 | SearXNG live settings: restore `dir-searxng`, or regenerate from `config/searxng/settings.yml` replacing `ultrasecretkey` with `SEARXNG_SECRET` from its `.env` (never echo it), write `D:\lab-data\searxng\settings.yml` UTF-8 no BOM, ACL-lock | file exists (not a directory) |
| 7 | (networks are created by the first `up`; nothing by hand) | `docker network ls` |
| 8 | Elevated: `scripts\admin\hosts-admin.ps1`, `scripts\admin\tailnet-firewall.ps1`; optional `rdp-lockdown.ps1 -Mode TailnetOnly`, `windows-rdp-harden.ps1` | hosts file has the 8 names on `127.0.0.1` |
| 9 | Restore volumes + Postgres + host dirs ([Restore](#restore)) | drill-style counts match |
| 10 | `lab.ps1 lint`, then `lab.ps1 up core` | 6 containers; `https://lab.internal/` 200 |
| 11 | `lab.ps1 up work`; pull the 4 LiteLLM aliases: `docker exec ollama ollama pull` `qwen3.5:4b` (local), `qwen3:4b-instruct-2507-q4_K_M` (local-fast), `qwen2.5:0.5b` (local-tiny), `qwen3-embedding:0.6b` (embed) | `docker exec ollama nvidia-smi -L` shows the GPU |
| 12 | Local builds, then the rest: `docker compose --project-directory C:\lab\compose up -d --build content-factory whisper-asr open-webui`; `lab.ps1 up apps` | 15 containers, none unhealthy, ports only on caddy |
| 13 | `lab.ps1 sync n8n` | `n8n workflows match the repo.` (3 workflows, each with `settings.errorWorkflow`) |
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
- `node scripts\kuma-monitors.cjs`: all 10 service monitors as code (adds, fixes drift to the policy, deletes retired ones). Never edit monitors in the Kuma UI.
- Push monitors `factory-worker` + `backup-freshness`: `lab.ps1 alerts` (idempotent; writes `exports\kuma-push.json`).
- Host-side (`lab.ps1 tick`, every 5 min): kuma-watchdog (Kuma itself, every vhost via Caddy, Caddy port self-heal), worker-watchdog (also expires jobs queued > 24 h), backup-monitor (re-triggers `lab-nightly` if the dump is stale), canary-push (healthchecks.io).

**Alert policy — one message per real outage, one on recovery:**

| Source | Fires after | Telegram text starts with |
|---|---|---|
| Kuma service monitor | 3 failed retries, ~4 min | Kuma's own DOWN / UP |
| `factory-worker` push | 2 bad ticks, ~10 min | Kuma DOWN / UP |
| `backup-freshness` push | dump > 26 h, nightly failed, or offsite failed | Kuma DOWN / UP |
| kuma-watchdog (sites, Kuma) | 2 bad ticks, ~10 min | `lab: sites down` / `lab: Uptime Kuma is down` |
| canary | host or Docker engine dead | healthchecks.io email/app |

Restarts, recreates and the project switch finish inside these windows, so they make no noise.

## Restore

What `lab.ps1 drill` proves on the newest generation (`-Stamp`/`-Staging` pick another): dump loads into a throwaway pgvector container and matches `counts-<stamp>.json` (DBs, RAG + workflow counts, vector version); every SQLite copy passes `integrity_check`; the secrets archive decrypts and holds `N8N_ENCRYPTION_KEY` and not `restic-pass.txt`; `git bundle verify` passes. Live stack untouched; save the transcript under `D:\lab-data\reports\restore\`.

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
| Prove Postgres | `select extversion from pg_extension where extname='vector'` in `factory` (0.8.7); `select count(*) from rag_chunks` equals `counts-$stamp.json` |
| SQLite (authoritative over the volume tar copy) | extract `sqlite-$stamp.tar.gz`; with the owner stopped, replace `kuma.db` in `core_kumadata`, `db.sqlite3` in `core_vaultdata`, `webui.db` in `D:\lab-data\open-webui`, deleting any `-wal`/`-shm` beside it |
| Host dirs | `tar.exe -xzf "$b\dir-<leaf>-$stamp.tar.gz" -C <parent>`: `content-factory` -> `D:\lab-data\media`; `data`, `meta` -> `D:\lab-data\objects`; `open-webui`, `searxng` -> `D:\lab-data` |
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
| Missing bind-mounted secret file (`auth.caddyfile`, `garage.toml`, searxng `settings.yml`) | Docker creates a directory there; container crash-loops | restore the files before the first `up`; delete the directory |
| Missing `.env` | `${VAR}` interpolates blank; services fail auth | restore it; `config --quiet` must not warn "variable is not set" |
| Hand-made `core_edge`/`core_data` | plain bridge, no `internal: true`, no compose labels | `docker network rm` them, let `compose/compose.yaml` create them |
| Restored dump carries role hashes | `POSTGRES_PASSWORD` only matters at `initdb`; services fail auth if `.env` passwords differ | keep the old `.env` values, or `ALTER ROLE <r> PASSWORD …` |
| Caddy `admin off` | config edits do nothing | `docker restart caddy` after any Caddyfile/auth change |
| Service files | `docker compose` pointed at a single service file starts a separate project and clashes on `container_name` | `lab.ps1 up <tenant>` or `--project-directory C:\lab\compose up -d <service>`; never add `name:` to a fragment (renames volumes) |
| `lab.ps1 up` does not build | local images (`content-factory:0.1.0`, `whisper-cpp:local`, `open-webui:local`) stay stale | `docker compose --project-directory C:\lab\compose up -d --build <service>`; a plain restart keeps the old env too |
| Tailscale IP is literal | new tailnet IP breaks ingress + DNS | edit caddy `ports:` in `compose/core/compose.yaml` and `LAB_DNS_ADDR` / default in `scripts/lab-dns.js` |
| n8n 2.x | no activate toggle; CLI in the container collides on broker port 5679 | `n8n publish:workflow --id=<id>`; CLI runs add `-e N8N_RUNNERS_BROKER_PORT=5699` |
| SearXNG settings | in-container edits are lost | edit the template, regenerate the host file, `lab.ps1 restart searxng` |
| ghcr.io throttled from this host | pulls stall | local builds (whisper, open-webui) against Docker Hub bases |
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
3. `lab.ps1 pull <tier>` -> `lab.ps1 up <tier|tenant>`; for local builds rebuild with `--build` (Dockerfiles pin bases by digest).
4. Prove: `lab.ps1 test`; n8n also `lab.ps1 sync n8n`; litellm also an `embed` call + `/rag/ask`; postgres also `lab.ps1 drill`.
5. `lab.ps1 scan -Targets <container>` and compare.

CVE ledger: there is no hand-kept ledger; `lab.ps1 scan` (Trivy 0.58.1, cached DB) writes per-image JSON to `D:\lab-data\reports\trivy\<stamp>\`.
It exits 1 when any CRITICAL has a fix available: that is the prompt to bump.
An empty scan result is a failure, never "clean".

### n8n workflows as code

1. Edit `apps/verify/workflow-*.json` (keep `id`; keep `settings.errorWorkflow` = error-handler).
2. Commit.
3. `lab.ps1 sync n8n`: imports `git show HEAD:<path>`, `publish:workflow`, restarts n8n, diffs nodes/params/connections/settings against Postgres.

| Workflow | id | Does |
|---|---|---|
| error-handler | `e9h8NdLr7Qa2Xb4Z` | Telegram on any failed run |
| rag-daily | `VXsUQNzrQdCqbXqC` | 04:00 `POST content-factory:8000/rag/ingest-due`; Telegram only on a failed source |
| verify-live | `vIsSWirr6zZe0s8d` | `POST https://n8n.lab.internal/webhook/verify` (`x-verify-key`, `{url,expect}`) -> `/verify`; Telegram on failure |

Manual run: `docker exec -e N8N_RUNNERS_BROKER_PORT=5699 n8n n8n execute --id=<id>`.

## content-factory

FastAPI, `content-factory:8000`; job worker + 5-minute maintenance tick run in-process.

### Auth

- `x-api-key: <API_TOKEN>` or cookie `cf_token`; only `/health` and `/health/comfy` are open. Blank `API_TOKEN` = container refuses to start.
- Browser: `/login` takes the key and sets `cf_token` (httpOnly, Secure, SameSite=Strict, 30 days); `/logout` clears it.
- Cookie writes must be same-origin (`Origin`/`Referer` = `Host`) or 403; `x-api-key` callers are exempt.
- Times without an offset are Asia/Riyadh (`SCHEDULE_TZ`); explicit offsets are kept.

### Operator flow

| Step | Call | Body / result |
|---|---|---|
| Create | `POST /creator/content` | `{title, script, channel}` (youtube/instagram/tiktok/linkedin/x/threads) -> `{content_version_id}`, status `review` |
| Attach asset | `POST /creator/asset-attach` (form) | `content_version_id`, `asset_id`; do it before approving (snapshot hashes title, script, channel, asset_ids) |
| Caption | `POST /creator/caption` | `{content_version_id}` saves `meta.copy`; `{script, channel}` returns copy only; ~30-50 s; does not change the hash |
| Approve / reject | `POST /creator/approve/{id}`, `/creator/reject/{id}` (form `note=`) | 303; approval snapshot valid 24 h |
| Schedule | `POST /creator/schedule/{id}` | `{due_at?}` (omit = asap) -> `{publication_id, state:"scheduled"}`; 422 if approval missing/expired/changed |
| Render | `POST /creator/render/{id}` | `{force, music_asset_id, music_brief, music_seconds=30, subtitles=true}` -> `{job_id}`; needs >= 1 image; not gated on approval |
| Render status | `GET /creator/render/{id}` | `found, status, render_status, render_error, subtitles, rendered, path, url` |
| Publications | `GET /creator/publications/summary` | counts per state + `processing_dryrun`, `processing_stale`, `oldest_processing_at` |
| Lanes | `GET /creator/providers` | configured booleans + env names, never values |
| Health | `GET /creator/health` | db, schema, counts, errors |
| Legacy review | `GET /review`; `POST /drafts/{id}/review`, `/assets/{id}/review` | `{status, note}`, status = approved / rejected / pending |
| RAG | `POST /ingest {url, limit}`, `/rag/ask {question, k, model}`, `/rag/sources {url}`, `/rag/ingest-due {limit}` | public URLs only; `/rag/ask` single-flight (429) |

Files: `/media` = `D:\lab-data\media\content-factory`; renders at `renders\<id>.mp4` (+ `.png`, `.wav`, `.srt`), URL `/media/renders/<id>.mp4`.

Web app: `/app/` (`apps/factory-web`, built into the image): Home, Review, Brands, Design, Assets, Pipeline; data from `/api/home`, `/api/review`. Dev: `npm --prefix apps/factory-web run dev:mock`; tests: `… test`. Old `/creator` pages remain.

### Publishing

- Approved + unscheduled posts get the next free slot (`AUTO_SCHEDULE=1`, `AUTO_SCHEDULE_SLOTS=09:00,18:00`, `AUTO_SCHEDULE_DAYS=1-7`), one per channel per slot, >= 30 min ahead. `GET /creator/autoschedule`.
- Dispatcher re-checks the approval, then posts through Buffer (`BUFFER_TOKEN`, `PUBLISH_DRY_RUN=0`; channel ids via `BUFFER_CHANNEL_<NETWORK>` or the brand's `plan.buffer_channels`). A channel with no mapping fails closed.
- Posts with media go to the owner's Telegram instead (Buffer needs public URLs): row `confirmed`, `provider_id=telegram:<msg>` = delivered, the owner taps Share.
- `PUBLISH_DRY_RUN=1`: rows stop at `processing` with `provider_id=dryrun:…`, never `confirmed`.
- A `processing` row older than 24 h becomes `unknown`: inspect `last_error`, never re-post blindly.

### Autopilot and Telegram approval

- `autopilot.py` runs as its own `autopilot` job (queued by the tick) at most every `AUTOPILOT_EVERY_S` (3600),
  within `AUTOPILOT_BUDGET_S` (240). Writer `AUTOPILOT_MODEL` (`writer`), editor score `AUTOPILOT_JUDGE_MODEL`
  (`judge`; empty = off), trend headlines from `SEARXNG_URL` (empty = off), lessons from learning notes.
- LiteLLM aliases (`config/litellm/config.yaml`): `writer` = z.ai GLM-4.7-Flash, `judge` = Groq gpt-oss-120b,
  both falling back to OpenRouter `:free`, then `local-fast`. Keys `ZAI_API_KEY`, `GROQ_API_KEY`,
  `OPENROUTER_API_KEY` go in `compose/work/.env`; FREE plans only, no card on file (no budget guard yet).
- **Restart order:** recreate `litellm` BEFORE rebuilding `content-factory` (the aliases must exist first).
- Owner alerts (Telegram, at most every 6 h per kind): autopilot failed for every brand; a publish failed.
- Designs (`design.py` v2): layouts bold / minimal / photo / split, rotated per post; safe padding per
  size (feed clears the Instagram 3:4 grid crop, story/reel clear the UI bands); text auto-fits in the
  browser and QC flags `text_overflow`; the photo scrim is solved per photo for >= 6:1 text contrast;
  photos under 720 px are refused, under 1080 px flagged `soft_photo`.
- Autopilot visuals: design posts on LinkedIn/Instagram become carousels (`POST /creator/carousel`:
  PNG slides + a PDF in `meta.carousel_pdf`); reels get a 9:16 design and a story render with boxed
  captions. `AUTOPILOT_VISION_MODEL` (`vision` = z.ai GLM-4.6V-Flash, free; empty = off) flags design
  problems on the review card and in Telegram; it never blocks a post.
- Design colours come from one accent (`design.palette`): accent text is lightened until it reads on dark,
  button text is dark or white by contrast. Text that still overflows drops its body line once; a failed
  vision check switches the layout once (the replaced asset is rejected, never posted).
- Public media (`publicmedia.py`): set all five `R2_*` vars AND `PUBLISH_MEDIA_VIA=r2` in
  `compose/apps/content-factory/.env` (free R2 bucket with public access; Cloudflare asks for a payment
  method on file) and Buffer posts images/carousels itself. Default `telegram` keeps the hand-off. Reels,
  non-image/video files and any failed upload (rolled back) always use the hand-off.
- Lessons: a reject reason becomes an "Avoid: ..." learning note; Brands > Lessons lists/adds/deletes them
  (`GET/POST/DELETE /creator/learning`). Autopilot writes only for LinkedIn/X/Instagram/Facebook, and only
  for networks with a Buffer id once the brand has any. Brand `plan.facts` are the only numbers posts may use.
- Per brand (`POST /brands {name, tone, kit, plan}` or the Brands page): `plan.autopilot`, `per_day` (0-5), `max_queue` (10), `mix`, `networks`, `buffer_channels`, `blackout`, `dry_run` (default true = stores `ideation`, not approvable).
- Visuals from free sources only (Pexels -> Pixabay -> Cloudflare Workers AI). Every post lands in Review.
- `POST /creator/autopilot/run` forces a run; `GET /creator/autopilot/log` shows runs. Undecided drafts left > 7 days are
  archived (never approved or scheduled ones). "Waiting for you" is derived from approval + publication rows (`stage.py`).
- An approval lasts 24 h, then is extended to cover its scheduled slot when autoschedule books it.
- Telegram approval (`TELEGRAM_APPROVE=1`): each autopilot post arrives with Approve/Reject buttons; only `TELEGRAM_CHAT_ID` can decide; buttons are HMAC-signed, single-use, long-poll (no webhook).

### Stop switches

| Stop | Set in `compose/apps/content-factory/.env`, then recreate |
|---|---|
| All publishing | `PUBLISH_DRY_RUN=1` |
| Autopilot | `AUTOPILOT_PAUSED=1` |
| Telegram buttons | `TELEGRAM_APPROVE=0` |
| Auto-scheduling | `AUTO_SCHEDULE=0` |

Recreate = `docker compose --project-directory C:\lab\compose up -d content-factory`. Whole-lab stop: `lab.ps1 stop apps; lab.ps1 stop work`.

Proofs:
- `lab.ps1 test` and `lab.ps1 test -SkipLive` run Content Factory API tests against disposable PostgreSQL. They reuse the local Content Factory image and pinned lab Postgres image, with no published ports or live data.
- `lab.ps1 test full`: gate + CreatorOS E2E (real render, dry-run publish), providers, schema; deletes its own rows.
- For an isolated rehearsal, pass `-ContainerPrefix <prefix>` after `test full`. Use prefixed Content Factory, TTS, and Postgres containers on a private test network with disposable media. Host lint, live read-only probes, and backup checks still inspect the lab host.
- `lab.ps1 test golive [-Require buffer]`: lane-by-lane owner checklist.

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

The deployed workspace key is already configured. For a fresh install, create the owner account, close registration, and set `POSTIZ_API_KEY` in the ignored content-factory environment.

1. Create or select a provider developer app. Register the callback below and save its credential pair in the ignored `compose/apps/postiz/.env`. Keep the values out of chat and Git.
2. After the approved Postiz recreate, open **Brands → Channels → Connect in Postiz**. Add the channel and finish provider consent from a browser on the tailnet. If the provider refuses the private callback, use Buffer for that account.
3. In Brands, select **Refresh Postiz accounts**, choose the account for that network, and save. Changing the destination requires fresh approval for previously approved content.

| Provider | Callback | Variables |
| --- | --- | --- |
| [LinkedIn](https://docs.postiz.com/self-host/providers/linkedin) | `https://postiz.lab.internal/integrations/social/linkedin` | `POSTIZ_LINKEDIN_CLIENT_ID`, `POSTIZ_LINKEDIN_CLIENT_SECRET` |
| [LinkedIn Page](https://docs.postiz.com/self-host/providers/linkedin-page) | `https://postiz.lab.internal/integrations/social/linkedin-page` | Same LinkedIn pair |
| [X](https://docs.postiz.com/self-host/providers/x-twitter) | `https://postiz.lab.internal/integrations/social/x` | `POSTIZ_X_API_KEY`, `POSTIZ_X_API_SECRET` |
| [Facebook Page](https://docs.postiz.com/self-host/providers/facebook) | `https://postiz.lab.internal/integrations/social/facebook` | `POSTIZ_FACEBOOK_APP_ID`, `POSTIZ_FACEBOOK_APP_SECRET` |

Postiz can upload approved local attachments for supported accounts. Instagram stays on Buffer because its media fetch needs a reachable URL. Use the existing Buffer route for reels so they reach Telegram handoff. If a Postiz submission shows as unknown, check Postiz before sending again.

[Postiz Compose](https://docs.postiz.com/self-host/installation/docker-compose) · [Configuration](https://docs.postiz.com/self-host/configuration/reference) · [LinkedIn](https://docs.postiz.com/self-host/providers/linkedin) · [X](https://docs.postiz.com/self-host/providers/x-twitter)

## Media lanes

Every lane fails closed: missing env = `503 … not configured: <ENV>` (names, never values). Keys go in the content-factory `.env`, then recreate.

| Lane | Enabled by | Status | Cost |
|---|---|---|---|
| Voice (Kokoro) | `TTS_URL` (default `http://tts:8880`), opt. `TTS_API_KEY`, `TTS_VOICE` | live | free, CPU |
| Subtitles (whisper.cpp small) | `WHISPER_URL` (default `http://whisper-asr:9000`) | live; render still succeeds if ASR fails | free |
| Captions / hashtags / alt | `LITELLM_URL` + `LITELLM_KEY` (`local-fast`) | live | free, local |
| Render (ffmpeg, 1080x1920 h264/aac) | built in | live | free |
| Sound effects (Openverse) | none; opt. `OPENVERSE_CLIENT_ID/SECRET` for rate limit | live (anonymous) | free |
| Beat grid / onsets | `grid` built in; onsets need librosa in the image | live after rebuild | free |
| Stock (Pexels, Pixabay; photo + video) | `PEXELS_API_KEY`, `PIXABAY_API_KEY` | fail-closed until a key | free |
| Image (Cloudflare Workers AI FLUX schnell) | `CLOUDFLARE_ACCOUNT_ID` + `CLOUDFLARE_AI_TOKEN` | fail-closed | free tier, errors instead of billing |
| Video (HF ZeroGPU LTX-Video) | `HF_TOKEN` | fail-closed; licence not on allowlist yet | free 5 GPU-min/day |
| Image recipes, music (ACE-Step), upscale 4x | `COMFY_URL` (empty); music also via `MUSIC_URL` (REST, none deployed) | fail-closed; any ComfyUI re-enables; workflows in `apps/content-factory/comfy-workflows/` | free, GPU |
| Motion: kie Kling 3.0 | `KIE_API_KEY` | provisional, never called live; i2v needs a public image URL | $0.0755/s 720p |
| Motion: WaveSpeed Seedance 2.5 | `WAVESPEED_API_KEY` | provisional | from $0.18/s |
| Motion: fal | `FAL_KEY` (+ `FAL_MODEL`) | provisional | ~$0.095/s |
| Motion: Replicate | `REPLICATE_API_TOKEN` (+ `REPLICATE_MODEL`) | provisional | ~$0.10/s |
| Lipsync: Hedra | `HEDRA_API_KEY` | provisional | ~$0.05-0.15/s |
| Modal Wan 2.2, Kaggle, Fish TTS | `MODAL_TOKEN_*`, `KAGGLE_*`, `FISH_API_KEY` | registry entry only, no adapter | credits / ~$0.015/min |
| Publish | `BUFFER_TOKEN` + `PUBLISH_DRY_RUN=0` | live (LinkedIn, X, Instagram) | free plan |

- ComfyUI recipes refuse `cost != 0`, licences off the allowlist (openrail++, apache-2.0, bsd-3-clause) and `vram_mb > 6000` before any GPU work. Pass a non-zero seed for reproducibility.
- Upscale copies results from a `/comfy-output` mount: re-enabling it with an external ComfyUI also needs that output shared (`COMFY_OUTPUT_DIR`).

## Agent tooling

- List of servers: `config/agents/toolchain.json` (`servers`; `enabled:false` = keep it off).
- Install: `lab.ps1 agents` runs `claude mcp add -s user` / `codex mcp add` for anything missing and links `C:\lab\skills` into `~/.claude/skills` + `~/.agents/skills`. `-DryRun` prints only.
- Skill packs (standard installer): `npx skills add addyosmani/agent-skills -g -a claude-code -a codex -a cursor` and the same for `usestrix/strix`. Skip duplicates with `--skill <name>`.
- Cursor has no MCP CLI: add servers in Cursor Settings -> MCP. Metricool needs a one-time `/mcp` sign-in.
- `stitch` key: `STITCH_API_KEY` User env var; Claude stores only a `${STITCH_API_KEY}` placeholder, Codex goes through `scripts/stitch-bridge.cmd`.
- Verify: `lab.ps1 test agents` (`e2e.ps1 -Verify`; writes nothing).
