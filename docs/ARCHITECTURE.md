# Architecture — general-purpose self-hosted platform

Windows 11 Pro · i7-8700K · 32 GB · GTX 1060 6 GB · 1 TB SATA SSD
Shared with daily desktop use. Docker is a guest, capped at 20 GB / 10 vCPU.

Paths: repo `C:\lab` · data `D:\lab-data` (`models` `media` `objects` `backups` `exports` `reports`).

Not a content-factory server. A shared platform where any app — business tool,
personal project, AI app, content factory — is one tenant.

## Layers

```
Tailscale (100.83.176.115) ──┐
LAN ──────────────────────────┴─▶ Caddy  127.0.0.1:443  (tls internal, *.lab.internal)
                                      │ edge
   ┌──────────┬──────────┬───────────┼────────────┬──────────┐
  n8n      LiteLLM    <tenant app>  Uptime Kuma  Vaultwarden
   └──────────┴──────────┴───────────┴────────────┘
                      │ data (internal: true)
              Postgres · Redis
                      │
        GPU lane: Ollama XOR ComfyUI (never both)
```

Current fleet: **22 containers in 12 stacks** (`core`, `work`, `heavy`, and 9 app compose dirs,
`open-webui` included). See `README.md` for the service/URL table.

## Modes — the core mechanism for a shared PC

| Mode | Profile | Contents | RAM |
|---|---|---|---|
| core | always | Caddy, Postgres, Redis, Uptime Kuma, Vaultwarden, Garage | ~0.4 GB actual |
| work | on demand | n8n, LiteLLM, Ollama, browserless | +3 GB |
| heavy | on demand, GPU | ComfyUI | +3–8 GB |

Four compose projects — `core`, `work`, `heavy`, and `apps` (ten tenant files included into it) — driven by `scripts/stack.ps1`: `status` (default: every stack, grouped
by compose project, + RAM per container), `audit` (repo vs Docker drift: missing services, orphan
containers, unhealthy, foreign projects), or `up|down|restart|logs|pull` with `all`, `core`, `work`,
`heavy`, or an app name (`twenty` resolves to `apps/twenty`).

Start policy is uniform: every service is `restart: unless-stopped`, so whatever is running comes back
when Docker restarts, and only `core` is also started at login. `work` and `heavy` hold the GPU and
~8 GB of RAM, so start them on demand (`stack.ps1 up work`) instead of leaving them up 24/7.

## Routing

13 Caddy sites: 11 in `config/caddy/Caddyfile`, plus `comfy` and `llm` in the gitignored
`config/caddy/auth.caddyfile` (they carry bcrypt hashes). All 13 are live (`chat` is served by the
locally built `open-webui:local`).

| Site | Upstream |
|---|---|
| `lab.internal` | static `config/caddy/index.html` |
| `kuma` | `uptime-kuma:3001` |
| `vault` | `vaultwarden:80` (`/admin` basic-auth) |
| `llm` | `litellm:4000` (basic-auth) |
| `n8n` | `n8n:5678` |
| `comfy` | `comfyui:18188` (basic-auth) |
| `factory` | `content-factory:8000` |
| `postiz` | `postiz:5000` |
| `twenty` | `twenty:3000` |
| `search` | `searxng:8080` |
| `stats` | `umami:3000` |
| `watch` | `changedetection:5000` |
| `chat` | `open-webui:8080` (local build, `open-webui:local`) |

Expected status codes per site: `docs/VERIFICATION.md`; the human-facing list is `README.md`.

Deliberately internal-only, no vhost: `whisper-asr:9000` and `phoenix:6006`.

- Only Caddy publishes ports: `127.0.0.1:80`, `127.0.0.1:443`, `100.83.176.115:443` (Tailscale).
- TLS: Caddy `tls internal`; root CA exported to `D:\lab-data\exports\root.crt`; leaves are ~12 h and
  renewed automatically. `admin off` — a Caddyfile/auth change needs `docker restart caddy`.
