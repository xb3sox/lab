# AI Content Factory — self-hosted lab

Host: Windows 11 Pro · i7-8700K · 32 GB · GTX 1060 6 GB · 1 TB SATA SSD
Local-first. Tailscale-only ingress. Docker Compose, no Kubernetes. Shared with daily desktop use.

Four compose projects (`core`, `work`, `heavy`, `apps`), every service behind Caddy on `*.lab.internal`,
monitored by Uptime Kuma. Counts, CVEs and monitor state are dated facts — see **State at handoff**
below. `open-webui` is a local build (`open-webui:local`) because its ghcr layers do not fetch from
this host.

## State at handoff (verified 2026-11-22 04:20, re-verify before trusting)

**Update 2026-11-25 (`main` on GitHub is now the only branch and the default; `feat/lab-ui` and
`agent/creatoros-lite` were fast-forwarded into it and deleted):** content-factory gained
autopilot, Telegram one-tap approval and the new web app at `https://factory.lab.internal/app/`
(detail: `docs/CONTENT.md` → Autopilot / Web app). Deployed and smoke-tested: `/app/`,
`/api/home`, `/api/review` 200; cross-site cookie writes 403. Autopilot is **off** for every brand.
Docker Desktop was found stopped on 2026-11-25 (whole lab down) and restarted; 19 containers came
back. GitHub Actions do not start (account billing), so CI is not a gate right now.

- 21 lab-managed containers in 4 compose projects (core, work, heavy, apps): 18 running + 3 parked (twenty x2, comfyui), plus foreign ones (e.g. turbostarter-db-1)
  (`turbostarter-*`, outside this repo, not managed here); none unhealthy; only Caddy publishes lab ports.
- 12 Caddy sites, **12 live vhosts**: `lab` 200, `kuma` 302, `vault` 200, `n8n` **401** (Caddy
  `basic_auth`; `/webhook/*` stays open because it carries its own `x-verify-key`), `factory` 401,
  `llm` 401, `comfy` 401, `twenty` 200, `search` 200, `stats` 200, `watch` **401**
  (Caddy `basic_auth`), `chat` 200 (open-webui, locally built).
- Spending is locked (2026-11-22): every external/paid provider key was removed from the plaintext
  `.env` files into the encrypted secrets archive; local lanes (kokoro, ace_step, comfyui) stay up.
- Publishing is **live** (2026-11-23): text posts via Buffer (free; LinkedIn, X, Instagram); posts with media are handed to the owner's Telegram to share (any platform); `PUBLISH_DRY_RUN=0`,
  human approval at `/review` still required; auto-scheduler picks 09:00/18:00. Postiz and Temporal were removed 2026-11-23.
  Metricool MCP (OAuth, free) is read-only analytics for TikTok, YouTube, Pinterest.
- ComfyUI is **on demand** (stopped since 2026-11-22, isolated pending migration); `stack.ps1 up heavy`
  starts it. Its Kuma health monitor is expected to read DOWN while it is off.
- 18 Uptime Kuma monitors, all UP including `open-webui`, `tts`, `factory-worker` (worker liveness,
  push) and `backup-freshness` (push). Host tasks: `lab-backup`, `lab-backup-monitor`,
  `lab-worker-watchdog`, `lab-kuma-watchdog`, `lab-dns`, and `lab-canary` (15 min heartbeat to
  healthchecks.io outside this host — the only way a dead PC gets noticed).
- CVEs: **145 CRITICAL (107 fixable) / 4056 HIGH** over 23 images (refresh 2026-11-16 17:50). Rounds:
  umami 13→0 (v3.5.0), open-webui already newest upstream (0 change; postiz was too, removed 2026-11-23), pgvector has no newer
  PG17 build. Remaining fixable owners: ComfyUI 90 (local rebuild blocked by Docker VM memory, see
  `compose/heavy/comfyui-build/README.md`), uptime-kuma 9 (1.23 EOL), open-webui 4,
  postgres 1.
- n8n 2.48.7, three active workflows (`error-handler`, `verify-live`, `rag-daily`),
  publish-based sync. **Owner claimed 2026-11-22** (`isInstanceOwnerSetUp=true`, 1 enabled user with a
  password; MFA off — enable it in Settings → Personal). The vhost stays Caddy `basic_auth` gated as
  defence in depth. `n8n audit` 2026-11-22: only findings are "1 update available" plus default
  security settings; `executeCommand`/`localFileTrigger` are excluded.
