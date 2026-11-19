# RUNBOOK — rebuild this lab from bare Windows

Peer docs: `docs/ARCHITECTURE.md` (design: networks, data, monitoring, backups, gotchas),
`docs/VERIFICATION.md` (proof commands), `docs/SECURITY-SCAN.md` (image CVEs before you pull or build
anything), `README.md` (services and URLs), `AGENTS.md` (hard rules). This file is the ordered rebuild
path for a machine with nothing on it.

Follow it top to bottom. Every step has a **Why** (one line) and a **Check** (what you must see
before moving on). If a Check fails, stop — the next step depends on it.

Target state when this runbook is done: **22 containers in 12 stacks (3 stacks + 9 `compose/apps`
dirs, `open-webui` included), 13 Caddy sites / 13 live vhosts, none unhealthy, only Caddy publishing
ports, `scripts/lint.ps1` clean, 15 Kuma monitors all UP, restore drill PASSED.**

---

## Step 0 — Assemble the three inputs

You need these before you start; two of them are **not** in git.

| Input | What it is | Where it comes from |
|---|---|---|
| **Repo** | `C:\lab` at branch `main` | `git clone <private-url> C:\lab` **or** a copy of the old `C:\lab`. This repo has **no git remote configured** (`git -C C:\lab remote -v` is empty), so there is no URL to clone unless one was added since. Change the path to `C:\lab`: every script hardcodes it. |
| **Backups** | `D:\lab-data\backups\staging`: `pg-<stamp>.sql.gz` + `vol-*.tar.gz` + `dir-*.tar.gz` | nightly task `lab-backup` (03:00); `backup-monitor` (15 min) flips the Kuma `backup-freshness` monitor DOWN when the newest dump is >26 h and **restarts the task itself** if it is not running. Copy the whole folder. |
| **Secrets list** | the 8 `.env` files plus `auth.caddyfile`, `garage.toml` and the generated searxng settings (**Step 2.2**) + `D:\lab-data\exports\*` (account credentials, `root.crt`, Telegram token/chat) + the Telegram bot token/chat id | offline copy. Not in git, **not in the backups**. |

Also have: model weights (**Step 4.1**), and the Tailscale account that owns the old tailnet.

---

## Step 1 — Prerequisites

### 1.1 Windows + Docker Desktop (WSL2 backend)

```
docker version
docker compose version        # this build: v5.7.0
```

**Why** every stack is Docker Compose; there is no imperative setup to fall back on.
**Check** `Server: ...` block present and `docker compose version` prints a version.

### 1.2 Cap WSL2 at 20 GB / 10 vCPU, mirrored networking

`%USERPROFILE%\.wslconfig`:

```ini
[wsl2]
memory=20GB
processors=10
swap=4GB
networkingMode=mirrored
dnsTunneling=true
autoMemoryReclaim=gradual
sparseVhd=true

[experimental]
hostAddressLoopback=true
```

```powershell
wsl --shutdown          # then start Docker Desktop again
```

**Why** the host is shared with daily desktop use: Docker gets at most 20 GB / 10 vCPU.
`networkingMode=mirrored` + `dnsTunneling` is required for Tailscale/WSL interop — and it is exactly
why `compose/work` and `compose/heavy` pin `dns: [1.1.1.1, 8.8.8.8]` (Docker's internal resolver
fails under mirrored networking).
**Check**

```powershell
wsl -l -v                                  # docker-desktop  Running  VERSION 2
docker info --format '{{.NCPU}} / {{.MemTotal}}'   # 10 / ~21.4 GB
```

### 1.3 GPU passthrough

**Why** `compose/work:ollama` and `compose/heavy:comfyui` reserve an `nvidia` device; without
WSL2 GPU support those two services do not start. Needs an NVIDIA driver on the host and Docker
Desktop's WSL2 GPU support.
**Check** (after Step 6.2): `docker exec ollama nvidia-smi -L` prints `GPU 0: NVIDIA GeForce GTX 1060 6GB`.

### 1.4 Tailscale up, with IP `100.83.176.115`

```powershell
tailscale ip -4
tailscale status
```

**Why** `compose/core` binds the Tailscale address **literally** (`100.83.176.115:443:443`) and
`scripts/lab-dns.js` defaults to the same address. If your new tailnet hands out a different IP,
edit **both** before Step 6: the `caddy` `ports:` entry in `compose/core/compose.yaml`, and
`LAB_DNS_ADDR` (env, or the default in `scripts/lab-dns.js`).
**Check** `tailscale ip -4` → `100.83.176.115`, and `tailscale status` shows the host online.

### 1.5 Cloudflare WARP must be disconnected

```powershell
warp-cli status        # Disconnected / "Manual Disconnection"
```

**Why** with WARP connected, `tailscaled` cannot reach its control plane (WSAEACCES) and the daemon
never syncs — the whole tailnet ingress disappears.
**Check** `Disconnected`. If connected: `warp-cli disconnect`.

### 1.6 Node.js, PowerShell 7, git

```powershell
node --version                 # this build: v26.13.1, at C:\Program Files\nodejs\node.exe
(Get-Command pwsh).Source      # this build: ...\WindowsApps\Microsoft.PowerShell_8wekyb3d8bbwe\pwsh.exe
git --version
```

**Why** `node` runs the DNS server and the Kuma scripts; `pwsh` runs every lab script. The exact
paths matter: scheduled task `lab-dns` hardcodes `C:\Program Files\nodejs\node.exe` and
`lab-kuma-watchdog` hardcodes the Microsoft Store `pwsh.exe` path (both from `Get-Command` on the
original host). Re-check both paths against the registered task actions.
**Check** all three print a version.