- Hostnames: `scripts/hosts-admin.ps1` (13 names, admin) writes the Windows hosts file; it matches
  exactly, adds the bare `lab.internal` and drops stale names (the live file now has all 13 exact
  entries, including `127.0.0.1 lab.internal`, and no `ask.lab.internal`).
  `curl --resolve` and the tailnet DNS server work anyway.

## Networks

| Network | Created by | Members | Internet |
|---|---|---|---|
| `core_edge` | `compose/core` (first `up`) | 16 front-door containers (caddy, kuma, vaultwarden, litellm, ollama, n8n, postiz, twenty/x2, searxng, umami, changedetection, whisper-asr, phoenix, garage, content-factory) | yes |
| `core_data` | `compose/core` (first `up`) | postgres, redis, n8n, content-factory, postiz, temporal, umami, twenty/x2 | **no** (`internal: true`) |
| `core_gpu` | hand (`docker network create`) | comfyui, content-factory, caddy | yes (not internal) |
| `core_render` | hand (`docker network create`) | browserless, content-factory **only** | yes (not internal) |

`core_gpu` keeps the stale ai-dock base off n8n/postgres. `core_render` keeps a scraped page from
resolving vaultwarden/n8n/postgres; putting browserless back on `core_edge` re-opens SSRF from any
rendered page. Neither is `internal: true` (`docker network inspect` reports `Internal=false` on both,
measured 2026-11-16), so both keep NAT egress; n8n/postgres stay unreachable only because they are not
members of those networks — name isolation, not a network block. Neither is created by the repo —
`docs/RUNBOOK.md` Step 3 creates them by hand.

## Tenant model

Every app, regardless of purpose, gets:

```
compose/apps/<name>/compose.yaml   own file, own .env, own volume
DB      database <name>, role <name>, no cross-grants
Host    <name>.lab.internal via Caddy
Net     edge + data, expose only, never ports:
```

Template: `compose/apps/_template/`. One Postgres container serves all tenants. A new service adds a
Caddy block, a name in `hosts-admin.ps1`, a monitor in `kuma-monitors.cjs`, and its data dir in
`backup.ps1`. `scripts/lint.ps1` enforces the Caddyfile ↔ hosts list parity.

## Storage split

| Data | Where | Why |
|---|---|---|
| Postgres, Redis, n8n volumes | Docker VHD on C: (`docker_data.vhdx`, 64 GB cap) | Random IO must stay on native ext4 |
| Model weights, ComfyUI/Twenty/Postiz output | bind `D:\lab-data\models`, `\media` | Sequential reads only, tolerates drvfs |
| Object storage (`objects\data`, `objects\meta`) | bind `D:\lab-data\objects` | 186.3 GiB Garage capacity |
| Backups | bind `D:\lab-data\backups` | Grows forever, must not sit on C: |

Host dirs in use: `D:\lab-data\media\{content-factory,comfyui,postiz,twenty}`,
`D:\lab-data\{temporal,changedetection,whisper,phoenix,open-webui}`,
`D:\lab-data\searxng` (generated settings file), `D:\lab-data\{backups,exports,reports}`,
`D:\lab-data\models\{comfyui,ollama}`. Umami has no host dir (Postgres only).
`D:\lab-data\perplexica` is the leftover Vane data (app removed 2026-11-15; still in the backup list
until the user deletes it).

C: free ~131 GB · D: free ~512 GB (measured 2026-11-16) · both on the **same** SATA SSD, so this is
capacity separation, not redundancy.

## Postgres, pgvector and RAG data

Postgres 17 on the **pgvector image** (`pgvector/pgvector@sha256:b513c485…`, pinned), one container,
one DB+role per tenant: `postgres`, `n8n`, `factory`, `postiz`, `twenty`, `umami` (the last two via
`scripts/new-tenant.ps1`).

- **uid gotcha**: that image is Debian (uid 999); the old `postgres:17-alpine` was uid 70. A volume
  restored/recreated from an alpine-era backup needs
  `docker run --rm -v core_pgdata:/d alpine:3.21 chown -R 999:999 /d` before postgres starts.
- After the musl->glibc swap run a one-time `REINDEX DATABASE` on `factory`, `n8n`, `postiz`
  (`datcollversion` is NULL, so postgres cannot detect the collation change).