- Hosts file: 12 exact entries; stale `ask.lab.internal` pruned by the fixed `scripts/hosts-admin.ps1`.
- RDP scoped to the tailnet (`100.64.0.0/10`); WARP must stay off.

## Two roots

| Path | Holds |
|---|---|
| `C:\lab` | repo: compose, config, scripts, docs, app source |
| `D:\lab-data` | `models` `media` `objects` `backups` `exports` `reports` — never in git, never on C: |

## Layout

| Path | Purpose |
|---|---|
| `compose/core` | Caddy, Postgres+pgvector, Redis, Uptime Kuma, Vaultwarden, Garage (always on) |
| `compose/work` | n8n, LiteLLM, Ollama, browserless |
| `compose/heavy` | ComfyUI (on demand, GPU serialized) |
| `compose/apps/<name>` | one tenant per app, copy `_template` |
| `config` | Caddyfile, Postgres init SQL, LiteLLM config |
| `apps` | application source (+ `apps/verify/workflow-*.json` = the n8n workflows, as code) |
| `scripts` | stack.ps1, backup.ps1, lint.ps1, selftest.ps1, hosts-admin.ps1, compact-docker-disk.ps1, ... |
| `docs` | five topic docs: architecture+rebuild, operations+proof+CVE ledger, content, media, agent tooling |

`docker ps` also lists project `turbostarter` (2 containers) from `C:\Users\basem\Desktop\Dev\sway`:
a dev project outside this repo, not managed by `stack.ps1`. The lab owns the other 21.
Stack map and the rules each stack follows: [`compose/README.md`](compose/README.md).

## Services and URLs

Every URL goes through Caddy (`tls internal`, `*.lab.internal`). "internal" means no vhost — reach it
by container name. Expected codes are the live baseline (see `docs/OPERATIONS.md`).

| Service | URL | Note |
|---|---|---|
| landing page | https://lab.internal | static page listing every service |
| Uptime Kuma | https://kuma.lab.internal | 302 (login) |
| Vaultwarden | https://vault.lab.internal | 200; `/admin` is Caddy basic-auth gated |
| LiteLLM | https://llm.lab.internal | 401 (HTTP basic auth) |
| ComfyUI | https://comfy.lab.internal | 401 (HTTP basic auth) |
| n8n | https://n8n.lab.internal | 200 |
| content-factory | https://factory.lab.internal | 401 (API token; see endpoints); web app at `/app/` |
| Twenty (CRM) | https://twenty.lab.internal | 200 (`twenty` + `twenty-worker`, DB `twenty`) |
| SearXNG | https://search.lab.internal | 200 (private metasearch) |
| Umami | https://stats.lab.internal | 307 (DB `umami`) |
| changedetection | https://watch.lab.internal | 200 (page-change watcher) |
| open-webui | https://chat.lab.internal | 200 (local `open-webui:local` build, v0.13.3) |
| whisper-asr | internal `http://whisper-asr:9000` | no vhost; local `whisper-cpp:local` build |
| phoenix | internal `http://phoenix:6006` | no vhost; LiteLLM OTel trace collector |
| tts | internal `http://tts:8880` | no vhost; Kokoro TTS (CPU), OpenAI-compatible `/v1/audio/speech`, `/health` |

Stacks: `core` (caddy, postgres, redis, uptime-kuma, vaultwarden, garage) · `work` (n8n, litellm,
ollama, browserless) · `heavy` (comfyui) · `apps/content-factory` ·
`apps/twenty` (twenty + twenty-worker) · `apps/searxng` · `apps/umami` · `apps/changedetection` ·
`apps/whisper` · `apps/phoenix` · `apps/open-webui` (local build, `open-webui:local`) · `apps/tts`
(Kokoro TTS, CPU).

Object storage: Garage v2 at `http://garage:3900`, region `garage`, bucket `apps`. MinIO was dropped
(stopped publishing images 23 Oct 2025).

## Docs map

Two root files and five topic docs. Each doc: one purpose, a one-line contents list, `##` sections
in sentence case, and a `## Related` footer. Old page names were merged in; links point at the doc,
never at a deleted file.