### 1.7 Hosts entries (`hosts-admin.ps1`, needs admin)

```powershell
# elevated PowerShell:
pwsh -File C:\lab\scripts\hosts-admin.ps1
```

**Why** `*.lab.internal` must resolve to `127.0.0.1` for this host's browser and CLI tools; Caddy
serves all of them from loopback.
**Check**

```powershell
Get-Content C:\Windows\System32\drivers\etc\hosts | Select-String 'lab.internal'
```

must list **13** entries, all `127.0.0.1`: `kuma`, `vault`, `llm`, `n8n`, `comfy`, `factory`, `postiz`,
`twenty`, `search`, `chat`, `stats`, `watch` (`.lab.internal`) plus the bare `lab.internal` — and no
`ask.lab.internal` (Vane's, removed 2026-11-15). The script matches names exactly and drops stale
entries, so there is no hand fix.

---

## Step 2 — Repo + secrets

### 2.1 Get the repo in place

```powershell
git clone <private-url> C:\lab        # or copy the old C:\lab
cd C:\lab
git log --oneline -1
```

**Why** `C:\lab` is hardcoded in `scripts/*`, `compose/*` bind mounts and the scheduled tasks.
**Check** `git status --porcelain` is empty (or only your own scratch files) and
`Test-Path C:\lab\compose\core\compose.yaml` is `True`.

### 2.2 Restore the gitignored secret files

```powershell
# 1) per-stack .env (8 files) — use the matching group in C:\lab\.env.example where one exists;
#    each compose.yaml names every ${VAR} it interpolates
Test-Path C:\lab\compose\core\.env
Test-Path C:\lab\compose\work\.env
Test-Path C:\lab\compose\apps\content-factory\.env
Test-Path C:\lab\compose\apps\postiz\.env
Test-Path C:\lab\compose\apps\searxng\.env            # SEARXNG_SECRET
Test-Path C:\lab\compose\apps\twenty\.env
Test-Path C:\lab\compose\apps\umami\.env
Test-Path C:\lab\compose\apps\open-webui\.env
# 2) Caddy basic-auth hashes (comfy/llm vhosts + vault /admin)
Test-Path C:\lab\config\caddy\auth.caddyfile
# 3) Garage node config (rpc_secret)
Test-Path C:\lab\config\garage\garage.toml
# 4) SearXNG live settings (generated from the tracked template, see below)
Test-Path D:\lab-data\searxng\settings.yml
```

**Why** all of these are gitignored, so git gives you nothing. Compose interpolates `${VAR}` from the
`.env` beside each compose file: a missing `.env` yields empty values and services fail on start
(postgres with a blank password, n8n with no DB password, content-factory with a malformed
`DATABASE_URL`). A missing **`auth.caddyfile`** or **`garage.toml`** is worse: Docker creates a
*directory* in its place, so Caddy's `import auth.caddyfile` and Garage's `-v .../garage.toml:ro`
fail and the containers crash-loop. For `garage.toml` there is a placeholder template next to it:
`config/garage/garage.toml.example` (fill `rpc_secret`).
**Check**

```powershell
foreach ($d in 'core','work','heavy','apps\content-factory','apps\postiz','apps\twenty','apps\searxng',
               'apps\umami','apps\changedetection','apps\whisper','apps\phoenix','apps\open-webui') {
  docker compose --project-directory "C:\lab\compose\$d" config --quiet; "== $d exit=$LASTEXITCODE"
}
```

all `exit=0` and **no** `... variable is not set. Defaulting to a blank string.` warning on stderr.
Then lock the files down again (this fix is inherited-ACL `Authenticated Users: Modify`):

```powershell
icacls C:\lab\compose\core\.env /inheritance:r /grant:r "BUILTIN\Administrators:(F)" "NT AUTHORITY\SYSTEM:(F)" "$env:USERNAME:(F)"
# repeat for the other 7 .env files, both config files, D:\lab-data\searxng\settings.yml,
# D:\lab-data\exports and D:\lab-data\backups\staging
```

**Why** `docs/VERIFICATION.md` asserts no `Authenticated Users`/`Users` ACE and inheritance off.

**SearXNG settings** one more host-generated secret file: compose mounts `D:\lab-data\searxng\settings.yml` (outside git, host-side — not tracked, not in the backups) because Docker never interpolates bind-mounted files. Generate it from the tracked template, substituting the `SEARXNG_SECRET` value from `compose/apps/searxng/.env` (never echo it), then lock it like the others:

```powershell
$s = ((Get-Content C:\lab\compose\apps\searxng\.env | Select-String '^SEARXNG_SECRET=' | Select-Object -First 1).Line -split '=',2)[1].Trim()
New-Item -ItemType Directory -Force D:\lab-data\searxng | Out-Null
(Get-Content C:\lab\config\searxng\settings.yml -Raw).Replace('ultrasecretkey', $s) | Set-Content D:\lab-data\searxng\settings.yml -Encoding utf8NoBOM
icacls D:\lab-data\searxng\settings.yml /inheritance:r /grant:r "BUILTIN\Administrators:(F)" "NT AUTHORITY\SYSTEM:(F)" "${env:USERNAME}:(F)"
```

**Check** `docker exec searxng grep -c ultrasecretkey /etc/searxng/settings.yml` prints `0` and the file mounts writable. Regenerate after editing `config/searxng/settings.yml`; if the host file is missing, Docker creates a directory there and searxng crash-loops.

### 2.3 Node deps for the Kuma scripts

```powershell
cd C:\lab\scripts
npm install socket.io-client@4.8.4
```

**Why** `scripts/kuma-monitors.cjs` and `scripts/kuma-alert.cjs` `require('socket.io-client')` and
run from `C:\lab\scripts`. There is no `package.json`; `node_modules/` is gitignored, so a fresh
clone has none. (`scripts/lab-dns.js` and `scripts/n8n-diff.cjs` have no dependencies.)
**Check** `Test-Path C:\lab\scripts\node_modules\socket.io-client` → `True`.

---

## Step 3 — Docker networks

```powershell
docker network create core_gpu
docker network create core_render
docker network ls --format '{{.Name}}'
```

**Why** `core_gpu` and `core_render` are declared `external: true` by `compose/work`,
`compose/heavy` and `compose/apps/*`, and **nothing in the repo creates them** — `up` fails with
`network core_gpu declared as external, but could not be found`.
**Why not all four** `core_edge` and `core_data` are *owned* by `compose/core` (project `core`): the
first `up` of that stack creates them, and that is the only way `core_data` gets
`internal: true` (no internet, DB network unreachable from `core_edge`). Do **not** create them by
hand: a hand-made `core_data` is a plain bridge (loses `internal: true`) and does not carry the
`com.docker.compose.*` labels compose expects. If you already created them:

```powershell
docker network rm core_data core_edge     # must be detached from every container first
```

**Why not internal** `docker network create` makes plain bridges: `docker network inspect core_gpu
core_render` reports `Internal=false` on both, so they keep NAT egress. n8n/postgres are unreachable
from them only because they are not members (Docker DNS is per network) — name isolation, not a
firewall.

**Check** `docker network ls` shows `core_gpu` and `core_render`; after Step 6.2 `core_edge` and
`core_data` appear with project label `core`, and `docker network inspect core_data` shows
`Internal: true`.

---

## Step 4 — Data dirs on `D:`

```powershell
$dirs = @(
  'D:\lab-data\models\comfyui','D:\lab-data\models\ollama',
  'D:\lab-data\media\content-factory','D:\lab-data\media\comfyui','D:\lab-data\media\postiz',
  'D:\lab-data\media\twenty',
  'D:\lab-data\objects\data','D:\lab-data\objects\meta',
  'D:\lab-data\temporal',
  'D:\lab-data\changedetection','D:\lab-data\whisper','D:\lab-data\phoenix','D:\lab-data\open-webui',
  'D:\lab-data\searxng',
  'D:\lab-data\backups\staging','D:\lab-data\exports','D:\lab-data\reports\trivy'
)
$dirs | ForEach-Object { New-Item -ItemType Directory -Force -Path $_ | Out-Null }
```

Mount map these come from (verbatim from the compose files):

| Path on `D:` | Used by | Mount |
|---|---|---|
| `models\comfyui` | comfyui | `/opt/ComfyUI/models` |
| `models\ollama` | ollama | `/root/.ollama` |
| `media\comfyui` | comfyui, content-factory | `/opt/ComfyUI/output`, `/comfy-output:ro` |
| `media\content-factory` | content-factory | `/media` |
| `media\postiz` | postiz | `/uploads` |
| `media\twenty` | twenty, twenty-worker | `/app/packages/twenty-server/.local-storage` |
| `objects\data`, `objects\meta` | garage | `/var/lib/garage/data`, `/var/lib/garage/meta` |
| `temporal` | temporal | `/data` (`temporal.db`) |
| `changedetection` | changedetection | `/datastore` |
| `whisper` | whisper-asr | `/models` |
| `phoenix` | phoenix | `/data` |
| `open-webui` | open-webui | `/app/backend/data` (SQLite + model cache) |
| `searxng\settings.yml` | searxng | `/etc/searxng/settings.yml` (file bind, generated) |
| `backups\staging` | lab-backup + restore | host only |
| `exports` | scripts, credentials, CA, watchdog state | host only |
| `reports\trivy` | `scripts/scan-images.ps1` | host only |

**Why** bind mounts must exist before `up`; Docker otherwise creates them root-owned with default
ACLs, and this split keeps sequential IO (models/media/backups) off the Docker VHD on `C:`.
**Check** `$dirs | Where-Object { -not (Test-Path $_) }` prints nothing.

### 4.1 Model weights (not in git, not in the backups)

Place these four files under `D:\lab-data\models\comfyui` (ComfyUI subdirectory layout):

| File | Size | Subdirectory |
|---|---|---|
| `RealVisXL_V5.0_Lightning_fp16.safetensors` | 6.6 GB | `checkpoints/` (SDXL engine) |
| `z-image-turbo-Q4_K_M.gguf` | 3.7 GB | `diffusion_models/` (zimage engine) |
| `qwen_3_4b.safetensors` | 7.7 GB | `text_encoders/` (CPU-offloaded encoder) |
| `ae.safetensors` | 0.3 GB | `vae/` |

Ollama model tags are pulled once the `work` stack is up — **Step 6.2**.

**Why** the weights are far too large to back up (and are gitignored); ComfyUI resolves them by these
exact filenames, and its `--lowvram` profile plus the 6 GB VRAM budget depends on this particular set
(no fp8/bf16 on Pascal).
**Check** after Step 6.2/6.3: an `sdxl` generation returns a PNG (cold first run ~133 s).

**Gap** the repo records the filenames but not the download URLs; source them from the original
Civitai/Hugging Face pages (see Appendix, "what the repo cannot tell you").

---

## Step 5 — Restore data, in this order

Nothing is running yet. All commands below are PowerShell 7 (`pwsh`) — the SQL filter must be
BOM-free, and Windows PowerShell 5.1 would add one.

Set these once; every restore command below uses them. `$stamp` is taken from the newest dump, and
all artifacts of one backup run share it.

```powershell
$b     = 'D:\lab-data\backups\staging'
$stamp = (Get-ChildItem $b -Filter 'pg-*.sql.gz' | Sort-Object LastWriteTime -Descending |
          Select-Object -First 1).Name -replace '^pg-|\.sql\.gz$',''
$stamp                                    # e.g. 20261115-1938
```

### 5.1 Named volumes from `vol-*.tar.gz`

```powershell
foreach ($v in 'core_caddy_data','core_kumadata','core_redisdata','core_vaultdata','work_n8ndata','heavy_comfyuser') {
  docker volume create $v | Out-Null
  docker run --rm -v "${v}:/data" -v "D:/lab-data/backups/staging:/backup:ro" alpine:3.21 `
      tar xzf "/backup/vol-$v-$stamp.tar.gz" -C /data
}
```

**Why** Vaultwarden, Kuma, Redis and n8n keep their state in named volumes on the Docker VHD, which
is **not** backed up as a file — the tars are the only copy. `core_caddy_data` also holds the
internal CA, so restoring it keeps every issued `*.lab.internal` cert and `exports\root.crt` valid.
Two volumes are deliberately absent from the tars: `core_caddy_config` (regenerated on start) and
`core_pgdata` (excluded from backups on purpose — a live Postgres data dir tars inconsistently, the
logical dump in Step 5.2 is the restore path).
**Check** `docker run --rm -v core_vaultdata:/d alpine:3.21 ls /d` is not empty;
`docker volume ls` lists all six.

### 5.2 Postgres: start it, then load the dump

```powershell
# start ONLY postgres (this also creates core_edge + core_data, internal = true)
docker compose --project-directory C:\lab\compose\core up -d postgres

