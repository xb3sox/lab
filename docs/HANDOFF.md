# Handoff — self-hosted AI content factory (Windows 11)

## Your job
Phase-by-phase verification commands + expected results: `docs/VERIFICATION.md`. Run it after changes.

Continue building the platform. It is running and healthy. Do not rebuild it, do not
re-architect. Add capability, keep it clean, keep one tool per job.

## Host
- Windows 11 Pro, i7-8700K, 32 GB RAM, GTX 1060 6 GB (Pascal, CC 6.1, no fp8/bf16).
- Docker Desktop (WSL2). WSL capped: `~/.wslconfig` -> memory=20GB, processors=10, swap=4GB,
  networkingMode=mirrored, dnsTunneling=true.
- Repo: `C:\lab` (git, branch main). Data: `D:\lab-data`.
- Shell: PowerShell 7 (`pwsh`). No admin rights in the agent shell.

## Routing
- Caddy is the ONLY published port: `127.0.0.1:80`, `127.0.0.1:443`, `100.83.176.115:443` (Tailscale).
- Everything else uses xpose: and joins core_edge / core_data networks. Two exceptions:
  comfyui sits on **core_gpu** (members: comfyui, caddy, content-factory) so its stale ai-dock base is
  not reachable from n8n/postgres/etc; and
  `browserless` (Chromium renderer) sits on its **own** `core_render` network with `content-factory` only,
  so a rendered page cannot resolve or reach vaultwarden/n8n/postgres/… Tempting but wrong: putting it
  back on `core_edge` re-opens SSRF from any scraped page.
- TLS: Caddy `tls internal`; root CA exported to `D:\lab-data\exports\root.crt`.
- Hostnames live in `C:\Windows\System32\drivers\etc\hosts` (needs admin to edit; script exists:
  `C:\lab\scripts\hosts-admin.ps1`). The script now carries 13 names: lab, kuma, vault, llm, n8n, comfy,
  factory, postiz, twenty, search, chat, stats, watch. The REAL hosts file still has only the 7
  original lines (kuma, vault, llm, n8n, comfy, factory, postiz — not even lab.internal), so the 5 new
  names resolve only through the lab DNS server / `--resolve`. Run `pwsh -File scripts\hosts-admin.ps1`
  as admin before opening any new UI by name.

## Running stacks (21 containers, all healthy; 22nd `open-webui` pending an image pull)
- `compose/core`: caddy, postgres, redis, uptime-kuma, vaultwarden, garage
- `compose/work`: ollama, litellm, n8n, browserless
- `compose/heavy`: comfyui
- `compose/apps/content-factory`: FastAPI app
- `compose/apps/postiz`: postiz + temporal (dev server, sqlite)
- `compose/apps/twenty`: twenty + twenty-worker (CRM, DB `twenty`, storage `D:\lab-data\media\twenty`)
- `compose/apps/searxng`: searxng (metasearch, generated settings on the host)
- `compose/apps/umami`: umami analytics (DB `umami`, no host dir)
- `compose/apps/changedetection`: changedetection watcher (`D:\lab-data\changedetection`)
- `compose/apps/whisper`: whisper-asr (internal only, `D:\lab-data\whisper`)
- `compose/apps/phoenix`: phoenix trace collector (internal only, `D:\lab-data\phoenix` mount)
- `compose/apps/open-webui`: compose + `.env` written, image still pulling -> no container yet

Endpoints: n8n 200, vault 200, kuma 302, factory 401 (auth), postiz 307, lab 200, llm 401 and comfy 401 (HTTP basic auth, creds in D:\lab-data\exports\app-basic-auth.txt).
Service-expansion vhosts: twenty 200, search 200 (SearXNG), stats 307 (Umami), watch 200 (changedetection),
chat 502 until open-webui's image pulls. whisper-asr (`http://whisper-asr:9000`) and
phoenix (`http://phoenix:6006`) are internal-only on purpose: no vhost.