| Doc | Answers |
|---|---|
| `AGENTS.md` | read first: hard rules, verify commands, secrets, blockers |
| `README.md` (this file) | what exists, services + URLs, how to use it |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | how it is wired (networks, routing, data, monitoring, backups), the web-relay lane, traps, and the bare-Windows rebuild |
| [`docs/OPERATIONS.md`](docs/OPERATIONS.md) | command-by-command proof for each phase, the setup matrix (every service + the env var that enables it), and the image CVE ledger |
| [`docs/CONTENT.md`](docs/CONTENT.md) | CreatorOS Lite pipeline/approval/publish/render/report, its 2026-11 decisions, and the operator quickstart from create to go-live |
| [`docs/MEDIA.md`](docs/MEDIA.md) | cloud motion (kie/WaveSpeed/fal/Replicate), ACE-Step music, Kokoro TTS, Hedra lipsync, Real-ESRGAN upscale, and the motion/sound decisions |
| [`docs/AGENT-TOOLING.md`](docs/AGENT-TOOLING.md) | the one agent-tool manifest (MCP, skills, CLI probes, capability matrix) plus the web/desktop/Android automation suites and the `e2e.ps1` runner |

## Use it

```powershell
C:\lab\scripts\stack.ps1 status              # every stack, grouped by project + RAM per container
C:\lab\scripts\stack.ps1 list                # declared inventory (4 projects), no Docker needed
C:\lab\scripts\stack.ps1 audit               # drift: missing services, orphans, unhealthy, foreign projects
C:\lab\scripts\stack.ps1 up all              # lint, then every stack (core auto-starts at login; work/heavy are on demand)
C:\lab\scripts\stack.ps1 up core             # one group: core | work | heavy
C:\lab\scripts\stack.ps1 up twenty           # one tenant inside the apps project (scoped services)
C:\lab\scripts\sandbox-run.ps1 -Path C:\lab\apps\content-factory -Image python:3.12-slim -Command 'python -V'
                                             # untrusted/generated code: one mount, no network, no caps
C:\lab\scripts\backup-offsite.ps1 -Repo E:\restic-lab -DryRun   # restic plan; drop -DryRun to copy
```

`*.lab.internal` needs either the Caddy root CA trusted on this host (per-user) or `curl --resolve`:

```powershell
docker cp caddy:/data/caddy/pki/authorities/local/root.crt D:\lab-data\exports\root.crt
Import-Certificate -FilePath D:\lab-data\exports\root.crt -CertStoreLocation Cert:\CurrentUser\Root
```

Do **not** install that CA on phones (the CA has no Name Constraints; see `AGENTS.md`) — on phones
accept the browser warning or use `tailscale cert`. On this host, import it into
`Cert:\CurrentUser\Root` (per-user, as above), not as a machine-wide anchor.

Hostname resolution: `scripts/hosts-admin.ps1` (admin) carries 12 names for this host. The script
matches names exactly, adds the bare `lab.internal` and removes stale entries; the live file now holds
all 12 exact entries, including `127.0.0.1 lab.internal` and no `ask.lab.internal`.
`curl --resolve` and the tailnet DNS server work regardless.

## Tenant apps

| App | URL | DB | Notes |
|---|---|---|---|
| content-factory | factory.lab.internal | factory | `API_TOKEN` required on everything except `/health` and `/health/comfy`; send it as `x-api-key` (or the `cf_token` cookie set out of band; `?token=` was removed) |

Content-factory endpoints, request bodies and the operator walkthrough: `docs/CONTENT.md` → **Operator
quickstart** (API cookbook). Guards and limits for `/ingest` and the review UI: `docs/ARCHITECTURE.md`
→ content-factory API. This file lists what exists, not how to call it.

## Open work, in priority order

0. **Autopilot go-live (user):** set each brand's Buffer channel ids (`plan.buffer_channels`) or its
   text posts fail closed; turn autopilot on per brand in Brands, starting in practice mode
   (`dry_run`); optionally add `CLOUDFLARE_ACCOUNT_ID` / `CLOUDFLARE_AI_TOKEN` (free) to
   `compose/apps/content-factory/.env`. Small leftovers from
   `docs/reviews/2026-11-23-factory-web-review.md`: a Postgres-backed test for the `/api/*` SQL, and
   a check of `/app/` with real data at browser zoom and phone width.
1. **ComfyUI migration** — 2026-11-23: a fresh container's first-start `pip install` pulled
   `av` 17 / `transformers` 5 (both break ComfyUI 0.3.77); the entrypoint now caps them, and
   `--disable-pinned-memory` stops it pinning ~19 GB of the 20 GB WSL RAM (that crashed the Docker
   engine). Still open: Z-Image needs ~12 GB RAM + the whole 6 GB GPU, so it is only safe with the
   other lanes idle; `content-factory` now unloads Ollama models before each GPU job.
   Earlier — isolated 2026-11-22 (container stopped, on demand only, `basic_auth` in
   front, no host port). The image is still the abandoned ai-dock base with its CVE load; the decision
   (keep with compensating controls / rebuild on a current base / drop) is user-owned.
