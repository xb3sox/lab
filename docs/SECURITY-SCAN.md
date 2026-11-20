# Image vulnerability scan — 2026-11-16 (Trivy 0.58.1)

Method: `scripts/scan-images.ps1` (pinned `aquasec/trivy:0.58.1`, cached vuln DB in the `trivy-cache` volume).
Earlier rounds pulled Docker Hub/mcr images remotely and scanned `ghcr.io/*` or locally built tags from a
`docker save` archive (registry pulls for ghcr hang here); today every image is scanned by id through the
Docker socket (see Current state). Raw JSON per image:
`D:\lab-data\reports\trivy\<stamp>\`; rolled-up current state: `D:\lab-data\reports\trivy\summary-current.json`.
Tar scans need `--timeout 30m` for multi-GB images (the Trivy default 5 min aborts a 4.9 GB archive with
`context deadline exceeded`, which silently produced an empty JSON on the first postiz attempt — always
check the JSON is non-empty before trusting a "0 findings").

## Current state (21 images: the 2026-11-15 set of 20 + `open-webui:local`)

The 20 rows below were reproduced 2026-11-15 23:16 by `pwsh -File scripts\scan-images.ps1`
(`summary-current.json` holds those 20; vane stays below as a history row only). The `open-webui:local`
row was added 2026-11-16 01:37 with the same command and the same cached DB, so the platform total
below is the 20-image total plus that one row (a full re-run of `scan-images.ps1` re-derives all 21).

Scanned by image id through the Docker socket (`trivy image --image-src docker --skip-db-update`), which is
seconds per image instead of minutes: no registry pulls, no `docker save`, DB cached in `trivy-cache`.

**Refresh 2026-11-16 08:53 — full re-scan of all 23 containers (`scripts\scan-images.ps1`):**
**158 CRITICAL (120 fixable) / 4162 HIGH over 23 images.** Round-10 then bumped umami (13 -> 0
criticals), so the current roll-up is **145 CRITICAL (107 fixable) / 4056 HIGH** — see the Round-10
section below. New rows since the 21-image set:
`content-factory:0.1.0` **1 / 0 / 281** (was 0 / 0 / 47 — the jump is the render dependency chain:
ffmpeg 7.1.5, libass9, fonts-dejavu-core from Debian 13; the single CRITICAL is no-fix libxml2) and
`tts` (Kokoro, `hwdsl2/kokoro-server@sha256:f4d8160c…`) **1 / 0 / 291** (same no-fix
`CVE-2026-6653` in libxml2). `twenty`/`twenty-worker` now count as two image rows (76 HIGH each,
0 critical). Fixable-critical owners at that scan: comfyui 90, umami 13 (round-10 bump -> **0**, see below),
uptime-kuma 9, postiz 3, open-webui 4, postgres 1. Raw JSON: `D:\lab-data\reports\trivy\20261116-0853\`; the
`summary-current.json` roll-up now holds all 23 rows. Neither new CRITICAL is fixable, and the
ffmpeg/libass HIGHs are the price of rendering on the box — a deliberate trade documented in
`docs/APP-TTS.md` / round-2 notes, not an accidental drift.

**Refresh 2026-11-21 01:14 — `content-factory:0.1.0` re-scanned alone after the motion-lane rebuild
(`sha256:417e551d…`, 1.12 GB): 1 CRITICAL (0 fixable) / 344 HIGH.** Method note: the 2026-11-18 disk
cleanup removed the `trivy-cache` volume, so `--skip-db-update` now fails with *"cannot be specified
on the first run"* — the first scan after any rebuild downloads the ~135 MB DB again (~5 min here).
That makes these numbers **not** directly comparable to the 08:53 row: the DB is 5 days newer and the
image gained the beat lane's dependency chain (`librosa` 1.0.1 → numpy 2.5.5, scipy 1.18.1,
scikit-learn 1.9.1, numba 0.68.1, llvmlite 0.50.0, soundfile, soxr, pooch, msgpack, joblib), so HIGH
went 281 → 344. The single CRITICAL is the same no-fix `CVE-2026-6653` in Debian's libxml2; **no new
fixable critical, and no new image row** — the platform roll-up in the paragraph above
(145 / 107 / 4056) was **not** re-derived, because only this one image was re-scanned. Raw JSON:
`D:\lab-data\reports\trivy\20261121-0114\content-factory.json`.

| Image | CRITICAL | fixable | HIGH | note |
|---|---:|---:|---:|---|
| `ghcr.io/ai-dock/comfyui:v2-cuda-12.1.1-base-22.04` | **106** | 90 | 1972 | ai-dock has no newer base (all 48 tags = CUDA 12.1.1 / Ubuntu 22.04); dominates the total |
| `n8nio/n8n:2.47.7` | 0 | 0 | 18 | stable channel; the 10 fixable criticals were 1.x-only |
| `louislam/uptime-kuma:1.23.17-alpine` | 9 | 9 | 122 | 1.23 is EOL; 2.5.11 measured worse (15/652) |
| `ghcr.io/gitroomhq/postiz-app` | 6 | 3 | 366 | scanned by image id; the 4.9 GB tar scan aborts |
| `pgvector/pgvector` (PG 17.12) | 4 | 1 | 140 | 3 OS criticals have no Debian 12 fix; 1 is Go stdlib in the image |
| `content-factory:0.1.0` | 1 | 0 | **344** | re-scanned 2026-11-21 01:14 by image id (`sha256:417e551d…`) after the sfx/beat rebuild; was 1 / 0 / 281 at the 08:53 scan — the +63 HIGH is the beat lane's numpy/scipy/sklearn/numba chain plus a 5-day-newer DB; the 1 CRITICAL is no-fix `CVE-2026-6653` (libxml2). Rebuilt again 2026-11-21 02:12 for the dashboard surface (`sha256:7b7e6da0…`, app code only — **same dependency set, not re-scanned**), so these numbers still describe the image |
| `litellm v1.109.1` / `caddy 2.11.9` / `ollama 0.40.16` | 0 | 0 | 3 / 2 / 3 | |
| `vaultwarden-alpine`, `browserless`, `garage`, `redis`, `temporal` | 0 | 0 | 0 | clean |
| `itzcrazykns1337/vane:full-v1.12.2-amd64` | **137** | 128 | 2110 | removed 2026-11-15 (137 CRITICAL): unmaintained, 8 GB image, worst per-GB of the new set. Row kept for history — not in the totals below |
| `whisper-cpp:local` (whisper.cpp v1.9.5, debian bookworm) | 1 | 0 | 105 | local build, scanned by image id 2026-11-15; the 1 CRITICAL is zlib `CVE-2023-45853` with no Debian fix; rebuild = `docker compose --project-directory compose/apps/whisper build`; internal-only, no vhost; model `ggml-small.bin` from `https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin` (487,601,967 B, sha256 `1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b`) at `D:\lab-data\whisper\`; the model is covered since `dir-whisper-20261116-0012.tar.gz` (446.8 MB, verified to contain `whisper/ggml-small.bin`); earlier dumps were empty |
| `open-webui:local` (open-webui v0.13.3, node 22 build + python 3.12 slim/trixie) | 13 | 4 | 381 | local build, scanned by image id 2026-11-16 (`sha256:8be40432…`; the compose-built tag `a8494b0b` has the same 21 layers, so this row covers the running container); the project's own Dockerfile from the v0.13.3 release tarball (ghcr layers never fetch here), bases pinned `node:22-alpine3.20@sha256:2289fb1f…` + `python:3.12-slim-trixie@sha256:5e2bdb1b…`; no registry digest — the documented `build:` exception, same as `content-factory:0.1.0` and `whisper-cpp:local`; the 4 fixable criticals are upstream Python pins (Authlib 1.9.0, PyJWT 2.14.0, sentence-transformers 5.6.0, unstructured 0.24.0), the other 9 are Debian 13.7 packages with no trixie fix yet (libmariadb, libxml2, chromadb); rebuild = `docker compose --project-directory compose/apps/open-webui build`; vhost `chat.lab.internal` (200), passes through Caddy only |
| `ghcr.io/umami-software/umami:3.5.0` (`@sha256:b64f40400d77…`) | **0** | 0 | 4 | bumped in round 10 (was `postgresql-v2.16` 13 / 13 / 110); v3 keeps the Postgres datasource via `@prisma/adapter-pg`; the 4 HIGH are `undici` 6.28.0 bundled in the Next.js 16 standalone build (fix line 6.28.1+, not user-replaceable) |
| `dgtlmoon/changedetection.io:0.70.3` | 4 | 0 | 127 | no fix available in this tag |
| `arizephoenix/phoenix:version-21.1.0` | 0 | 0 | 89 | internal-only |
| `twentycrm/twenty:v2.58.2` | 0 | 0 | 76 | |
| `searxng/searxng:2026.11.15-2d500cb6b` | 0 | 0 | 0 | clean |

**Platform total (round 10, after the umami bump): 145 CRITICAL (107 fixable) / 4056 HIGH over 23
images. Without ComfyUI: 39 critical (17 fixable).** The 21 rows in the table above sum to
143 / 107 / 3455; the 23-container roll-up adds the three rows that live in the 08:53 paragraph
(`content-factory:0.1.0` 1 / 0 / 281, replacing its 0 / 0 / 47 row already in the table; `tts`
1 / 0 / 291; `twenty-worker` 0 / 0 / 76) -> 143+1+1 = **145**, 107+0 = **107**,
3455-47+281+291+76 = **4056**.

Arithmetic: the 08:53 roll-up measured 158 / 120 / 4162 over 23 containers (table basis before the
umami bump: 156 / 120 / 3561 over 21 rows, reconciled by the three rows above). Round 10 measured
umami at 13 / 13 / 110 before and 0 / 0 / 4 after the bump — a delta of -13 critical, -13 fixable,
-106 HIGH: 158-13 = **145**, 120-13 = **107**, 4162-110+4 = **4056**; table basis 156-13 = **143**,
3561-110+4 = **3455**. ComfyUI-free figures: 145-106 = 39 critical, 107-90 = 17 fixable (table basis
37 / 17).

Derivation if you need to re-add a row: the pre-Vane set was 341 crit / 286 fixable / 6461 HIGH;
removing vane gives 204 / 158 / 4351, then the whisper-asr swap (62 crit / 42 fixable / 1276 HIGH ->
1 / 0 / 105) gives 143 / 116 / 3180, then open-webui's row gives 156 / 120 / 3561, then round 10
replaces the umami row (13 / 13 / 110 -> 0 / 0 / 4) to give today's 143 / 107 / 3455 on the table
basis. The expansion set
that remains is 18 CRITICAL (13 fixable) / 507 HIGH — whisper alone is 1 of those.

## ComfyUI: why it stays, and the compensating controls

ai-dock's registry only has CUDA 12.1.1 / Ubuntu 22.04 builds (`v2-*` tags, last at v0.2.7; verified
2026-11-16 over all 48 tags: only cuda 11.8.0 / 12.1.0 / 12.1.1 on 22.04), so there is no
drop-in patched base. Replacing it means a different image layout (our entrypoint upgrades ComfyUI, installs
ComfyUI-GGUF, disables cloudflared) plus Pascal-GPU verification. Compensating controls in place: `core_gpu` network (only caddy + content-factory + itself), no published
ports, `core_edge` only, behind Caddy basic auth, `cap_drop: ALL`, no Docker socket. Migration to a maintained
image is a project of its own, not a security patch.

**Round-10 attempt (2026-11-16): built, partially verified, aborted by the Docker VM memory ceiling.**
A local rebuild (`compose/heavy/comfyui-build/`, Dockerfile + constraints + smoke script + README) was
built and started: `nvidia/cuda:12.6.3-cudnn-runtime-ubuntu24.04`, Python 3.12.3, torch 2.6.0+cu126
(`arch_list` includes `sm_50/sm_60/sm_70/sm_75/sm_80/sm_86/sm_90`, Pascal `(6,1)` supported), ComfyUI
v0.3.77, GGUF/Manager/essentials pinned. **SDXL text-to-image passed** (86.2 s, peak 5211 / 6144 MiB,
841,691 B output). The **Z-Image** lane wedged the Docker Desktop 20 GB VM twice: ComfyUI 0.3.77 on torch
2.6 enables async weight offloading with a 19,003 MiB pinned-memory pool, and the 7.5 GB Qwen3-4B text
encoder on a 6 GB Pascal card pushes the VM to 19,227/20,003 MiB + full swap. Both times
`wsl --terminate docker-desktop` was required; the stack auto-recovered (restart: unless-stopped) and the
old image stayed pinned. Next step is documented in the build README: add `--disable-async-offload`
(then `--disable-pinned-memory`) and test Z-Image first with only one ComfyUI instance alive. The ledger
above intentionally keeps the current 106/90/1972 row — no candidate measurement exists.

## Decisions needed (migrations, not patches)

| Image | Why it waits |
|---|---|
| `vane` 137 crit (128 fixable) | RESOLVED 2026-11-15: removed from the platform (container, `compose/apps/vane`, `ask` vhost, hosts name, Kuma monitor). Too unmaintained to patch: last release Apr 2026, 8 GB image, fixable set is base-OS packages. |
| `whisper-asr` 62 crit (42 fixable) | RESOLVED 2026-11-15: replaced by `whisper-cpp:local` (whisper.cpp v1.9.5 built on pinned debian:bookworm-slim) -> 1 crit / 105 high. ghcr.io blobs are throttled here, so the image is built locally from a GitHub source tarball. Internal-only (no vhost). |
| `uptime-kuma` 9 fixable | 1.23 is EOL and 2.x measures worse; migrating the monitor DB buys nothing yet. |
| `pgvector` 1 fixable | Round-10 confirmed no PG 17 build can fix it: the deployed digest `b513c485…` **is** `0.8.7-pg17-bookworm`, the newest published PG 17 build (2026-11-12), and the only newer PG 17 build (`pg17-trixie`, Debian 13) still carries the same fixable `CVE-2025-68121` (Go stdlib 1.24.6 in `gosu`) while measuring 2 crit / 149 HIGH vs 4 / 140 — a base-OS change buys nothing on the fixable set and adds 9 HIGH. Needs an upstream postgres-image rebuild (gosu on Go ≥1.24.13); PG 18 would be a major-version migration. |
| `comfyui` 106 | see above. |
| `open-webui` 13 crit (4 fixable) | Upstream Python pins (Authlib, PyJWT, sentence-transformers, unstructured) — patching them means differencing the app image, and the Debian 13 criticals are no-fix. Tracked in the ledger, rebuilt from the release tarball on a base bump. |

## Round-10 (2026-11-16): postiz + open-webui already at the newest upstream release

Round-10 measured whether a bump would help here. Both images are already at their newest upstream
release, so the rows and totals above are unchanged by measurement, not by omission. Both rows were
re-scanned today with the pinned Trivy (`aquasec/trivy:0.58.1 image --image-src docker
--skip-db-update --timeout 30m`, scanned by image id, JSON size checked before parsing: 1.73 MB and
1.33 MB) and reproduce exactly — postiz 6 crit / 3 fixable / 366 HIGH, open-webui 13 / 4 / 381. Raw
JSON: `D:\lab-data\reports\trivy\20261116-1734\postiz-baseline.json` and
`D:\lab-data\reports\trivy\20261116-1740\openwebui-baseline.json`. **No total changes.**

**postiz — the pin already is the newest release.** `ghcr.io/gitroomhq/postiz-app@sha256:2ddef321724f…`
is the `linux/amd64` manifest of **v2.26.0** (tag index `sha256:875e61ac…`, identical to `latest`;
released 2026-11-13, image built 2026-11-13T18:32Z). The registry tag list is 561 tags and **nothing is
above v2.26.0**; GitHub lists no newer release. The 3 fixable CRITICALs are app dependencies bundled
inside the prebuilt image — `@sentry/nextjs` 10.56.0 (CVE-2026-114139, fix 10.75.2), `tar` 7.4.3
(CVE-2026-59873, fix 7.5.19) and the Rust `zip` 4.6.1 (CVE-2026-115905, fix 9.0.5) — so no tag can
clear them; that needs an upstream rebuild or a forked layer, i.e. a project, not a pin bump. The other
3 CRITICALs are no-fix Debian 12 packages (libsqlite3, linux-libc-dev, zlib). The rolling `main` tag
(index `sha256:b102c301…`) is a development build, not a release, and was deliberately not evaluated: it
would need a 4.9 GB pull plus full behavioural re-verification with no release notes to check. Left
unchanged; verified after the investigation: `postiz.lab.internal` 307, `/auth` 200, pm2
frontend+backend+orchestrator all `online`, 0 migration lines in 2494 log lines for the current run.

**open-webui — no newer release exists and the pins are not fixed upstream.** v0.13.3 is both the newest
GitHub tag and the newest release (2026-11-08); there is no v0.14+. The rebuild gate was "do the
requirement pins show the 4 fixable CRITICALs resolved" and they do not: upstream `main`'s
`backend/requirements.txt` is **byte-identical** to v0.13.3's (SHA256 `947F986D…` for both
`requirements.txt` and `requirements-slim.txt`) and still pins `authlib==1.7.2` (CVE-2026-96760, fix
1.9.0), `PyJWT[crypto]==2.13.0` (CVE-2026-102268, fix 2.14.0), `sentence-transformers==5.5.1`
(CVE-2026-68770, fix 5.6.0) and `unstructured==0.22.31` (CVE-2026-71428, fix 0.24.0). Upstream
dependabot proposed every one of those bumps and **all were closed, none merged** (#33516/#33483
authlib→1.9.1, #31725 pyjwt→2.15.0, #31737/#31713 sentence-transformers→6.1.0, #31760/#29359
unstructured→0.27.x, plus #27942/#27899 which proposed versions above the fix line) — the pins are
load-bearing on purpose. A multi-GB rebuild from any ref would reproduce the identical 4 fixable
CRITICALs, so it was **not attempted**. Left unchanged; `chat.lab.internal` 200, container healthy with
0 restarts, `/health` `{"status":true}`. The four CVEs are real (Authlib JWS verification bypass, PyJWT
auth bypass, sentence-transformers RCE via the import guard, unstructured SSRF in URL partitioning), but
the exposed surface is one internal single-user instance: Caddy-only ingress, `WEBUI_AUTH=true`,
`ENABLE_SIGNUP=false`, no published port. The fix has to come from an upstream release that accepts
these bumps, or from a fork — a decision, not a patch.

## Round-10 (2026-11-16): umami bumped to 3.5.0; postgres/pgvector already at the newest PG 17 build

Both scope-A images were re-scanned today with the pinned Trivy (`aquasec/trivy:0.58.1 image --image-src
docker --skip-db-update --timeout 30m --severity HIGH,CRITICAL`, scanned by image id; the JSON was
checked non-empty before parsing: 512,678 B umami baseline, 606,298 B postgres baseline, 41,720 B umami
3.5.0). Raw JSON: `D:\lab-data\reports\trivy\cve-a\baseline\{umami,postgres}.json` and
`D:\lab-data\reports\trivy\cve-a\candidates\{umami-3.5.0,umami-2.20.2,pg17-trixie}.json`.

**umami — 13 CRITICAL (13 fixable) / 110 HIGH -> 0 CRITICAL (0 fixable) / 4 HIGH.**
`ghcr.io/umami-software/umami:postgresql-v2.16@sha256:3ac884f5…` (Alpine 3.21.3, Next.js 15.0.4, built
2025-02-22) became `ghcr.io/umami-software/umami:3.5.0@sha256:b64f40400d77bcadd39cf5c62a1e368c99524ca442024f96e1133355a19a5dbc`
(Alpine 3.24.4, Next.js 16.4.2; tag published 2026-11-12). The old 13 were `CVE-2025-29927` plus four
more Next.js advisories on 15.0.4 (`CVE-2025-55182`, `CVE-2026-75604`, `GHSA-2464-fhr4-w9xw`,
`GHSA-2xp9-vwfh-vxw4`), `CVE-2026-111497` brotli-libs, `CVE-2026-31789` libcrypto3/libssl3,
`CVE-2026-9277` shell-quote and `CVE-2026-59873` tar — every one fixable, but the `postgresql-v*` line
tops out at `postgresql-v2.20.2`, re-measured today at **11 CRITICAL (11 fixable) / 147 HIGH** (Next
15.5.9), so that naming line cannot be made clean. Umami v3 dropped the datasource tag prefix: the plain
`3.x` tags are Postgres-only (`@prisma/adapter-pg` and `DATABASE_URL: postgresql://…` in upstream's own
v3.5.0 compose file), so the datasource is unchanged. GHCR pulls did work today for this image (297.6 MB,
~10 min; `docker pull` progress only looked stalled because it was piped through `Select-Object`) — the
earlier "ghcr hangs" note above was the multi-GB open-webui case.