- Vector store: pgvector **0.8.7** in the `factory` DB. Schema is reproducible from
  `config/postgres/rag.sql` (`rag_chunks` with `embedding vector(1024)`, HNSW cosine index, grants for
  role `factory`, no UPDATE so re-ingest is delete+insert). Verified end to end: LiteLLM model `embed`
  (qwen3-embedding:0.6b) -> insert -> nearest-neighbour query returned the correct chunk (cosine 0.73).
- SearXNG secret: `config/searxng/settings.yml` is a TEMPLATE with `server.secret_key: "ultrasecretkey"`.
  The live file is generated on the host at `D:\lab-data\searxng\settings.yml` with the real
  `SEARXNG_SECRET`, mounted writable over `/etc/searxng/settings.yml`, gitignored and ACL-locked.
  Never commit or print it; regenerate + `docker restart searxng` after editing the template.
- Phoenix persistence gap: `/data` is bind-mounted from `D:\lab-data\phoenix` but Phoenix 21 works in
  `/phoenix` (image working dir), so traces are container-local and lost on recreate. Accepted: traces
  are diagnostic, not backup material.
- LiteLLM tracing: `litellm_settings.callbacks: ["otel"]` in `config/litellm/config.yaml` +
  `OTEL_EXPORTER_OTLP_ENDPOINT: http://phoenix:6006` in `compose/work` — port **6006**, not 4318
  (Phoenix 21 has no 4318 listener; LiteLLM appends `/v1/traces`). `PHOENIX_ENABLE_AUTH: "false"` is
  deliberate: with auth on it answers 401 and LiteLLM silently stops exporting.

## Object storage

Garage v2.5.0 single node. S3 API at `garage:3900`, region `garage`, bucket `apps`, key `app-key`.
Capacity 186.3 GiB (layout v2), data on `D:\lab-data\objects`. Key/secret:
`docker exec garage /garage key info --show-secret app-key`. No application uses S3 yet; S3
write/read/delete is proven by `scripts/s3-selftest.py`.

## Heavy stack

ComfyUI (ai-dock base) upgraded at container start to v0.3.77 + ComfyUI-GGUF node. Port 18188
(`expose`, never published; `/opt/ComfyUI`, not `/workspace/ComfyUI`).
Engines: SDXL Lightning (36-56 s) and Z-Image Turbo 6B Q4_K_M (~3 min, much higher quality).
Encoder qwen_3_4b (7.5 GB) is CPU-offloaded on 6 GB VRAM; that is the speed cost.
Checkpoint: RealVisXL V5.0 Lightning fp16 (SDXL, openrail++), 5 steps, dpmpp_sde+sgm_uniform, cfg 1.5.
Measured 768x768: 38 s warm, 93 s cold. Models mount at `/opt/ComfyUI/models`.

## Local models (Ollama 0.40.16, CUDA compute 6.1 kept)

| LiteLLM alias | Ollama tag | Size | VRAM | Use |
|---|---|---|---|---|
| `local` | `qwen3.5:4b` | 3.1 GB | ~4.8 GB | Best quality. **Thinking model** — needs large `max_tokens` or content comes back empty |
| `local-fast` | `qwen3:4b-instruct-2507-q4_K_M` | 2.5 GB | ~4.3 GB | No hidden reasoning, native tool calls (~25 tok/s). Use for n8n |
| `local-tiny` | `qwen2.5:0.5b` | 400 MB | <1 GB | Smoke tests, routing, classification |

Also installed: `qwen2.5:3b-instruct` and `qwen3-embedding:0.6b` (alias `embed`).
Rules: one model loaded at a time (`OLLAMA_MAX_LOADED_MODELS=1`), 5 min keep-alive,
context 4096. Tool calling verified on `local-fast`.

## GPU policy

GTX 1060, ~5 GB usable after desktop. CC 6.1 — supported by Ollama, dropped from
CUDA 13 offline compilation; 580 LTS driver carries it to ~2028. Pin image tags.