$work   = Join-Path $env:TEMP 'pgrestore'
Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory $work | Out-Null
& "$env:SystemRoot\System32\tar.exe" -xzf "$b\pg-$stamp.sql.gz" -C $work
$sql = (Get-ChildItem $work -Filter *.sql | Sort-Object Length -Desc | Select-Object -First 1).FullName

# pg_dumpall --clean emits two lines a fresh cluster cannot execute:
#   DROP ROLE IF EXISTS postgres;   -- cannot drop the role you are connected as
#   CREATE ROLE postgres;           -- already exists in a fresh cluster
Get-Content $sql | Where-Object {
  $_ -notmatch '^DROP ROLE IF EXISTS postgres;' -and $_ -notmatch '^CREATE ROLE postgres;'
} | Set-Content (Join-Path $work 'filtered.sql') -Encoding utf8

docker cp (Join-Path $work 'filtered.sql') postgres:/tmp/restore.sql
docker exec postgres psql -U postgres -v ON_ERROR_STOP=1 -q -f /tmp/restore.sql
```

**Why** `pg_dumpall --clean` is the whole cluster (all 6 DBs + all roles), which is why
`core_pgdata` is not restored. `ON_ERROR_STOP=1` turns any single failed statement into a hard,
immediate failure instead of a silently half-restored cluster. Load the dump **before** starting
work/apps, because n8n, content-factory and postiz connect to DBs and roles that only exist after it.
**Check**

```powershell
docker exec postgres psql -U postgres -tAc "select datname from pg_database where datistemplate=false order by 1"
# factory, n8n, postgres, postiz, twenty, umami  (+ template0/1 excluded)
docker exec postgres psql -U postgres -tAc "select rolname from pg_roles where rolname in ('n8n','factory','postiz','twenty','umami') order by 1"
```

> **Trap** the dump carries the role password **hashes**. `POSTGRES_PASSWORD` and the `DB_PASSWORD`
> values in your restored `.env` files must therefore be the same secrets the old install used, or
> every service fails auth after restore (fix: `ALTER ROLE <name> PASSWORD '...'`).
> The old superuser password wins over the container's `POSTGRES_PASSWORD` env, which only
> influences `initdb`.

### 5.3 pgvector image uid gotcha (conditional, but know it)

```powershell
# stop postgres before touching its volume
docker compose --project-directory C:\lab\compose\core stop postgres

