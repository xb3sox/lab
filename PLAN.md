# PLAN — start here in a new session

Self-hosted lab on Windows 11 (`C:\lab`, branch `main`, data `D:\lab-data`). This file is the
continuation plan; `AGENTS.md` holds the rules, `README.md` the service list, `docs/ARCHITECTURE.md`
the wiring, `docs/VERIFICATION.md` the proof commands, `docs/SECURITY-SCAN.md` the CVE ledger,
`docs/RUNBOOK.md` the bare-Windows rebuild.

## State at handoff (verified 2026-11-16, re-verify before trusting)

- 23 containers in 4 compose projects (core, work, heavy, apps), none unhealthy; only Caddy publishes ports.
- 13 Caddy sites, **13 live vhosts**: `lab` 200, `kuma` 302, `vault` 200, `n8n` 200, `factory` 401,
  `postiz` 307, `llm` 401, `comfy` 401, `twenty` 200, `search` 200, `stats` 307, `watch` 200,
  `chat` 200 (open-webui, locally built).
- 18 Uptime Kuma monitors, all UP including `open-webui`, `tts`, `factory-worker` (worker liveness,
  push) and `backup-freshness` (push). Host tasks: `lab-backup`, `lab-backup-monitor`,
  `lab-worker-watchdog`, `lab-kuma-watchdog`, `lab-dns`.
- CVEs: **145 CRITICAL (107 fixable) / 4056 HIGH** over 23 images (refresh 2026-11-16 17:50). Rounds:
  umami 13→0 (v3.5.0), postiz/open-webui already newest upstream (0 change), pgvector has no newer
  PG17 build. Remaining fixable owners: ComfyUI 90 (local rebuild blocked by Docker VM memory, see
  `compose/heavy/comfyui-build/README.md`), uptime-kuma 9 (1.23 EOL), postiz 3, open-webui 4,
  postgres 1.
- n8n 2.47.7, three active workflows (`error-handler`, `verify-live`, `rag-daily`), publish-based sync.
- Hosts file: 13 exact entries; stale `ask.lab.internal` pruned by the fixed `scripts/hosts-admin.ps1`.
- RDP scoped to the tailnet (`100.64.0.0/10`); WARP must stay off.

## Done recently (do not redo)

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

## Open work, in priority order

1. **ComfyUI image** — 106 CRITICAL on the abandoned ai-dock base, still answers without auth on
   `core_gpu`. Real migration, needs a plan; compensating controls are documented in SECURITY-SCAN.
2. **First-run UI setup (user, or ask before touching):** open-webui admin at `chat.lab.internal`
   (`ENABLE_SIGNUP=false`, so the first account is created there), Twenty workspace/admin at
   `twenty.lab.internal`, Umami default password change at `stats.lab.internal`, first changedetection
   watch at `watch.lab.internal`.
3. **Kuma host-death canary** — every monitor lives on the host it watches; an external push/heartbeat
   (healthchecks.io/UptimeRobot) is the only way to notice a dead PC. Needs a free account (user).
4. **Offsite backup** — restic to a rotated USB drive; blocked on the user providing the drive.
5. **Remaining hardening** (small, each with a check): kuma 1.23 → 2.x decision, pgvector Go-stdlib
   critical (no fix), Postiz 6 crit (3 fixable), uptime-kuma 9 fixable, open-webui 381 HIGH / 13 crit.
6. **Tests**: the gate (`scripts/selftest.ps1`, 8 checks) is the only regression net; API-level pytest
   is still missing.
7. **Motion lane — shipped 2026-11-21** (`docs/MOTION-LANE.md`): `sfx.py` (Openverse audio) and
   `beat.py` (beat grid) are live in the rebuilt image (`content-factory:0.1.0` @ `sha256:417e551d…`,
   +~490 MB for librosa; the sfx half needs none of it). Rebuild with `docker compose
   --project-directory C:\lab\compose\apps up -d --build content-factory` — the umbrella `apps`
   project; from `compose\apps\content-factory` it is a different project and the name clashes.
   Both modules must stay in that Dockerfile's `COPY` (without it the service crash-loops). Next:
   refresh this image's row in `docs/SECURITY-SCAN.md` (the trivy cache was pruned 2026-11-18, so the
   first scan after a rebuild downloads the DB instead of `--skip-db-update`), then the assembly
   lane is Remotion, which needs Node in the same image — decide that with the rebuild.
8. **Repo housekeeping — done, keep it that way**: `git config core.hooksPath` points at `.githooks`
   (pre-push gate active) and the stale `feat/service-expansion` branch is deleted. Disk hygiene is
   deliberate: 2026-11-18 removed the three superseded images (litellm v1.74.9, uptime-kuma 1.23.16,
   temporalio/server) and the unused `trivy-cache` volume, 6.4 GB; left 3.7 GB images + 0.45 GB build
   cache — do not blind-prune (see Traps). `D:\lab-data\whisper` is no longer backed up (465 MB model,
   re-downloadable). Then 2026-11-18 host-space pass: `scripts/compact-docker-disk.ps1` (elevated) shrank
   `docker_data.vhdx` 90.74 → 47.8 GB, hibernation off (`powercfg /h off`) removed `hiberfil.sys`
   12.8 GB — C: free 67.7 → 139 GB. All 25 containers returned by themselves after the restart.

## Blocked on the user

- Tailscale console: ACLs + device approval + MFA (the edge is reachable by any tailnet device).
- Postiz platform developer apps → channel connect.
- DeepSeek/Gemini keys → `compose/work/.env`, then restart `litellm`.
- USB drive for offsite restic.
- ComfyUI migration decision (drop, keep with compensating controls, or invest).

## Verify before/after any change

```powershell
C:\lab\scripts\lint.ps1          # invariants: caddy-only, caps, digest pins, networks, secrets
C:\lab\scripts\selftest.ps1      # gate: lint, compose, containers, n8n drift, vhosts, auth, RAG, backup
docker compose --project-directory C:\lab\compose\<stack> config --quiet
C:\lab\scripts\backup.ps1        # after schema changes, then C:\lab\scripts\restore-drill.ps1
```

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
  (ghcr blobs throttled).
- Reclaiming disk is the *other* direction: the vhdx never shrinks on its own (it was 90.7 GB for 47.8 GB
  of data). Use `scripts/compact-docker-disk.ps1` elevated — it stops Docker Desktop, compacts, restarts,
  and every container comes back on its own (`restart: unless-stopped`).