2. **Offsite backup — LIVE 2026-11-22.** Encrypted restic repository at `G:\My Drive\lab-restic`
   (Google Drive mount; Drive sync is the offsite leg), shipped nightly by task `lab-offsite`
   (03:30, `restic check --read-data-subset=5%` after each run). First snapshot 515.7 MiB in 12 s; a
   restore **from Drive** then passed the full drill (postgres + SQLite + secrets + bundle) in 3 s.
   The `rclone:` backend is configured but on hold: rclone's shared Google client_id is rate-limited
   and retires in 2026.
3. **Paid-lane budgets** — keys are disabled in plaintext until a budget gate exists (LiteLLM has no
   `DATABASE_URL`, so there is no spend store). Restoring a lane means decrypting the secrets archive,
   re-adding one key, and enforcing a cap first.
4. **First-run UI setup (user, or ask before touching):** open-webui admin at `chat.lab.internal`
   (`ENABLE_SIGNUP=false`, so the first account is created there), Twenty workspace/admin at
   `twenty.lab.internal`, Umami default password change at `stats.lab.internal`, first changedetection
   watch at `watch.lab.internal`.
4. **Product delivery lane** — nothing in the repo renders hosting, payments, auth or a sending
   domain; each is a user decision (see `AGENTS.md` → Blockers) and must not be stood in for locally.
5. **Remaining hardening** (each re-measured 2026-11-22): pgvector Go-stdlib critical (no fix),
   uptime-kuma 6 fixable on
   2.5.12; open-webui 4 fixable (needs a local rebuild); ComfyUI 100 fixable (migration decision is
   yours).
6. **Budgets + sandbox wrapper** — the sandbox shipped: `scripts/sandbox-run.ps1` (`docker run --rm
   --network none`, caps dropped, read-only root, one project dir mounted; verified on alpine and
   python) runs generated code off the host. Cost caps are parked on purpose: LiteLLM has no
   `DATABASE_URL`, so there is no spend store to cap, and `DEEPSEEK_API_KEY`/`GEMINI_API_KEY` are
   unset, so there are no paid calls to limit. When a cloud key lands: add a `litellm` DB +
   `DATABASE_URL`, restart litellm, then set `max_budget`.
7. **Tests**: `scripts/selftest.ps1` is the change gate (pre-push hook). Unit suites: content-factory
   pytest (1624 tests, 2026-11-23) and `apps/factory-web` Vitest (28). Still missing: tests that run
   the API's SQL against a real Postgres.
8. **Assembly lane (Remotion)** — `sfx.py` + `beat.py` shipped 2026-11-21 (detail: `docs/MEDIA.md` →
   Motion-lane sound). The open part: assembly needs Node inside the same content-factory image — decide
   it at the next rebuild. Keep both modules in that Dockerfile's `COPY` or the service crash-loops.

## Done recently (do not redo)

**Capability depth proven (2026-11-22):** RAG corpus seeded from 10 real public docs sites — **152 chunks
across 13 sources** (was 50/4), and a grounded answer works end-to-end (SQLite question → 1,565-char
answer with 5 cited sources; unrelated/uncovered questions correctly refuse). First complete CreatorOS
run through the real API: content version `7e254eda…` → image attached → approved → **rendered MP4
(h264+aac, 1080×1920, 2.7 s) at `D:\lab-data\media\content-factory\renders\7e254eda….mp4`** → captions
via `local-fast` (114 chars, 4 hashtags). Run: create → attach → approve → render → caption.

**Canary now detects a dead engine (2026-11-22):** Docker Desktop died at 09:20 with the whole stack;
nothing alerted, because Kuma lives inside Docker and the canary only proved host reachability. The
canary now requires the engine plus the six always-on `core` containers and reports `/fail` to
healthchecks otherwise. Note: a dry-run of that new path printed the ping URL once — rotate the
healthchecks check if that transcript is not private.