# only if you restored a pre-2026-11 (alpine-era) core_pgdata tar, or postgres logs
# permission errors on /var/lib/postgresql/data:
docker run --rm -v core_pgdata:/d alpine:3.21 chown -R 999:999 /d

docker compose --project-directory C:\lab\compose\core up -d postgres
```

**Why** the old `postgres:17-alpine` image ran as uid 70; the pinned `pgvector/pgvector` image is
Debian and runs as **uid 999**. A volume restored from an alpine-era backup is owned by the wrong
uid and postgres refuses to start.
**Check** `docker logs postgres` contains no `data directory ... has wrong ownership` /
`could not change permissions` and ends with `database system is ready to accept connections`.

### 5.4 `REINDEX` after the musl → glibc swap

```powershell
docker exec postgres psql -U postgres -d factory -c "REINDEX DATABASE factory"
docker exec postgres psql -U postgres -d n8n     -c "REINDEX DATABASE n8n"
docker exec postgres psql -U postgres -d postiz  -c "REINDEX DATABASE postiz"
```

**Why** the dump came from a musl/libc cluster (alpine) and now lives on glibc (Debian). Text index
ordering rules differ, but `pg_database.datcollversion` is NULL for those DBs, so Postgres cannot
detect the change and will not reindex on its own. Skip this and text indexes can be corrupt in ways
only a query reveals.
**Check** all three print `REINDEX` and exit 0. (Do not run `REINDEX DATABASE CONCURRENTLY` — not
allowed.)

### 5.5 Prove the vector DB came back

```powershell
docker exec postgres psql -U postgres -d factory -tAc "select extversion from pg_extension where extname='vector'"   # 0.8.7
docker exec postgres psql -U postgres -d factory -c "\d rag_chunks"                                                  # vector(1024) + HNSW index
docker exec postgres psql -U postgres -d factory -tAc "select count(*) from rag_chunks"
```

**Why** pgvector **0.8.7** in the `factory` DB is what RAG depends on; a wrong image or a silently
skipped `CREATE EXTENSION` only shows up at query time.
**Check** `0.8.7`, plus a non-zero row count matching your records.

### 5.6 Host-directory tars (media, garage objects, temporal)

```powershell
# $b and $stamp are still set from Step 5
& "$env:SystemRoot\System32\tar.exe" -xzf "$b\dir-temporal-$stamp.tar.gz"          -C D:\lab-data
& "$env:SystemRoot\System32\tar.exe" -xzf "$b\dir-postiz-$stamp.tar.gz"            -C D:\lab-data\media
& "$env:SystemRoot\System32\tar.exe" -xzf "$b\dir-content-factory-$stamp.tar.gz"   -C D:\lab-data\media
& "$env:SystemRoot\System32\tar.exe" -xzf "$b\dir-comfyui-$stamp.tar.gz"           -C D:\lab-data\media
& "$env:SystemRoot\System32\tar.exe" -xzf "$b\dir-twenty-$stamp.tar.gz"            -C D:\lab-data\media
& "$env:SystemRoot\System32\tar.exe" -xzf "$b\dir-data-$stamp.tar.gz"              -C D:\lab-data\objects
& "$env:SystemRoot\System32\tar.exe" -xzf "$b\dir-meta-$stamp.tar.gz"              -C D:\lab-data\objects
& "$env:SystemRoot\System32\tar.exe" -xzf "$b\dir-changedetection-$stamp.tar.gz"   -C D:\lab-data
& "$env:SystemRoot\System32\tar.exe" -xzf "$b\dir-whisper-$stamp.tar.gz"           -C D:\lab-data
& "$env:SystemRoot\System32\tar.exe" -xzf "$b\dir-phoenix-$stamp.tar.gz"           -C D:\lab-data
& "$env:SystemRoot\System32\tar.exe" -xzf "$b\dir-open-webui-$stamp.tar.gz"        -C D:\lab-data
# optional leftovers from removed apps (Vane): dir-perplexica-$stamp.tar.gz
```

**Why** `-C` is the *parent* of the leaf folder inside each tar (`dir-<leaf>-<stamp>`), so these are
the only directories that reproduce `D:\lab-data\...` exactly: Temporal's sqlite DB, Postiz uploads,
generated media, Twenty's local storage, Garage's object metadata, changedetection's datastore,
whisper's model (see below), Phoenix's trace dir and open-webui's data dir.

**Whisper model** the model is covered since `dir-whisper-20261116-0012.tar.gz` (446.8 MB, verified to
contain `whisper/ggml-small.bin`); earlier dumps were empty. Rebuilding from an older backup means
placing the file yourself at `D:\lab-data\whisper\ggml-small.bin`: download
`https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin`, 487,601,967 bytes, sha256
`1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b`
(`Get-FileHash D:\lab-data\whisper\ggml-small.bin -Algorithm SHA256`).
**Check** `Test-Path D:\lab-data\temporal\temporal.db`, and after Step 6.1
`docker exec garage /garage status` reports the node healthy and `/garage bucket list` shows `apps`.

---

## Step 6 — Bring the stacks up, in order

Validate every stack first — the same gate `stack.ps1` applies:

```powershell
foreach ($d in 'core','work','heavy','apps\content-factory','apps\postiz','apps\twenty','apps\searxng',
               'apps\umami','apps\changedetection','apps\whisper','apps\phoenix','apps\open-webui') {
  docker compose --project-directory "C:\lab\compose\$d" config --quiet
  "== $d exit=$LASTEXITCODE"
}
```

**Why** `config --quiet` renders interpolation and catches YAML/interpolation errors before anything
restarts. `stack.ps1 up` also runs `scripts/lint.ps1` and refuses to start on an invariant violation.
**Check** twelve `exit=0` lines and no "variable is not set" warning.

### 6.1 core (always on)

```powershell
pwsh -File C:\lab\scripts\stack.ps1 up core
```

**Why** Caddy is the single front door; postgres/redis are the data layer every other stack needs;
`compose/core` is also what creates `core_edge` + `core_data` (`internal: true`).
**Check** 6 containers (`caddy postgres redis uptime-kuma vaultwarden garage`) and
`curl -sk --resolve lab.internal:443:127.0.0.1 https://lab.internal/` → `200`.