- Ollama: 3B–7B Q4, ctx ≤4096, `NUM_PARALLEL=1`, `KEEP_ALIVE=5m`.
- ComfyUI: on demand, `--lowvram`, SD1.5/SDXL only. Flux not viable.
- One GPU workload at a time. n8n queues jobs.
- Pascal has no fp8/bf16/INT4: Z-Image runs via GGUF with the encoder CPU-offloaded (~3 min/image).
  Use `sdxl` to iterate, `zimage` for finals.

## Monitoring and alerting

Uptime Kuma (`louislam/uptime-kuma:1.23.17-alpine`) with **15 monitors**, all linked to the single
`telegram` notification channel (isDefault). Monitors use INTERNAL container names — the Kuma
container cannot resolve `*.lab.internal` (that DNS lives on the Windows host).

| Managed by `scripts/kuma-monitors.cjs` (10) | By hand in the UI (5) |
|---|---|
| ollama, garage, comfyui-health, twenty, searxng, open-webui, umami, changedetection, whisper, phoenix | n8n, vaultwarden, litellm, factory, postiz |

- `comfyui-health` probes `http://content-factory:8000/health/comfy`, not ComfyUI directly: ComfyUI is
  on `core_gpu` and only the app may reach it. A 503 there means ComfyUI is down.
- Not monitored on purpose: `browserless` (isolated `core_render`, no DNS from Kuma) and `temporal`
  (internal to the Postiz stack) — a monitor there would be a permanent false DOWN. Renderer health
  is covered by `/verify` and the rag-daily workflow.
- All 15 monitors, `open-webui` included, are UP since the local build (2026-11-16); it was the only
  one DOWN by design before that.
- Compose healthchecks: **8 of the 22** containers declare one (`postgres`, `redis`, `uptime-kuma`,
  `vaultwarden`, `content-factory`, `whisper-asr`, `twenty`, `open-webui`). The other 14 (`caddy`,
  `n8n`, `comfyui`, `litellm`, `ollama`, `postiz`, `temporal`, `browserless`, `garage`, `searxng`,
  `umami`, `changedetection`, `phoenix`, `twenty-worker`) have none, so
  `docker ps --filter health=unhealthy` is silent about them — Kuma, the edge watchdog and the backup
  branch are the real coverage.
- `scripts/kuma-alert.cjs` creates/updates the channel in place, by name (node,
  `KUMA_URL`/`KUMA_USER`/`KUMA_PASS`/`TG_TOKEN`, `NODE_EXTRA_CA_CERTS`). Never add a second channel:
  Kuma does not enforce unique names and duplicates fire every alert twice.

**Self-watchdog** — scheduled task `lab-kuma-watchdog` every 5 min runs `scripts/kuma-watchdog.ps1`,
which covers three things Kuma cannot see, one Telegram message per episode + one on recovery:

| Branch | Watches | State file |
|---|---|---|
| kuma | Kuma answers < 500 at `https://kuma.lab.internal` | `kuma-watchdog.state` |
| backup | newest `pg-*.sql.gz` >26 h old, <1 KB, or `lab-backup` `LastTaskResult` failure | `kuma-watchdog.backup.state` |
| edge | probes all 13 live vhosts through Caddy (`curl --resolve …:127.0.0.1`), so a Caddy/TLS/vhost outage alerts instead of hiding behind "Kuma down" | `kuma-watchdog.edge.state` |

Remaining gap: if the Windows host itself dies,
nothing alerts — that needs offsite, which does not exist yet.

## Backups (local only, chosen)

Nightly task `lab-backup` at 03:00 writes to `D:\lab-data\backups\staging`:
`StartWhenAvailable` + `WakeToRun`, battery conditions off, `MultipleInstances IgnoreNew`, so a
sleeping host still runs it late. Last verified run: 2026-11-15 20:45 (dump 376,284 bytes,
`LastTaskResult 0`).

- `pg_dumpall --clean` (all DBs + roles) -> `pg-<stamp>.sql.gz`; the dump is the restore path.
- `vol-<name>-<stamp>.tar.gz` for every `(core|work|heavy)_*` volume except `caddy_config` and
  `pgdata` (a live Postgres data dir tars inconsistently).