**Blueprint reviewed, 4 gaps closed (2026-11-22):** a 40-tool agent-lab blueprint was checked against
this lab — 30 of its tools already run here, 11 duplications rejected with reasons recorded in
`docs/AGENT-TOOLING.md`, 4 gaps adopted. Shipped: `scripts/sandbox-run.ps1` (one mount, no network
unless asked, caps dropped, read-only root; verified on `alpine` and `python:3.12-slim`),
`scripts/backup-offsite.ps1` (restic 0.20, verified end to end against a temporary repository — only
the USB drive is missing) and `scripts/canary-push.ps1` + task `lab-canary` (15 min heartbeat to
healthchecks.io; check must be set to period 15 min / grace 1 h). Cost caps parked: no `DATABASE_URL`,
no cloud keys, so there is nothing to cap yet.

**Disk + repo housekeeping (2026-11-18):** three superseded images (litellm v1.74.9, uptime-kuma
1.23.16, temporalio/server) and the unused `trivy-cache` volume removed, 6.4 GB; 3.7 GB images + 0.45 GB
build cache left on purpose. `scripts/compact-docker-disk.ps1` shrank `docker_data.vhdx` 90.74 → 47.8 GB
and `powercfg /h off` removed `hiberfil.sys` (12.8 GB) — C: free 67.7 → 139 GB; all 25 containers (then) came
back by themselves. Pre-push gate active (`.githooks`), stale `feat/service-expansion` branch deleted.
`D:\lab-data\whisper` is no longer backed up (465 MB model, re-downloadable). Do not blind-prune (Traps).

**Docs normalized (2026-11-22):** one standard for the five topic docs — H1 + one-line purpose +
inline contents + sentence-case `##` sections + `## Related` footer, no self-named wrapper headings,
no per-doc TOCs. Every `docs/*.md` reference now resolves (13 dead links from the earlier merges were
repointed) and the docs list lives only in `README.md` — `AGENTS.md` keeps "Read order", this file
keeps state/open work and points at `AGENTS.md` for rules, blockers and verify commands.

**fal + Replicate motion lanes (2026-11-21, night):** `motion.py` grew two text-to-video lanes —
`fal_video` (`Authorization: Key`, queue API, model from `FAL_MODEL`) and `replicate_video` (official
model via `/models/<owner>/<name>/predictions`, model from `REPLICATE_MODEL`) — with flat-envelope
handling, per-lane status mapping, result-URL extraction and the text-only refusal. Both are in the
provider registry (`PREFERENCE`: Modal → Kaggle → fal → kie → Replicate → WaveSpeed) and exposed by
`/creator/providers`. 1439 tests pass; image rebuilt and serving four lanes; live selftest PASS.
Keys: `FAL_KEY`, `REPLICATE_API_TOKEN` in `compose/apps/content-factory/.env`. PROVISIONAL until a
live call is verified. Docs: `docs/MEDIA.md`, `docs/OPERATIONS.md`.

**External agent packs + security (2026-11-21, later):** 32 third-party skills installed by junction
from `~/.agents/skill-sources` — Addy Osmani's 26 lifecycle skills (MIT; **three** skipped as
duplicates: `test-driven-development`, `debugging-and-error-recovery`, `using-agent-skills`) and
Strix's 9 security skills (Apache-2.0). `strix` CLI 1.7.0, `promptfoo` 0.126.0, `semgrep` 1.186.0
installed. 21st MCP (`twentyfirst`) wired but `enabled:false` until a key exists; Graphiti deferred
(reference server has no auth). Skills now 71 × 3 roots; `sync-agents.ps1 -Verify` 250 ok / 4 warn /
0 fail, `e2e.ps1 -Verify` 60 PASS / 4 WARN / 0 FAIL (Codex now gets `stitch` through
`scripts/stitch-bridge.cmd`). Official paths verified (Claude symlinks, Cursor
global roots, Codex `$HOME/.agents/skills` + `skills.max_context_tokens`). Reviewed packs and
rejections: `docs/AGENT-TOOLING.md`.

**Agent toolchain unified (2026-11-21):** one manifest `config/agents/toolchain.json` (servers, skill
roots, CLI probes, plugin-owned exceptions) + one renderer `scripts/sync-agents.ps1` + one shared
helper `scripts/lib-agent-env.ps1`. Drift removed: `shadcn` added everywhere, `rea` declared
`enabled:false` and removed from the CLI agents, duplicate real skill dirs replaced with junctions,
stray project-scope `C:\Users\basem\.mcp.json` retired, DSH origin discovered instead of the stale
hardcoded `64371`. Skills now propagate to every root a client reads (71 × 3) and both verifiers are
manifest-driven: `sync-agents.ps1 -Verify`, `e2e.ps1 -Verify` (54 PASS / 0 FAIL). `act` 0.2.98 and
`uv` 0.13.9 installed. Docs: `docs/AGENT-TOOLING.md`.