### 6.2 work (on demand)

```powershell
pwsh -File C:\lab\scripts\stack.ps1 up work

# then pull the 5 local models (tags must match config/litellm/config.yaml aliases)
docker exec ollama ollama pull qwen3.5:4b                    # alias local       (thinking model)
docker exec ollama ollama pull qwen3:4b-instruct-2507-q4_K_M # alias local-fast  (n8n / tool calls)
docker exec ollama ollama pull qwen2.5:0.5b                  # alias local-tiny
docker exec ollama ollama pull qwen2.5:3b-instruct
docker exec ollama ollama pull qwen3-embedding:0.6b          # alias embed       (RAG)
```

**Why** n8n (glue), LiteLLM (routing), Ollama (local models), browserless (renderer). Ollama and
LiteLLM are on `core_edge` only, so they can reach the internet (needed for pulls) but not the DB
network.
**Check** 4 containers; `docker exec ollama ollama list` shows all 5 tags;
`docker exec ollama nvidia-smi -L`; `curl -sk ... --resolve n8n.lab.internal` → `200`.
Blank `DEEPSEEK_API_KEY`/`GEMINI_API_KEY` is acceptable — only those aliases fail; `local*` works.

### 6.3 heavy (GPU, on demand)

```powershell
pwsh -File C:\lab\scripts\stack.ps1 up heavy
```