- `dir-<leaf>-<stamp>.tar.gz` for host dirs: `temporal`, `media\postiz`, `objects\data`, `objects\meta`,
  `media\content-factory`, `media\comfyui`, `changedetection`, `whisper`, `phoenix`, `perplexica`,
  `open-webui`, `media\twenty`. The model is covered since `dir-whisper-20261116-0012.tar.gz`
  (446.8 MB, verified to contain `whisper/ggml-small.bin`); earlier dumps were empty.
  `D:\lab-data\whisper\ggml-small.bin` (487,601,967 B, sha256
  `1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b`) is a download from
  `https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin`.
- Pruned after 7 days (`backup.ps1 -KeepDays`). Manual run: `scripts/backup.ps1`.

| Layer | Target | Frequency | Status |
|---|---|---|---|
| `pg_dumpall` + volume/host tars | `D:\lab-data\backups\staging` | nightly 03:00 | **working** |
| restic repo (encrypted) | external USB 2 TB | nightly | not built |
| rotated copy | second USB, off-site | weekly | not built |
| restore test | fresh pgvector container + last dump | quarterly | **PASSED 2026-11-15** on the 20:45 dump: 6 DBs, vector 0.8.7, 50 chunks / 1 source / 3 workflows, all equal live. Re-run after every schema change |

Restore drill: `scripts/restore-drill.ps1` loads the newest dump into a throwaway `pgvector` container,
filters the two superuser lines (`DROP ROLE IF EXISTS postgres;` / `CREATE ROLE postgres;`, both
impossible in a fresh cluster), restores with `ON_ERROR_STOP`, and compares DB list +
`rag_chunks`/`rag_sources`/`workflow_entity` counts with live.

Same physical disk as the data, so this survives corruption and mistakes, **not** disk
failure or theft. RPO 24 h · RTO 2–4 h. Offsite restic/USB is user-owned and not done.

## Scheduled tasks

All three run through `conhost.exe --headless` so no console window ever appears on the desktop
(`-WindowStyle Hidden` is not enough — Windows Terminal owns the console and still flashes; `S4U`
logon needs admin). They run as the interactive user, so they only run while that user is logged on.

| Task | Every | Action |
|---|---|---|
| `lab-backup` | daily 03:00 | `conhost.exe --headless powershell -NoProfile -ExecutionPolicy Bypass -File C:\lab\scripts\backup.ps1` |
| `lab-dns` | 1 min repetition | `conhost.exe --headless "C:\Program Files\nodejs\node.exe" "C:\lab\scripts\lab-dns.js"` (log `scripts\lab-dns.log`) |
| `lab-kuma-watchdog` | 5 min repetition | `conhost.exe --headless "<pwsh>" -NoProfile -File C:\lab\scripts\kuma-watchdog.ps1` |

## Access

- **Tailscale split DNS**: `*.lab.internal` is served by `scripts/lab-dns.js` on the host (no deps,
  UDP 53 on `100.83.176.115`, A records for the zone, REFUSED for everything else, hardened against
  malformed packets). Not in Docker: Docker Desktop here cannot publish UDP on the Tailscale IP and
  Docker's ICS DNS holds `0.0.0.0:53`. Tailscale console points the `lab.internal` nameserver at that
  IP and sets the search domain; verified with `tailscale dns status` and `Resolve-DnsName`.
- **Firewall** (`scripts/tailnet-firewall.ps1`, task-created rules, Private profile, remote
  `100.64.0.0/10`): `lab-tailnet-dns` UDP/53 and `lab-tailnet-https` TCP/443 only. Never
  `-Protocol Any` (would open SMB 445/139).
- **RDP**: enabled for daily use, scoped to the tailnet only — rules remote `100.64.0.0/10`,
  `fDenyTSConnections=0` (applied 2026-11-15 by `rdp-lockdown.ps1 -Mode TailnetOnly`). No port
  forwarding, so not internet-reachable.
- **Cloudflare WARP must stay off on this host**: connected, tailscaled's control dial over IPv6
  fails WSAEACCES and the daemon never syncs ("You are logged out", BackendState NoState).
  `warp-cli disconnect` + service restart fixes it instantly.