**open-webui DONE (2026-11-16):** 22nd container, `chat` live at 200. The ghcr layers never fetch here
(two large blobs loop on "Retrying"), so it is built locally as **`open-webui:local`** from the
official v0.13.3 release tarball with the project's own Dockerfile:
`compose/apps/open-webui/Dockerfile` (upstream file, two marked adaptations: source tarball instead of
build context, and `uv` from PyPI instead of the ghcr build-context mount; bases pinned to
`node:22-alpine3.20@sha256:2289fb1f…` and `python:3.12-slim-trixie@sha256:5e2bdb1b…`).
Recipe: `docker compose --project-directory C:\lab\compose\apps build open-webui` (~24 min; 4.64 GB),
then `up -d`; first boot initialises SQLite under `D:\lab-data\open-webui` (~2 min).
Same documented local-build exception as whisper. Earlier: `f48e846` hosts script exact-match + prune ·
`e608240` HANDOFF folded into the core docs and deleted ·
`d93b2c8` docs for whisper · `1f08338` whisper-asr replaced by locally built `whisper-cpp:local`
(v1.9.5, 62 crit → 1) · `71f0e7e` Vane removed (was 137 crit) · `2f7c767` service-expansion merge ·
`3b4a5a5`/`f939c82` change gate + content-factory hardening.

## Traps that still bite

- open-webui is a local build: rebuild it, never pull it — `docker compose --project-directory
  C:\lab\compose\apps build open-webui` (upstream Dockerfile + tarball in the image build, ~24 min).
  Its data dir is `D:\lab-data\open-webui` (SQLite + model cache).
- Backup excludes two re-downloadable caches on purpose: `D:\lab-data\whisper\ggml-small.bin` (465 MB)
  and `D:\lab-data\open-webui\cache` (888 MB embedding models — also the file that made the nightly tar
  die with `Cannot stat ... .gitattributes` while the container was writing it; only `webui.db` matters).
- A scheduled trigger can be missed with no failure recorded (`lab-backup` LastRunTime stuck, result 0).
  `backup-monitor` (15 min) now starts the task itself when the newest dump is >26 h and nothing is running.
- Task Scheduler windows: all lab tasks run through `conhost.exe --headless`; `-WindowStyle Hidden`
  still flashes and S4U needs admin.
- Caddy has `admin off`, so a Caddyfile change needs `docker restart caddy` (1 s), not `caddy reload`.
- n8n CLI runs need `docker exec -e N8N_RUNNERS_BROKER_PORT=5699 n8n n8n execute --id=…`.
- SearXNG reads a host-generated `D:\lab-data\searxng\settings.yml` (git holds only the template).
- Whisper image is local: rebuild it, never pull it; model at `D:\lab-data\whisper\ggml-small.bin`.
  The old `onerahmet/openai-whisper-asr-webservice` rollback image is already gone — no rollback left.
- **Never** run `docker image prune` / `docker system prune --all`: digest-pinned images
  (`ghcr.io/...@sha256`, `@sha256`-only pins) are untagged in `docker images`, so prune treats them as
  dangling and deletes anything not currently running — and re-pulling a digest is unreliable here
  (ghcr blobs throttled). `trivy-cache` is **not** stale: `scripts/scan-images.ps1` creates and uses it.
- `n8n` and `watch` are Caddy `basic_auth` gated (the same comfy/llm users). Never gate
  `/webhook/*`: that path is the documented `verify-live` contract and carries `x-verify-key` itself.
  Adding basic auth to `factory` would break every `n8n -> factory` call — do not.
- The first TLS connection to a vhost right after `docker restart caddy` can fail on Windows clients
  (schannel, no CRL in the internal CA). It is a client artifact, not a vhost fault: retry, or use
  `curl -k` / `-SkipCertificateCheck`. `lab.internal` answered 200 on every subsequent probe.
- Reclaiming disk is the *other* direction: the vhdx never shrinks on its own (it was 90.7 GB for 47.8 GB
  of data). Use `scripts/compact-docker-disk.ps1` elevated — it stops Docker Desktop, compacts, restarts,
  and every container comes back on its own (`restart: unless-stopped`).

## Rules

**`AGENTS.md` is the only rule list** (hard rules, verify commands, secrets, blockers). Read it before
changing anything; it is deliberately not summarised here.