**Why** ComfyUI is the only GPU-heavy workload and never auto-starts, so it cannot steal VRAM from
desktop use or from Ollama.
**Check** 1 container up (comfyui declares no compose healthcheck); first boot takes ~1 min
(entrypoint upgrades ComfyUI to v0.3.77 + ComfyUI-GGUF); `docker exec comfyui nvidia-smi` shows the
GTX 1060; ComfyUI listens on `18188` (`expose`, never published).

### 6.4 apps (one project, ten tenant fragments; `stack.ps1 up <tenant>` scopes the services)

```powershell
# content-factory, whisper and open-webui are the only images any compose file builds
docker compose --project-directory C:\lab\compose\apps up -d --build content-factory
docker compose --project-directory C:\lab\compose\apps up -d --build whisper-asr
# open-webui is a local build too (ghcr layers never fetch here): ~24 min, 4.64 GB, upstream
# Dockerfile + v0.13.3 tarball. First boot initialises SQLite (~2 min).
docker compose --project-directory C:\lab\compose\apps up -d --build open-webui
foreach ($a in 'postiz','twenty','searxng','umami','changedetection','phoenix') {
  docker compose --project-directory "C:\lab\compose\apps\$a" up -d
}
```

**Why** the three `--build` stacks are driven directly: `--build` is required for the three in-repo
images (`content-factory:0.1.0`, `whisper-cpp:local`, `open-webui:local` — ghcr blob pulls are throttled
here), none of which is in a registry. Everything else can go through `stack.ps1 up <app>`, which also
runs the lint gate. Postiz needs `temporal` beside it (same compose file, `temporal:7233`).
**Check** `(docker ps -q | Measure-Object).Count` → **22**;
`docker ps --filter health=unhealthy -q` empty; `docker ps --format '{{.Names}} {{.Ports}}'` shows
ports on **caddy only**.

### 6.5 n8n workflows: prove live == repo

```powershell
pwsh -File C:\lab\scripts\n8n-sync.ps1
```

**Why** workflows are code: the committed JSON in `apps/verify/` is truth, the live DB is a cache.
The script re-imports from `git show HEAD:...`, publishes (n8n 2.x replaced the active toggle with
`n8n publish:workflow`, which also validates every node), restarts n8n, then diffs nodes/params/
connections/settings against Postgres.
**Check** `n8n workflows match the repo.` with 3 active rows (error-handler, rag-daily, verify-live)
each having a non-null `settings.errorWorkflow`.

---

## Step 7 — Post-up wiring

### 7.1 Caddy internal CA (optional, per client)

```powershell
docker cp caddy:/data/caddy/pki/authorities/local/root.crt D:\lab-data\exports\root.crt
```

**Why** CLI tools that call `https://*.lab.internal` need `NODE_EXTRA_CA_CERTS`/`--cacert` pointing at
this file (the Kuma scripts and `verify-live.ps1` do). **Do not install it on phones** — see Step 9.
**Check** the file exists and matches the CA Caddy is currently serving.

### 7.2 Uptime Kuma monitors — 10 by script, **5 by hand**

Log in at `https://kuma.lab.internal` with the credentials in `D:\lab-data\exports\kuma-admin.txt`
(if `core_kumadata` was not restored, Kuma asks you to create the admin account first — then re-save
that file, and point `KUMA_USER`/`KUMA_PASS` at the new credentials).

If `core_kumadata` was restored (Step 5.1), all 15 monitors and the `telegram` channel already exist
as of the backup — verify them and skip to 7.3. On a fresh Kuma, the order is channel first,
then monitors:

```powershell
# channel FIRST (kuma-monitors.cjs needs it to exist)
$env:KUMA_URL='https://kuma.lab.internal'
$env:KUMA_USER='<from exports\kuma-admin.txt>'
$env:KUMA_PASS='<from exports\kuma-admin.txt>'
$env:TG_TOKEN=(Get-Content D:\lab-data\exports\telegram-bot.txt -Raw).Trim()
$env:NODE_EXTRA_CA_CERTS='D:\lab-data\exports\root.crt'
cd C:\lab\scripts
node kuma-alert.cjs
```

**Why** the script is idempotent and updates the existing channel **by name** — never create a
second `telegram` channel, Kuma does not enforce unique names and duplicates fire every alert twice.

`node C:\lab\scripts\kuma-monitors.cjs` creates the 10 monitors it knows (`ollama`, `garage`,
`comfyui-health`, `twenty`, `searxng`, `open-webui`, `umami`, `changedetection`, `whisper`, `phoenix`)
and removes the permanently-false-DOWN ones (`browserless`, `temporal`, `comfyui`, `vane`).
**The other 5 must be recreated by hand in the Kuma UI** — HTTP(s) monitors, 60 s interval, retries 0,
timeout 48 s, accepted `200-299`, **Notifications = `telegram`**, using the container names below
(Kuma cannot resolve `*.lab.internal`; that DNS only exists on the Windows host):

| Monitor name | Type | URL |
|---|---|---|
| `n8n` | HTTP(s) | `http://n8n:5678` |
| `vaultwarden` | HTTP(s) | `http://vaultwarden:80` |
| `litellm` | HTTP(s) | `http://litellm:4000/health/liveliness` |
| `factory` | HTTP(s) | `http://content-factory:8000/health` |
| `postiz` | HTTP(s) | `http://postiz:5000` |

```powershell
node C:\lab\scripts\kuma-monitors.cjs     # adds its 10; prints beats
```