- **Devices**: do NOT install `D:\lab-data\exports\root.crt` on phones (see README).

## content-factory API

`apps/content-factory` (FastAPI, image `content-factory:0.1.0`, `expose: 8000`). Endpoint list lives
in `README.md`; the semantics that matter:

- Auth: `x-api-key` header or the `cf_token` cookie (Secure, httpOnly) if set out of band. `?token=`
  was removed (2026-11-15): it wrote the token into Caddy/uvicorn logs and browser history. Blank
  `API_TOKEN` makes the container refuse to start (`RuntimeError: API_TOKEN must be set`), so auth can
  never silently disable. Everything except `/health` and `/health/comfy` requires it.
- `/ingest` refuses internal targets: literal host rules (`*.internal`, bare names, private/loopback
  IPs) plus a resolved-address check, so `vaultwarden.` (trailing dot) and `127.0.0.1.nip.io` are both
  refused. Redirect chains are validated hop by hop before rendering (`resolve_final_url`), so a 302
  from a public site into the lab is rejected; the final URL is what gets stored/returned.
  Residual: a JS/meta-refresh redirect inside Chromium is still not inspected — acceptable because the
  endpoint requires `API_TOKEN`.
- Silent clamps: `limit` 200..4000 (default 1200), `k` 1..20 (default 5), cosine floor `RAG_MIN_SIM`
  0.55. Pages over 500 chunks -> `413`; `embedding` count is asserted against chunk count (`502`
  instead of storing a prefix). `POST /rag/ask` is single-flight: a second caller gets `429`.
- `POST /verify {url,expect}` always returns 200 with an `ok` flag (n8n branches on data): redirect-
  validated status probe + rendered-DOM assert. `POST /screenshot` uses the same internal-target guards.
  n8n is deliberately NOT on `core_render`: the `verify-live` workflow (id `vIsSWirr6zZe0s8d`, active)
  exposes `POST https://n8n.lab.internal/webhook/verify` (`x-verify-key`, body `{url,expect}`), calls
  `/verify` over Caddy with `API_TOKEN`, returns `{ok,url,title,bytes}` / 500 + reason, and Telegrams the
  failure. `scripts/verify-live.ps1 -Url <public> -Expect "<text>"` is the same check from the CLI.
  Public URLs only: `*.lab.internal` uses the internal CA that Chromium does not trust.
- Status values are constrained to `pending|approved|rejected` by DB CHECK constraints; `/review` is
  an HTML approval UI that escapes draft bodies.