Verified after `docker compose --project-directory compose/apps/umami up -d`: container recreated from the
pinned digest with 0 restarts; Prisma migrations applied 7 -> 27 (`All migrations have been successfully
applied`, 0 unfinished rows in `_prisma_migrations`); data preserved (1 user; a pre-upgrade dump was taken
first at `D:\lab-data\backups\pre-cve-a\umami-20261116-pre-3.5.0.dump`, 32,280 B); `/api/heartbeat` 200
`{"ok":true}` in-container; `https://stats.lab.internal/` 200 and `/login` 200 titled `Login | Umami`;
no error lines in the new container log. A `healthcheck` on `/api/heartbeat` was added so "healthy" is
observable (the v2 compose had none). One gate line had to change: v3 renders the login page at `/`
(200) where v2 redirected to `/login` (307), so `scripts/selftest.ps1`'s `stats.lab.internal` expectation
moved 307 -> 200; `scripts/lint.ps1` clean, `scripts/selftest.ps1` 8/8 PASS, `scripts/system-selftest.ps1`
8/8 PASS.

**postgres/pgvector — no bump possible; left unchanged at 4 CRITICAL (1 fixable) / 140 HIGH.**
The deployed pin `pgvector/pgvector@sha256:b513c485…` **is** `0.8.7-pg17-bookworm`, the newest published
PG 17 build (PostgreSQL 17.12, image built 2026-11-12T23:10Z; `pg17`, `pg17-bookworm` and
`0.8.7-pg17*` all resolve to that digest). The only newer PG 17 build is `pg17-trixie`
(`sha256:89947206…`, Debian 13), measured today at **2 CRITICAL (1 fixable) / 149 HIGH**: the two
bookworm OS criticals (`CVE-2025-7458` libsqlite3, `CVE-2023-45853` zlib) drop out, but `CVE-2026-6653`
libxml2 remains and — decisively — the single fixable CRITICAL `CVE-2025-68121` (Go stdlib 1.24.6 inside
`/usr/local/bin/gosu`) is identical in both images because both embed the same upstream gosu build. It
would also add 9 HIGH and move the DB to a different Debian release, so it was not deployed; PG 18
(`pg18*`) is a major-version migration, out of scope. Control evidence: `select version()` returns
`PostgreSQL 17.12 (Debian 17.12-1.pgdg12+1)` in every database (`factory`, `n8n`, `postgres`, `postiz`,
`twenty`, `umami`) and `extversion = 0.8.7` for `vector` in `factory` (`<not installed>` elsewhere, as
before).