**Why the split** monitor definitions live in Kuma's sqlite volume, not in the repo; only the 10 that
the script knows are reproducible from code. `browserless` and `temporal` are deliberately **not**
monitored (isolated networks ⇒ permanent false DOWN); `comfyui-health` probes the app because ComfyUI
is on `core_gpu`; `open-webui` is UP since it became a local build (2026-11-16).
**Check** `node kuma-monitors.cjs` ends with `all monitored services up` (all 15 beats UP,
`open-webui` included); the UI shows **15** monitors, all linked to `telegram`. Cross-check with
`docs/VERIFICATION.md` ("Live monitor list").

### 7.3 Scheduled tasks (all via `conhost.exe --headless`)

Run in an elevated shell. These are the three tasks this build had — note the actions:

```powershell
# lab-backup: nightly 03:00, catches up if the host slept, wakes the host, ignores battery limits
$act = New-ScheduledTaskAction -Execute 'C:\Windows\System32\conhost.exe' `
  -Argument '--headless powershell -NoProfile -ExecutionPolicy Bypass -File C:\lab\scripts\backup.ps1'
$trg = New-ScheduledTaskTrigger -Daily -At 03:00
$set = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 72)
Register-ScheduledTask -TaskName 'lab-backup' -Action $act -Trigger $trg -Settings $set

# lab-dns: lab.internal authoritative DNS, refreshed every minute for the life of the session
$dnsAct = New-ScheduledTaskAction -Execute 'C:\Windows\System32\conhost.exe' `
  -Argument '--headless "C:\Program Files\nodejs\node.exe" "C:\lab\scripts\lab-dns.js"'
$dnsTrg = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1)
$dnsSet = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName 'lab-dns' -Action $dnsAct -Trigger $dnsTrg -Settings $dnsSet

# lab-kuma-watchdog: every 5 min; Kuma cannot alert about its own death
$pw = (Get-Command pwsh).Source
$wAct = New-ScheduledTaskAction -Execute 'C:\Windows\System32\conhost.exe' `
  -Argument ('--headless "{0}" -NoProfile -File C:\lab\scripts\kuma-watchdog.ps1' -f $pw)