- Scheduled crawl: n8n workflow `rag-daily` (id `VXsUQNzrQdCqbXqC`, active) daily 04:00 calls
  `POST http://content-factory:8000/rag/ingest-due` with `x-api-key: $CF_API_TOKEN`, summarises in a
  Code node and Telegrams **only when a source failed**. `ingest-due` clamps the limit to 1..50 and a
  failed source does not advance `last_ingested`, so it is retried. Manual run:
  `docker exec -e N8N_RUNNERS_BROKER_PORT=5699 n8n n8n execute --id=VXsUQNzrQdCqbXqC` (the port
  override keeps the CLI's task broker off 5679, which the live instance holds).
- Accepted residual: scraped text can try prompt injection against `/rag/ask`; answers are text-only
  with no tools and the system prompt declares the context untrusted, so the impact is a misleading
  answer, not action.

## Gotchas learned the hard way

- PowerShell `-replace` with single quotes inserts literal `` `r`n `` -> corrupts YAML/Python.
  Use the editor tool for multi-line edits, or verify with `docker compose config` / `python -c ast.parse`.
- ai-dock ComfyUI runs from `/opt/ComfyUI` (not `/workspace/ComfyUI`), port `18188` (not 8188). The boot
  check must read `comfyui_version.py`; `git describe` fails on a shallow clone and that made every boot
  reinstall all requirements (15+ min). ai-dock also ships 4 Cloudflare quick tunnels that expose the UI
  publicly — they are disabled by `chmod -x /usr/bin/cloudflared` in the entrypoint. Never remove that.
- `core_data` is `internal: true`; containers on it alone have NO internet. Ollama/litellm are on `edge`.
- n8n is pinned to `2.47.7`, the Docker Hub `stable` channel (`2.48.x` is `beta`, `3.x` is
  early-access). 2.x replaced activate/inactivate with publish:
  `docker exec n8n n8n publish:workflow --id=<id>` also validates every node.
- n8n 2.x flips `N8N_BLOCK_ENV_ACCESS_IN_NODE` to true, which blanks every `$env` expression.
  `compose/work` sets it back to false on purpose: both workflows read `CF_API_TOKEN` / `TELEGRAM_*` /
  `VERIFY_WEBHOOK_KEY` through expressions, and there are no untrusted workflow authors here.
- n8n 2.x runs task runners by default (JS runner internal; the Python runner is absent and unused).
  Only one process can hold the task broker port 5679, so CLI executions inside the container need
  `-e N8N_RUNNERS_BROKER_PORT=5699`.
- `n8n-sync.ps1` imports from `git show HEAD:<path>`, publishes, restarts, and diffs nodes/params/
  connections/settings against Postgres (`scripts/n8n-diff.cjs`). The error-handler workflow is wired
  as `settings.errorWorkflow` on both other workflows, so a crashed run alerts instead of failing silently.
- Vaultwarden `ADMIN_TOKEN` is plaintext (acceptable: tailnet-only). Signups are disabled. `/admin` is
  behind Caddy basic_auth (same users as comfy/llm): 401 without creds, 200 with.
- Postiz needs Temporal; it is a `temporal server start-dev` single container pinned by digest.
- Docker builds are sandbox-blocked for contexts outside the compose dir; run ComfyUI upgrades through
  the entrypoint instead of a Dockerfile.
- SearXNG: never edit the mounted settings inside the container. Regenerate the host file from
  `config/searxng/settings.yml` (keep the `ultrasecretkey` placeholder in git), then `docker restart searxng`.
- agent-browser (Windows) cannot read the Windows CA store and `--ca-cert` is Linux-only: always pass
  `--ignore-https-errors` (it hangs without it).
- `ghcr.io` blob fetches are throttled from this host (~7 MB/min) — that is why whisper-asr is a local
  build and why `open-webui` is a local build too (2026-11-16, ghcr blobs still unreachable).

## Resource budget (20 GB cap)

| Group | Steady | Peak |
|---|---|---|
| Docker + WSL overhead | 2.0 GB | 2.5 |
| Caddy + Kuma + Redis + Vaultwarden | 0.25 | 0.4 |
| Postgres | 0.1 | 0.3 |
| n8n | 0.9 | 1.5 |
| LiteLLM + Ollama | 0.9 | 1.5 |
| Tenant apps (11 containers in 9 dirs) | 5.5 | 6.5 |
| **core + work** | **~3 GB** | **~11 GB** |
| heavy add-ons | +3–8 | +8 |

Live 2026-11-16: 9.2 GiB of the 19.53 GiB cap across all 22 containers, the 11 tenant containers
5.5 GiB of it (`open-webui` alone is 860 MiB). Windows keeps ~10 GB. Deferred: Metabase (+2 GB),
Langfuse (+6 GB, ClickHouse on SATA).

## Decisions

| Topic | Decision |
|---|---|
| Scope | General-purpose platform; content factory is one tenant, phase 5 |
| TLS | Caddy `tls internal`, `*.lab.internal`, root CA for this host's CLI tools only (never phones) |
| Remote access | Tailscale only, no port-forwarding, no UPnP |
| RDP | **Enabled**, scoped to the tailnet (`100.64.0.0/10`) since 2026-11-15; used daily via Windows App. No port forwarding, so not internet-reachable |
| Cloud AI | DeepSeek + Gemini via LiteLLM, Ollama as cheap tier |
| Cloud media UI | Open-Generative-AI skipped — self-hosted mode is a Muapi cloud frontend |
| Skipped services | k8s, Portainer, Watchtower, Vault, Immich, Jellyfin, Home Assistant, Prometheus/Grafana |
| Image decisions (Vane removed, whisper-asr local build) | `docs/SECURITY-SCAN.md` — the ledger, counts and triage |