## Monitoring and UX
- `lab.internal` = static landing page (`config/caddy/index.html`), lists every service.
- Uptime Kuma admin created; 15 monitors (8 old + 7 new: twenty, searxng, open-webui, umami,
  changedetection, whisper, phoenix) use INTERNAL container names (`http://n8n:5678` etc.)
  because the container cannot resolve *.lab.internal from the Windows hosts file.
  `open-webui` is DOWN by design until its container exists.
  comfyui-health monitors http://content-factory:8000/health/comfy (not ComfyUI directly): ComfyUI sits on
  core_gpu, and the app that may reach it reports its state. A 503 there means ComfyUI is down.
- Alerts live: Kuma channel `telegram` (bot @besohermesbot), isDefault, linked to all monitors.
  Token file: `D:\lab-data\exports\telegram-bot.txt`. Channel: `scripts/kuma-alert.cjs`
  (node, env KUMA_URL/KUMA_USER/KUMA_PASS/TG_TOKEN, NODE_EXTRA_CA_CERTS=exports\root.crt).
  The script is idempotent: it updates the existing channel by name. Never add a second one —
  Kuma does not enforce unique names and duplicates fire every alert twice.
- Kuma self-watchdog: scheduled task `lab-kuma-watchdog` every 5 min runs
  `scripts/kuma-watchdog.ps1`; one Telegram message per outage episode + one on recovery.
  State in `D:\lab-data\exports\kuma-watchdog.state`, chat id cached in `telegram-chat.txt`.
  The same script watches backups: stale (`>26 h`), short (`<1 KB`) or failed (`LastTaskResult`)
  `lab-backup` runs raise one alert, state in `kuma-watchdog.backup.state`.
  It also probes every live vhost through Caddy (`curl --resolve …:127.0.0.1`), so a Caddy/TLS/vhost
  outage alerts instead of hiding behind "Kuma down"; state in `kuma-watchdog.edge.state`. `chat` is
  deliberately not probed (502 by design until open-webui's image pulls).
  Gap that remains: if the Windows host itself dies, nothing alerts (needs offsite, see below).

## Data
- Postgres 17 on the **pgvector image** (`pgvector/pgvector@sha256:b513c485…`, pinned), one container,
  one DB+role per tenant: `postgres`, `n8n`, `factory`, `postiz`, `twenty`, `umami` (the last two via
  `scripts/new-tenant.ps1`).
  GOTCHA: that image is Debian (uid 999), the old `postgres:17-alpine` was uid 70. If the volume is ever
  restored/recreated from an alpine-era backup, run
  `docker run --rm -v core_pgdata:/d alpine:3.21 chown -R 999:999 /d` before starting it, or postgres
  fails with permission errors. After the musl->glibc swap, run a one-time `REINDEX DATABASE` on
  `factory`, `n8n`, `postiz` (`datcollversion` is NULL, so postgres cannot detect the collation change).
- Vector store: pgvector 0.8.7 in the `factory` DB. Schema is reproducible from `config/postgres/rag.sql`
  (`rag_chunks` with `embedding vector(1024)`, HNSW cosine index, grants for role `factory`).
  Verified end to end: LiteLLM model `embed` (qwen3-embedding:0.6b) -> insert -> nearest-neighbour query
  returned the correct chunk (cosine 0.73).
- Garage v2.5.0 S3 at `garage:3900`, region `garage`, bucket `apps`, key `app-key`.
- Models on `D:\lab-data\models\comfyui` (SDXL Lightning checkpoint, Z-Image GGUF + encoder + VAE).
- Ollama models on `D:\lab-data\models\ollama` (qwen3.5:4b, qwen3:4b-instruct, qwen2.5:3b/0.5b, qwen3-embedding:0.6b).
- Media: `D:\lab-data\media\content-factory`, `D:\lab-data\media\comfyui`, `D:\lab-data\media\postiz`,
  `D:\lab-data\media\twenty` (twenty local storage).
- Service-expansion host dirs: `D:\lab-data\changedetection` (datastore), `whisper`, `phoenix`,
  `open-webui`, and `D:\lab-data\searxng` (generated settings file).
  Umami has no host dir (Postgres only). `D:\lab-data\perplexica` is the leftover vane data (app removed
  2026-11-15; still in the backup list until the user deletes it).
- SearXNG secret: `config/searxng/settings.yml` is a TEMPLATE with `server.secret_key: "ultrasecretkey"`.
  The live file is generated on the host at `D:\lab-data\searxng\settings.yml` with the real
  `SEARXNG_SECRET` from `compose/apps/searxng/.env`, mounted writable over `/etc/searxng/settings.yml`,
  gitignored and ACL-locked (inheritance off: SYSTEM/Administrators/user). Never commit or print it.
- Phoenix persistence gap: `/data` is bind-mounted from `D:\lab-data\phoenix` but Phoenix 21 works in
  `/phoenix` (image working dir), so that dir stays empty and traces are container-local — they are lost
  if the container is recreated. Accepted for now (traces are diagnostic, not backup material).
- Backups: `D:\lab-data\backups\staging`, nightly task `lab-backup` (03:00, `StartWhenAvailable`+`WakeToRun`,
  battery conditions off, so a sleeping host still runs it late). `pg_dumpall --clean` + volume tarballs
  (pgdata excluded on purpose; the dump is the restore path) + host dirs `temporal`, `media\postiz`,
  `objects\data`, `objects\meta`, `media\content-factory`, `media\comfyui`, `changedetection`, `whisper`,
  `phoenix`, `perplexica`, `open-webui`, `media\twenty`.
  `scripts/kuma-watchdog.ps1` also alerts when the newest `pg-*.sql.gz` is >26 h old, <1 KB, or the
  task's `LastTaskResult` is a failure — that is the only thing watching this task.
  Restore drill is scripted: `C:\lab\scripts\restore-drill.ps1` loads the newest dump into a throwaway
  pgvector container, filters the two superuser lines (`DROP ROLE IF EXISTS postgres;` /
  `CREATE ROLE postgres;`, both impossible in a fresh cluster), restores with `ON_ERROR_STOP`, and
  compares DB list + `rag_chunks`/`rag_sources`/`workflow_entity` counts with live. PASSED on the
  pgvector era dump (all 4 DBs, vector 0.8.7, counts equal). Re-run it after any schema change.
  Still single-disk and unencrypted: offsite restic to a USB drive is USER-owned and not done.

## Secrets (never commit, never print)
- `compose/core/.env`, `compose/work/.env`, `compose/apps/content-factory/.env`, `compose/apps/postiz/.env`,
  `compose/apps/searxng/.env` (`SEARXNG_SECRET`), `compose/apps/open-webui/.env`, `compose/apps/twenty/.env`,
  `compose/apps/umami/.env`, and `D:\lab-data\searxng\settings.yml` (secret-bearing generated file)
- `config/caddy/auth.caddyfile` (gitignored): bcrypt hashes for the gated `comfy` and `llm` vhosts.
  Command-line creds: `D:\lab-data\exports\app-basic-auth.txt`. Regenerate: `docker exec caddy caddy
  hash-password --plaintext '<pass>'` and paste the hash in literally. Do not move hashes into `.env`:
  compose interpolates `$` there and mangles bcrypt.
- `config/garage/garage.toml` (gitignored)
- Account credentials: `D:\lab-data\exports\postiz-admin.txt`, `D:\lab-data\exports\vault-account.txt`, `D:\lab-data\exports\kuma-admin.txt`
- DeepSeek + Gemini keys: NOT set yet. Add to `compose/work/.env`, then restart `litellm`.
- ACLs: every `.env`, `garage.toml`, `auth.caddyfile`, `D:\lab-data\exports` and `backups\staging` is
  inheritance-disabled and granted only to `Administrators`, `SYSTEM` and the interactive user. Re-apply
  after creating a new secret file: `icacls <path> /inheritance:r /grant:r "BUILTIN\Administrators:(F)" "NT AUTHORITY\SYSTEM:(F)" "$env:USERNAME:(F)"`.
  `Authenticated Users: Modify` is the default on inherited files here — that is what this fixes.

## API surface (content-factory)
`POST /brands` · `POST /generate` · `POST /generate-image` (engine: sdxl|zimage) ·
`GET /drafts?status=` · `GET /assets?status=` · `POST /drafts/{id}/review` ·
`POST /assets/{id}/review` · `GET /review` (HTML approval UI) · `GET /media/{file}` · `GET /health` ·
RAG: `POST /ingest {url,limit?}` (render via browserless, chunk, embed, store; re-ingest replaces the URL) ·
`POST /search {query,k?}` · `GET /rag/stats` (chunks, chunk_sources, tracked_sources, enabled_sources) ·
`GET /rag/sources` · `POST /rag/sources {url}` ·
`POST /rag/ingest-due {limit?}` (crawl enabled sources, one failure never aborts the batch) ·
`POST /rag/ask {question,k?,model?}` (retrieve top-k, answer with the local LLM, cite `[n]`) ·
`POST /verify {url,expect}` (post-publish check: redirect-validated status probe + rendered DOM assert,
always 200 with an `ok` flag so n8n branches on data) ·
`POST /screenshot {url}` (PNG of a public page; same internal-target guards).

Scheduled crawl: n8n workflow `rag-daily` (id `VXsUQNzrQdCqbXqC`, active) runs daily 04:00:
`POST http://content-factory:8000/rag/ingest-due` with `x-api-key: $CF_API_TOKEN`, summarises the run in a
Code node and Telegrams **only when a source failed** (Telegram runs on the IF true branch, with 3 retries).
Manual run: `docker exec -e N8N_RUNNERS_BROKER_PORT=5699 n8n n8n execute --id=VXsUQNzrQdCqbXqC`
(starts at the Execute Workflow Trigger node; the port override keeps the CLI's task broker off 5679,
which the live instance already holds).
`ingest-due` clamps limit to 1..50, and a failed source does NOT advance `last_ingested`, so it is retried.
Accepted residual: scraped text can try prompt injection against `/rag/ask`; answers are text-only with no
tools, and the system prompt declares the context untrusted, so the impact is a misleading answer, not action.

`/ingest` refuses internal targets: literal host rules (`*.internal`, bare names, private/loopback IPs)
plus a resolved-address check, so `vaultwarden.` (trailing dot) and `127.0.0.1.nip.io` are both refused.
Redirect chains are validated hop by hop before rendering (`resolve_final_url`), and the final URL is what
gets stored/returned; a 302 from a public site into the lab is rejected. Residual: a JS/meta-refresh
redirect inside Chromium still is not inspected — the endpoint requires `API_TOKEN`, which is what makes
that acceptable here. Pages over 500 chunks are rejected; silent clamps: `limit` 200..4000 (default 1200),
`k` 1..20 (default 5). `embedding` count is asserted against chunk count, so a short embedding reply fails
loudly instead of storing a prefix.

Auth: `x-api-key` header, or the `cf_token` cookie (Secure, httpOnly, 30 days) if it is set out of band.
`?token=` was removed (2026-11-15): it wrote the token into Caddy/uvicorn logs and browser history.
To open the review UI, use the header via a client/proxy, or set the cookie once from a shell.

All except `/health` require `x-api-key` or the `cf_token` cookie (`API_TOKEN` in .env).
Status values are constrained to pending|approved|rejected by DB CHECK constraints.

## Invariants — do not break
1. Only Caddy publishes ports.
2. No container mounts the Docker socket; `cap_drop: [ALL]` plus only the caps a service proves it
   needs. Enforced by `scripts/lint.ps1` (`stack.ps1 up` runs it first). Proven caps: postiz needs
   CHOWN/DAC_OVERRIDE/FOWNER/SETGID/SETUID (its nginx); postgres/redis need the classic set.
3. Pin every image (tag or digest). Never `:latest`.
4. One tool per job: n8n = glue, Temporal = durable jobs (inside Postiz only), Playwright = web,
   Maestro = mobile (host, not Docker), Garage = object storage, pgvector when RAG starts.
   Do not add a second workflow engine, vector DB, or automation runner.
5. Every new app = copy `compose/apps/_template`, run `scripts/new-tenant.ps1 -Name <app>`,
   add a Caddy block, add the hostname to `hosts-admin.ps1`.
6. Validate before restarting: `docker compose config --quiet` (stack.ps1 `up` enforces this).

## Gotchas learned the hard way
- PowerShell `-replace` with single quotes inserts literal `` `r`n `` -> corrupts YAML/Python.
  Use the editor tool for multi-line edits, or verify with `docker compose config` / `python -c ast.parse`.
- ai-dock ComfyUI runs from /opt/ComfyUI, not /workspace/ComfyUI. Port is 18188, not 8188.
- ComfyUI boot check must read comfyui_version.py; git describe fails on a shallow clone and that made every
  boot reinstall all requirements (15+ min). The entrypoint now greps the version file.
- ai-dock ships 4 Cloudflare quick tunnels that expose the UI publicly. They are disabled by
  `chmod -x /usr/bin/cloudflared` in the entrypoint. Never remove that.
- ComfyUI is upgraded to v0.3.77 + ComfyUI-GGUF at container start (entrypoint). First boot takes ~1 min.
- `core_data` is `internal: true`; containers on it alone have NO internet. Ollama/litellm are on `edge`.
- Pascal has no fp8/bf16/INT4: Z-Image runs via GGUF with a 7.5 GB encoder CPU-offloaded (~3 min/image).
  SDXL Lightning is ~38 s. Use sdxl to iterate, zimage for finals.
- agent-browser (Windows) cannot read the Windows CA store and `--ca-cert` is Linux-only:
  always pass `--ignore-https-errors`. It also hangs without that flag.
- Vaultwarden ADMIN_TOKEN is plaintext (acceptable: tailnet only). Signups are disabled.
  `/admin` now sits behind Caddy basic_auth (same comfy/llm users) — 401 without creds, 200 with.
- Postiz needs Temporal; it is a `temporal server start-dev` single container pinned by digest.
- n8n is pinned to `2.47.7`, the Docker Hub `stable`/`latest` channel (`2.48.x` is `beta`, `3.x` is still
  early-access). 2.x replaced activate/inactivate with publish: `docker exec n8n n8n publish:workflow --id=<id>`
  also validates every node, which is how the missing `inputSource` on the Execute Workflow Trigger was caught.
- n8n 2.x flips `N8N_BLOCK_ENV_ACCESS_IN_NODE` to true, and that blanks every `$env` expression. `compose/work`
  sets it back to false on purpose: both workflows read `CF_API_TOKEN` / `TELEGRAM_*` / `VERIFY_WEBHOOK_KEY`
  through expressions, and there are no untrusted workflow authors here.
- n8n 2.x runs task runners by default (JS runner internal; the Python runner is absent and unused). Only one
  process can hold the task broker port 5679, so CLI executions inside the container need
  `-e N8N_RUNNERS_BROKER_PORT=5699`.
- Docker builds are sandbox-blocked for contexts outside the compose dir; run ComfyUI upgrades
  through the entrypoint instead of a Dockerfile.
- Scheduled tasks (`lab-dns`, `lab-backup`, `lab-kuma-watchdog`) all run through
  `conhost.exe --headless <exe> ...` so no console window ever appears on the desktop.
  `-WindowStyle Hidden` is NOT enough: Windows Terminal owns the console and still flashes.
  `S4U` logon (true session 0, no window at all) needs admin — `Set-ScheduledTask -Principal`
  with `-LogonType S4U` returns `Access is denied` from the normal user shell.
- SearXNG: never edit the mounted settings in the container. Regenerate the host file from
  `config/searxng/settings.yml`, set `server.secret_key` to `SEARXNG_SECRET`, write
  `D:\lab-data\searxng\settings.yml`, then `docker restart searxng`. The repo copy must keep the
  `ultrasecretkey` placeholder — a real key in git is a leak.
- Phoenix v21: `PHOENIX_ENABLE_AUTH: "false"` is deliberate (internal-only, no vhost) — with auth on it
  answers 401 to `/v1/traces` and LiteLLM silently stops exporting. LiteLLM tracing is
  `litellm_settings.callbacks: ["otel"]` in `config/litellm/config.yaml` plus
  `OTEL_EXPORTER_OTLP_ENDPOINT: http://phoenix:6006` in `compose/work` — port **6006**, not 4318
  (Phoenix 21 has no 4318 listener; LiteLLM appends `/v1/traces`).
- open-webui: compose and `.env` exist, Caddy site is configured, but the image pull keeps retrying, so
  there is no container: `chat` is 502 and the Kuma `open-webui` monitor is DOWN by design.
- CVEs on the new set: `whisper-asr` is now the locally built `whisper-cpp:local` (v1.9.5 server on a
  pinned debian base, model at `D:\lab-data\whisper`): **62 CRITICAL / 1276 HIGH → 1 / 105**, all no-fix.
  `vane` (137 CRITICAL, 128 fixable, 8 GB image, unmaintained) was **removed 2026-11-15** for exactly
  this reason — see `docs/SECURITY-SCAN.md`. ghcr.io blob fetches are throttled from this host, which is
  why the image is built locally and why open-webui is still pending.
- The 5 new hostnames are NOT in the Windows hosts file yet (admin); `curl --resolve` and the lab DNS
  server work, plain `https://twenty.lab.internal/` from this host does not until `hosts-admin.ps1` runs.

## Useful commands
```
C:\lab\scripts\stack.ps1 status            # health + RAM per container
C:\lab\scripts\stack.ps1 up core|work|heavy
C:\lab\scripts\new-tenant.ps1 -Name x      # creates DB + role
C:\lab\scripts\backup.ps1                  # manual backup
docker compose --project-directory C:\lab\compose\apps\<app> up -d --build
```

## Done
Host hardening, core stack, AI stack, local models, ComfyUI (2 engines), n8n, Garage,
backups + verified restore, content factory API + approval workflow + review UI,
Postiz + Temporal, admin accounts created, registrations locked, 8 uptime monitors, landing page.
n8n migrated 1.123.96 -> 2.47.7 (0 CRITICAL, 18 HIGH; publish-based sync; workflows re-verified).
Service expansion 2026-11-15: 7 new services (twenty+worker, searxng, umami, changedetection,
whisper-asr, phoenix; open-webui pending) -> 21 containers, 5 new vhosts, 12 live vhosts,
15 Kuma monitors, LiteLLM -> Phoenix tracing verified (traceCount increments per chat call).
Vane removed 2026-11-15 (137 CRITICAL, 128 fixable, 8 GB image, last release Apr 2026): container and
`compose/apps/vane` deleted, `ask` vhost + hosts name + Kuma monitor dropped -> 13 Caddy sites.

## Next, in order
1. ~~**Alerts**~~ DONE: Kuma telegram channel, default + all monitors, test send verified.
2. ~~**Multi-device access**~~ DONE (tailnet split DNS live, verified 2026-11-14).
   - `*.lab.internal` authoritative DNS runs on the host: `scripts/lab-dns.js` (no deps, UDP 53 on
     100.83.176.115, A records for the zone, REFUSED for everything else, hardened against malformed
     packets), under scheduled task `lab-dns` (1-min repetition, IgnoreNew, log `scripts/lab-dns.log`).
     The task runs `conhost.exe --headless node.exe scripts/lab-dns.js`: `-WindowStyle Hidden` cannot
     hide a console that Windows Terminal owns, so the old pwsh wrapper left a visible terminal
     window open permanently. `lab-dns.js` now writes/rotates `scripts/lab-dns.log` itself, so the
     `lab-dns-run.ps1` wrapper is no longer used.
     Why not Docker: Docker Desktop on this host cannot publish UDP on the Tailscale IP, and Docker's
     ICS DNS holds 0.0.0.0:53.
   - Firewall: task-created rules `lab-tailnet-dns` (UDP/53) and `lab-tailnet-https` (TCP/443), Private
     profile, remote `100.64.0.0/10`, via `scripts/tailnet-firewall.ps1`. Never use -Protocol Any
     (would open SMB 445/139).
   - Tailscale console: nameserver `100.83.176.115` restricted to `lab.internal` + search domain
     `lab.internal`. Verified end to end: `tailscale dns status` shows the route and
     `Resolve-DnsName anything.lab.internal` returns 100.83.176.115.
   - **Cloudflare WARP must stay off on this host**: with WARP connected, tailscaled's control dial to
     controlplane over IPv6 fails WSAEACCES and the daemon never syncs ("You are logged out",
     BackendState NoState). `warp-cli disconnect` + service restart fixed it instantly.
   - Devices: do NOT install `D:\lab-data\exports\root.crt` on phones. The internal CA has no Name
     Constraints, so enrolling it grants machine-wide HTTPS interception power, and the CA private
     key sits in the `core_caddy_data` volume. Accept the browser warning, or use `tailscale cert`.
   - DONE 2026-11-15: `scripts/rdp-lockdown.ps1` `-Mode TailnetOnly` — RDP rules scoped to `100.64.0.0/10`, session verified over the tailnet.
3. ~~**Playwright / browser automation**~~ DONE: `browserless` is up on `core_render`
   (`ghcr.io/browserless/chromium:v2.63.1`, shm_size 1g, no ports, cap_drop ALL).
   Verified: `/content` returns the rendered DOM and `/screenshot` returns a PNG.
   - CLI check: `C:\lab\scripts\verify-live.ps1 -Url <public url> -Expect "<text>" [-Screenshot <path>]`
     prints PASS/FAIL and exits 0/1. `-Expect` is mandatory (no assertion = no check). It calls the app's
     `/verify` and `/screenshot` over Caddy with `API_TOKEN`; it must NOT talk to browserless directly
     (the renderer is isolated on `core_render`). A screenshot that cannot be produced fails the run.
   - From n8n (DONE): workflow `verify-live` (id `vIsSWirr6zZe0s8d`, active) exposes
  `POST https://n8n.lab.internal/webhook/verify` with header `x-verify-key: $VERIFY_WEBHOOK_KEY` and body
  `{"url":"<public post url>","expect":"<text>"}` (missing/wrong header -> 401).
  It calls content-factory `/verify` (n8n is deliberately NOT on `core_render`), returns 200
  `{ok:true,url,title,bytes}` when the post is live, 500 with a reason (`http=404` / `expect not found`)
  otherwise, and Telegrams the failure. No shell node, so webhook input cannot inject commands.
- WORKFLOW RULE: workflows are code. Edit `apps/verify/workflow-*.json` (keep the `id` field), COMMIT, then
  run `C:\lab\scripts\n8n-sync.ps1`. It imports the committed JSON (`git show HEAD:<path>`), publishes it
  (n8n 2.x replaced the active toggle with `n8n publish:workflow`, which also validates every node's params),
  restarts, and fails unless exactly one active row exists AND the node parameters + connections read back
  from Postgres match the file (`scripts/n8n-diff.cjs`: nodes/params/connections + settings, pinData,
  per-node disabled/onError/credentials).
  Failure path: `apps/verify/workflow-error-handler.json` (`errorTrigger` -> Telegram) is wired as
  `settings.errorWorkflow` on both workflows, so a crashed run alerts instead of failing silently.
  Never edit workflows in the n8n UI — that is exactly how the live `rag-daily` alert branch ended up
  inverted.
     Telegram comes from `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` in `compose/work/.env` (read via `$env`).
   - Public URLs only: internal `*.lab.internal` uses Caddy's internal CA that Chromium does not trust.
4. **approved -> Postiz draft bridge** (Postiz API), once the user adds platform developer apps.
5. **Research pipeline**: Crawlee scrape -> text -> `embed` (LiteLLM) -> pgvector -> n8n summarise.
6. **Offsite backup**: restic to a rotated USB drive (currently local-only, one disk = total loss).
7. **Mobile (only if an API-less flow appears)**: Maestro on Windows + AVD, never in Docker.
8. **First-run UI setup** (none of these are done yet; the containers are up but unconfigured):
   - Twenty: create the first workspace + admin at `twenty.lab.internal`.
   - Umami: log in at `stats.lab.internal` and change the default admin password immediately.
   - open-webui: once the image pulls, create the admin, then disable signups in Settings.
   - changedetection: add the first watch at `watch.lab.internal`.
9. **Service-expansion follow-ups**: retry the `open-webui` pull when ghcr.io behaves again (then chat
   leaves 502 and the 22nd container + its Kuma monitor go green; ghcr blobs are throttled to ~7 MB/min
   here, so a local build like whisper's is the alternative). whisper-asr is DONE (local image, 1 crit).
   Adding the 6 new vhosts to `kuma-watchdog.ps1` is already done except `chat`.
10. **Hosts file** (admin, USER): `pwsh -File C:\lab\scripts\hosts-admin.ps1` so the new names resolve on
    this host.

## User-owned blockers (do not attempt)
- Platform developer apps (Meta, X, LinkedIn, TikTok, YouTube) -> Postiz channel connect.
- DeepSeek + Gemini API keys.
- Offsite USB drives.