$wTrg = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)
$wSet = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 72)
Register-ScheduledTask -TaskName 'lab-kuma-watchdog' -Action $wAct -Trigger $wTrg -Settings $wSet
```

**Why** `conhost.exe --headless` is the only way to run a console tool without a visible window on
this desktop: `-WindowStyle Hidden` still flashes because Windows Terminal owns the console, and
`S4U` logon (true session 0) needs admin. All three run as the interactive user, so **they only run
while that user is logged on** — that is existing behaviour, not a bug to fix here.
**Check**

```powershell
Get-ScheduledTask lab-backup,lab-dns,lab-kuma-watchdog | Select-Object TaskName,State   # Ready/Running
Get-Content C:\lab\scripts\lab-dns.log -Tail 3                                          # recent queries
```

Then run the backup once by hand and let the watchdog check it:

```powershell
pwsh -File C:\lab\scripts\backup.ps1        # writes pg-*.sql.gz + vol-*/dir-* tars
pwsh -File C:\lab\scripts\kuma-watchdog.ps1 # "kuma healthy", no Telegram message
```

### 7.4 Tailscale firewall rules (admin)

```powershell
# elevated PowerShell:
pwsh -File C:\lab\scripts\tailnet-firewall.ps1
```

**Why** tailnet devices may reach exactly two things: DNS (UDP/53) and Caddy (TCP/443), source
restricted to `100.64.0.0/10`, Private profile. Never `-Protocol Any`: that would also open SMB
445/139/135. The script is idempotent and removes the old any-port rule.
**Check** `Get-NetFirewallRule -DisplayName 'lab-tailnet-*'` shows `lab-tailnet-dns` and
`lab-tailnet-https` enabled.

### 7.5 DNS: host resolver + Tailscale split DNS

```powershell
# the server: scheduled task lab-dns (Step 7.3) binds 100.83.176.115:53
Get-NetUDPEndpoint -LocalPort 53 | Select-Object LocalAddress,OwningProcess
```

**Why not in Docker** Docker Desktop on this host cannot publish UDP on the Tailscale IP and Docker's
ICS DNS already holds `0.0.0.0:53`; so `scripts/lab-dns.js` runs on the host under the task, needs no
dependencies, answers only `*.lab.internal` (A → `100.83.176.115`) and REFUSES everything else.
**Tailscale admin console (cannot be done from the repo)** — add a nameserver `100.83.176.115`
restricted to `lab.internal`, and set the search domain to `lab.internal`.
**Check**

```powershell
tailscale dns status                         # lab.internal -> 100.83.176.115
Resolve-DnsName anything.lab.internal        # 100.83.176.115
```

### 7.6 Optional host hardening already present on this build

```powershell
# elevated:
pwsh -File C:\lab\scripts\rdp-lockdown.ps1 -Mode TailnetOnly
pwsh -File C:\lab\scripts\windows-rdp-harden.ps1
```

**Why** RDP is enabled for daily use; scoping it to the tailnet (`100.64.0.0/10`) is what keeps it
off the LAN/internet. Not required for the lab to function.

---

## Step 8 — Verify

Run `docs/VERIFICATION.md` **in order** — invariants first, then stack/routing, content factory,
monitoring, data/backups, RAG, post-publish, multi-device. Do not pick rows; the order is the test.

The three gates that decide whether this rebuild is done:

```powershell
pwsh -File C:\lab\scripts\lint.ps1              # -> "lint: clean (12 compose files, 13 Caddy sites)"
pwsh -File C:\lab\scripts\restore-drill.ps1     # -> "RESTORE DRILL PASSED", counts equal live
docker ps -q | Measure-Object                   # -> Count = 22
```

**Why** `lint.ps1` encodes the invariants (only Caddy publishes, `cap_drop: [ALL]` +
`no-new-privileges`, allowlisted `cap_add`, pinned digests, network isolation, Caddyfile ↔ hosts
parity, no tracked secrets); `restore-drill.ps1` proves the backup you are about to rely on actually
restores into a throwaway `pg-drill` container and matches live row counts.
**Check** the three outputs above, then `docs/VERIFICATION.md` all green apart from its USER block.

---

## Step 9 — Known traps

| # | Trap | What happens | Fix |
|---|---|---|---|
| 1 | **pgdata uid 999** | volume restored from the alpine era is owned by uid 70; postgres dies with permission errors | `docker run --rm -v core_pgdata:/d alpine:3.21 chown -R 999:999 /d` |
| 2 | **No `REINDEX` after musl→glibc** | `datcollversion` is NULL on `factory`/`n8n`/`postiz`, so Postgres cannot detect the collation change; text indexes stay inconsistent | `REINDEX DATABASE` on those three (Step 5.4) |
| 3 | **Internal CA on devices** | the Caddy local CA has no Name Constraints, so enrolling it grants machine-wide HTTPS interception, and its private key lives in `core_caddy_data` | accept the browser warning on phones, or use `tailscale cert`. Only CLI tools get `NODE_EXTRA_CA_CERTS` |
| 4 | **Caddy `admin off`** | no admin API, so `caddy reload` is impossible; a Caddyfile/auth.caddyfile change does nothing until the process is restarted | `docker restart caddy` (never edit the config and assume it applied) |
| 5 | **n8n 2.x** | activate/inactivate is gone (publish/unpublish), and only one process may hold the task-broker port 5679, so CLI runs inside the container collide with the live instance | `docker exec n8n n8n publish:workflow --id=<id>`; for CLI runs add `-e N8N_RUNNERS_BROKER_PORT=5699` |
| 6 | **WARP connected** | `tailscaled` cannot reach control plane over IPv6 (WSAEACCES), daemon shows "logged out", tailnet ingress vanishes | keep WARP disconnected; `warp-cli disconnect` then restart the service |
| 7 | **Hand-made `core_data`** | is not `internal: true` and has no compose labels — DB network becomes reachable and compose may refuse the stack | let `compose/core` create `core_edge`/`core_data`; only `core_gpu`/`core_render` are created by hand |
| 8 | **Missing secret file** | Docker silently creates a *directory* at the bind-mount path; Caddy `import auth.caddyfile` / Garage `-v garage.toml:ro` then crash-loop | restore all 11 gitignored secrets — 8 `.env` + `auth.caddyfile` + `garage.toml` + the generated searxng settings — **before** the first `up` (Step 2.2) |
| 9 | **Bare `lab.internal` hosts entry** | the pre-2026-11-15 `hosts-admin.ps1` compared substrings, so `lab.internal` looked present and the stale `ask.lab.internal` was never removed | fixed 2026-11-15: the script matches exactly and prunes stale names; the live file has all 13 entries (2026-11-16) — re-run elevated only when a vhost name changes |
| 10 | **Tailscale IP is literal** | `compose/core` publishes `100.83.176.115:443` and `lab-dns.js` defaults to that IP | a new tailnet IP means editing both before Step 6 |
| 11 | **Restored dump carries role passwords** | container `POSTGRES_PASSWORD` only matters at `initdb`; the dump's hashes win | keep the restored `.env` secrets identical, or `ALTER ROLE` afterwards |
| 12 | **Tenant dirs are fragments** | files under `apps/` are pulled into the `apps` project by `include`; running `docker compose --project-directory ...\apps\<tenant> up` starts a **second** project and collides on `container_name` | use `stack.ps1 up <tenant>` or `--project-directory ...\apps up -d <service>`; never add `name:` to a fragment (volume rename) |
| 13 | **Docker VHD is not backed up** | volumes live in `docker_data.vhdx` on `C:`; only the `vol-*` tars are restorable | the tars + `pg_dumpall` are the restore path, and they are on the same disk |
| 14 | **Offsite does not exist** | one disk failure loses everything; RPO 24 h | do not claim otherwise; offsite USB/restic is user-owned and not built |
| 15 | **`core_data` has no internet** | containers only on `data` cannot pull models/updates | that is the design: pull through `core_edge` (ollama/litellm are on `edge`) |

---

## Appendix — what the repo cannot tell you

Recorded here because a rebuild needs it and git/backups do not contain it:

1. **Repo URL** — `C:\lab` has no configured git remote. A rebuild means copying the directory or
   adding a private remote first.
2. **Model download sources** — filenames are known (Step 4.1) and the Ollama tags are pinned in
   `config/litellm/config.yaml`, but the Civitai/Hugging Face URLs for the four ComfyUI weight files
   are not in the repo. Model weights are not in the backups.
3. **Account credentials** — `D:\lab-data\exports\{app-basic-auth,vault-account,kuma-admin,postiz-admin}.txt`
   and the Telegram bot token/chat id are plain files, not secrets in git. Losing them means
   regenerating: `docker exec caddy caddy hash-password --plaintext '<pass>'` for the basic-auth
   users, Kuma admin reset, Postiz admin re-create.
4. **Tailscale console state** — split DNS nameserver, search domain, ACLs (`tcp:3389` only to
   `tag:win`) and device approval live in the Tailscale admin console, not in this repo.
5. **Scheduled-task XML exports** — `/lab-*.xml` is gitignored, so the task definitions were
   reconstructed from the live host (Step 7.3) rather than restored from a file.