## History — original scan before any patch

| Image | CRITICAL | of which fixable | HIGH | Note |
|---|---:|---:|---:|---|
| `n8nio/n8n:1.120.4` | 46 | 46 | 390 | **fixed in round 11**: now `1.123.96` → 10 crit / 66 high |
| `ghcr.io/berriai/litellm:v1.74.9-stable` | 20 | 20 | 177 | **fixed in round 12**: now `v1.109.1` → 0 crit / 3 high |
| `louislam/uptime-kuma:1.23.16` | 17 | 14 | 201 | **fixed in round 12**: now `1.23.17-alpine` → 9 crit / 122 high. Kuma 2.5.11 measured too (15 crit / 652 high) and rejected: no real CVE win for a schema migration |
| `caddy:2.10-alpine` | 6 | 6 | 100 | **fixed in round 11**: now `2.11.9-alpine` → 0 crit / 2 high |
| `vaultwarden/server:1.37.5` (Debian) | 4 | **0** | 168 | replaced in round 14 by the alpine variant (0 crit / 0 high) |
| `content-factory:0.1.0` (our build) | 0 | 0 | 55 → **47** | rebuilt round 13: pinned base digest + `apt-get upgrade` in the image + deps bumped (fastapi 0.163, uvicorn 0.54, psycopg 3.3.9, python-multipart 0.0.33). All remaining 47 HIGH have **no fix available** from Debian yet |
| `ghcr.io/browserless/chromium:v2.63.1` | 0 | 0 | 0 | clean |
| `ollama/ollama:0.40.16` | 0 | 0 | 3 | clean |
| `dxflrs/garage:v2.5.0`, `redis:7.4-alpine`, `temporalio/temporal` | 0 | 0 | 0 | clean |
| `ghcr.io/ai-dock/comfyui:v2-cuda-12.1.1-base-22.04` | not scanned | — | — | 8.9 GB image; `docker save` scan took >20 min, abandoned. Revisit with a registry-based scan or a CI runner |
| `pgvector/pgvector` (tar scan) | 4 | 0 | 140 (25 fixable) | 3 OS criticals have no Debian 12 fix (libsqlite3, libxml2, zlib); 1 is Go `stdlib` 1.24.6 → fixed in 1.24.13+ (inside the image, not user-replaceable) |
| `ghcr.io/gitroomhq/postiz-app` (tar scan) | unscanned | — | — | layer post-analysis aborts on the 4.9 GB archive (see current state) |

