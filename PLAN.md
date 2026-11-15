# PLAN — start here in a new session

Self-hosted lab on Windows 11 (`C:\lab`, branch `main`, data `D:\lab-data`). This file is the
continuation plan; `AGENTS.md` holds the rules, `README.md` the service list, `docs/ARCHITECTURE.md`
the wiring, `docs/VERIFICATION.md` the proof commands, `docs/SECURITY-SCAN.md` the CVE ledger,
`docs/RUNBOOK.md` the bare-Windows rebuild.

## State at handoff (verified 2026-11-15, re-verify before trusting)

- 21 containers in 12 stacks, none unhealthy; only Caddy publishes ports.
- 13 Caddy sites, **12 live vhosts**: `lab` 200, `kuma` 302, `vault` 200, `n8n` 200, `factory` 401,
  `postiz` 307, `llm` 401, `comfy` 401, `twenty` 200, `search` 200, `stats` 307, `watch` 200.
  `chat` = **502 by design** (open-webui image never pulled).
- 15 Uptime Kuma monitors; `open-webui` is DOWN on purpose. Watchdog: Kuma liveness + backup
  freshness/failure + all Caddy vhosts (except `chat`).
- CVEs: **143 CRITICAL (116 fixable) / 3180 HIGH** over 20 images. ComfyUI alone is 106/1972.
- n8n 2.47.7, three active workflows (`error-handler`, `verify-live`, `rag-daily`), publish-based sync.
- Hosts file: 13 exact entries; stale `ask.lab.internal` pruned by the fixed `scripts/hosts-admin.ps1`.
- RDP scoped to the tailnet (`100.64.0.0/10`); WARP must stay off.

## Done recently (do not redo)

`f48e846` hosts script exact-match + prune · `e608240` HANDOFF folded into the core docs and deleted ·
`d93b2c8` docs for whisper · `1f08338` whisper-asr replaced by locally built `whisper-cpp:local`
(v1.9.5, 62 crit → 1) · `71f0e7e` Vane removed (was 137 crit) · `2f7c767` service-expansion merge ·
`3b4a5a5`/`f939c82` change gate + content-factory hardening.

## Open work, in priority order

1. **FIRST TASK OF THE NEXT SESSION — open-webui is the only missing service.** `chat` is **502** and
   stays 502 until this lands (22nd container; its Kuma monitor stays DOWN meanwhile). ghcr.io blob
   fetches are throttled to ~7 MB/min from this host (Docker and crane both stall; gcr.io, Docker Hub,
   GitHub and Hugging Face are fast), so this is **two scoped options — pick one, neither is started**:
   a. **Deferred pull.** Prerequisite: ghcr blob throughput must be back to normal, so test it first —
      `docker pull` a small ghcr image and watch the MB/s. **Abort below 30 MB/s**: at ~7 MB/min a
      digest-pinned blob restarts from zero after every stall, which is the dead end this replaces.
      Retry only when the test passes: `docker pull ghcr.io/open-webui/open-webui:main@sha256:59b912d4…`
      — the compose file already pins that digest, so nothing else changes.
   b. **Local build** (no ghcr blobs; same shape as whisper's `whisper-cpp:local`). Expected work: add
      `compose/apps/open-webui/Dockerfile` — multi-stage, node build of the app from its GitHub
      release tarball on a pinned Docker Hub base (e.g. `node:22-bookworm-slim@sha256:…`), then a slim
      runtime stage serving the app on 8080 — then point `compose/apps/open-webui/compose.yaml` at
      `image: open-webui:local` + `build:` and keep `container_name: open-webui`. Budget **~30–60 min
      CPU** for the build. (A locally built image has no registry digest; lint exempts it, same
      documented exception as whisper/content-factory in `docs/SECURITY-SCAN.md`.)
   Either way, then: `docker compose --project-directory C:\lab\compose\apps\open-webui up -d`, create
   the admin in the UI, keep `ENABLE_SIGNUP=false`, verify
   `docker exec caddy wget -qO- http://open-webui:8080/health`, add `chat` to `scripts/selftest.ps1`
   and `scripts/kuma-watchdog.ps1`, and let the Kuma monitor turn green by itself.
2. **ComfyUI image** — 106 CRITICAL on the abandoned ai-dock base, still answers without auth on
   `core_gpu`. Real migration, needs a plan; compensating controls are documented in SECURITY-SCAN.
3. **First-run UI setup (user, or ask before touching):** Twenty workspace/admin at
   `twenty.lab.internal`, Umami default password change at `stats.lab.internal`, first changedetection
   watch at `watch.lab.internal`, Vane is gone (its `ask` hostname was removed).
4. **Kuma host-death canary** — every monitor lives on the host it watches; an external push/heartbeat
   (healthchecks.io/UptimeRobot) is the only way to notice a dead PC. Needs a free account (user).
5. **Offsite backup** — restic to a rotated USB drive; blocked on the user providing the drive.
6. **Remaining hardening** (small, each with a check): kuma 1.23 → 2.x decision, pgvector Go-stdlib
   critical (no fix), Postiz 6 crit (3 fixable), uptime-kuma 9 fixable.
7. **Tests**: the gate (`scripts/selftest.ps1`, 8 checks) is the only regression net; API-level pytest
   is still missing.
8. **Repo housekeeping — done, keep it that way**: `git config core.hooksPath` points at `.githooks`
   (pre-push gate active) and the stale `feat/service-expansion` branch is deleted. Disk hygiene is
   deliberate: 13.5 GB reclaimable in images/build cache — do not blind-prune (see Traps).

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

- `chat` 502 and the DOWN `open-webui` monitor are expected until the image exists.
- Task Scheduler windows: all lab tasks run through `conhost.exe --headless`; `-WindowStyle Hidden`
  still flashes and S4U needs admin.
- Caddy has `admin off`, so a Caddyfile change needs `docker restart caddy` (1 s), not `caddy reload`.
- n8n CLI runs need `docker exec -e N8N_RUNNERS_BROKER_PORT=5699 n8n n8n execute --id=…`.
- SearXNG reads a host-generated `D:\lab-data\searxng\settings.yml` (git holds only the template).
- Whisper image is local: rebuild it, never pull it; model at `D:\lab-data\whisper\ggml-small.bin`.
- Delete the old `onerahmet/openai-whisper-asr-webservice` image (4.9 GB rollback) once confident.
- **Never** run `docker image prune` / `docker system prune --all`: digest-pinned images
  (`ghcr.io/...@sha256`, `@sha256`-only pins) are untagged in `docker images`, so prune treats them as
  dangling and deletes anything not currently running — and re-pulling a digest is unreliable here
  (ghcr blobs throttled). The old `onerahmet` whisper image is rollback until deleted on purpose.