## Triage plan (one image per change, verify after each)

1. `caddy` — lowest risk, highest leverage (every service goes through it). Bump the patch tag, reload, re-run the endpoint matrix.
2. `n8n` — biggest count. Needs a stopped-stack patch bump, then `n8n-sync.ps1` + verify-live/rag-daily test runs and a DB backup beforehand.
3. `uptime-kuma` — 1.x → latest patch in the 1.x line first (2.x is a migration, separate decision).
4. `litellm` — bump to the current stable; re-run `/v1/embeddings` (RAG) and `/rag/ask`.
5. `vaultwarden` — nothing to do until upstream publishes fixes; keep pinned, re-scan monthly.
6. `content-factory` — rebuild on a newer slim base when next touched (55 HIGH are base-image packages).

Rule: never `:latest` (lint enforces pinning). Bump to a concrete tag or digest, then update the ledger.

## Applied so far (each verified after the change)

| Date | Image | From → To | Evidence |
|---|---|---|---|
| 2026-11-14 | caddy | 2.10-alpine → 2.11.9-alpine@sha256:003a9780… | 6 crit/100 high → 0 crit/2 high; all 8 vhosts 200/302/401/307 as before; tailnet route 302; signed verify webhook 200; lint: clean |
| 2026-11-14 | n8n | 1.120.4 → 1.123.96@sha256:20c9f06f… | 46 crit/390 high → 10 crit/66 high; DB dump + n8ndata volume backed up first; both workflows auto-activated; n8n-sync.ps1 says live == committed; verified webhook 200/500; rag-daily executed success and re-ingested |
| 2026-11-14 | uptime-kuma | 1.23.16 → 1.23.17-alpine@sha256:9842072171… | 17 crit/201 high → 9 crit/122 high; DB auto-migrated (Database Patch 2.0 Process); admin login 302; all 8 monitors present and beats UP; Telegram channel intact |
| 2026-11-14 | litellm | 1.74.9-stable → 1.109.1@sha256:11175975… | 20 crit/177 high → 0 crit/3 high; /health/liveliness 200 internally, embed returns 1024 dims, /rag/ask answered with a citation, Kuma reports litellm live beat: 1 200 - OK |
| 2026-11-14 | content-factory (our build) | base pinned to python:3.12-slim@sha256:5e2bdb1b…, apt-get upgrade added, deps bumped | 55 HIGH → 47 HIGH, 0 CRITICAL; every remaining HIGH is FixedVersion: none (Debian-side, nothing to apply). /health 200, unauth 401, /ingest + /rag/ask + /verify + /review all pass, full rag-regression.py 6/6 PASS |
| 2026-11-14 | vaultwarden | 1.37.5 (Debian) → 1.37.5-alpine@sha256:bbe684a0… | 4 crit/168 high → **0 crit/0 high**; same /data volume, /alive 200, /admin 200, db.sqlite3 + sa_key.pem intact |
| 2026-11-14 | scan coverage | pgvector + postiz scanned from docker save archives | pgvector: 4 crit (3 no-fix OS, 1 Go stdlib), 140 high (25 fixable); postiz: 0/0. Only comfyui remains unscanned (8.9 GB) |
| 2026-11-16 | open-webui | `ghcr.io/open-webui/open-webui:main@sha256:59b912d4…` (never pulled — ghcr blobs unreachable) → locally built `open-webui:local` (v0.13.3) | 13 crit (4 fixable) / 381 HIGH; `/health` 200 internally and through Caddy (`chat` 200, was 502), container healthy with 0 restarts, Kuma `open-webui` monitor UP by itself, lint clean, gate 8/8 PASS | 10 crit/66 high → **0 crit/18 high**; pg dump + n8ndata tar taken first and the dump verified to contain the n8n DB + workflow_entity rows; 2.x DB migrations ran clean on boot; both workflows published and `n8n-sync.ps1` says live == committed; signed webhook 200 / 500 / 401; rag-daily executed success (1/1 source ok); restore drill PASSED on the post-migration dump |
| 2026-11-16 | umami | `postgresql-v2.16@sha256:3ac884f5…` -> `3.5.0@sha256:b64f4040…` | 13 crit (13 fixable) / 110 HIGH -> **0 crit (0 fixable) / 4 HIGH** (measured, Trivy 0.58.1, JSON 512,678 B -> 41,720 B); Prisma migrations 7 -> 27 clean, 1 user preserved after a pre-upgrade `pg_dump`, `/api/heartbeat` 200 `{"ok":true}`, `stats.lab.internal` 200 + `/login` 200, 0 restarts, no error logs, healthcheck added; `selftest.ps1` vhost expectation 307 -> 200 (v3 renders login at `/`); lint clean, selftest 8/8, system-selftest 8/8 |
| 2026-11-16 | postgres/pgvector | no change — measured, no newer PG 17 build exists | deployed `b513c485…` = newest `0.8.7-pg17-bookworm`; `pg17-trixie` measured 2 crit (1 fixable) / 149 HIGH and still carries the same fixable `CVE-2025-68121` (gosu / Go 1.24.6) → not fixable safely without an upstream rebuild; PG 17.12 + `vector` 0.8.7 verified in all 6 databases |

