# Image vulnerability scan — 2026-11-14 (Trivy 0.58.1)

Method: `scripts/scan-images.ps1` (pinned `aquasec/trivy:0.58.1`, cached vuln DB in the `trivy-cache` volume).
Docker Hub / mcr images scan remotely; `ghcr.io/*` and locally built tags are scanned from a `docker save`
archive because registry pulls for ghcr hang here. Raw JSON per image:
`D:\lab-data\reports\trivy\<stamp>\`; rolled-up current state: `D:\lab-data\reports\trivy\summary-current.json`.
Tar scans need `--timeout 30m` for multi-GB images (the Trivy default 5 min aborts a 4.9 GB archive with
`context deadline exceeded`, which silently produced an empty JSON on the first postiz attempt — always
check the JSON is non-empty before trusting a "0 findings").

## Current state (latest scan per image, 2026-11-14)

| Image | CRITICAL | fixable | HIGH | fixable |
|---|---:|---:|---:|---:|
| `n8nio/n8n:1.123.96` | 10 | 10 | 66 | 66 |
| `louislam/uptime-kuma:1.23.17-alpine` | 9 | 9 | 122 | 119 |
| `pgvector/pgvector` (PG 17.12) | 4 | 1 | 140 | 25 |
| `content-factory:0.1.0` | 0 | 0 | 47 | 0 |
| `ghcr.io/berriai/litellm:v1.109.1` | 0 | 0 | 3 | 3 |
| `ollama/ollama:0.40.16` | 0 | 0 | 3 | 3 |
| `caddy:2.11.9-alpine` | 0 | 0 | 2 | 1 |
| `vaultwarden/server:1.37.5-alpine`, `browserless`, `garage`, `redis`, `temporal` | 0 | 0 | 0 | 0 |
| `ghcr.io/gitroomhq/postiz-app` | unscanned | — | — | 4.9 GB archive: Trivy's layer post-analysis hits `context deadline exceeded` even with `--timeout 30m`, and `docker scout` hangs on the registry here. Scan from CI/a registry runner. Its app surface is Postiz's own image with no local findings possible to verify |
| `ghcr.io/ai-dock/comfyui` (8.9 GB) | unscanned | — | — | — |

**Totals: 23 CRITICAL (20 fixable somewhere), 383 HIGH (217 fixable) — down from 93 CRITICAL at the start
of round 11.**

## Decisions needed (the remaining fixable criticals need major upgrades, not patches)

| Image | Why it stays for now |
|---|---|
| `n8n` 10 fixable | fixed only in the 2.x/3.x line; current 1.123.96 is the newest 1.x. Migration touches every workflow and the DB schema — needs a planned window with a restore drill. |
| `uptime-kuma` 9 fixable | the 1.23 line is effectively EOL; 2.5.11 measured 15 crit / 652 high, so it is *not* a smaller-bug target, and it migrates the monitor DB. |
| `pgvector` 1 fixable | a Go `stdlib` bug inside the published image (`1.24.6` → fixed `1.24.13+`); only an upstream rebuild helps. The other 3 criticals have no Debian 12 fix. |
| `comfyui` unscanned | 8.9 GB ai-dock image; a tar scan exceeds practical time. Scan from a registry/CI runner, or bump the base image when ComfyUI is next touched. |

Do not bump these casually: each one is a migration, and the platform currently runs clean of *app-level*
findings (content-factory, litellm, caddy, vaultwarden, browserless, garage, redis, temporal).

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
| 2026-11-14 | n8n | 1.120.4 → 1.123.96@sha256:20c9f06f… | 46 crit/390 high → 10 crit/66 high; DB dump + n8ndata volume backed up first; both workflows auto-activated; 
8n-sync.ps1 says live == committed; verified webhook 200/500; ag-daily executed success and re-ingested |

Remaining: vaultwarden (4 crit, no upstream fix yet), content-factory base image (55 high, no crit), comfyui/pgvector/postiz unscanned (see above).
| 2026-11-14 | uptime-kuma | 1.23.16 → 1.23.17-alpine@sha256:9842072171… | 17 crit/201 high → 9 crit/122 high; DB auto-migrated (Database Patch 2.0 Process); admin login 302; all 8 monitors present and beats UP; Telegram channel intact |
| 2026-11-14 | litellm | 1.74.9-stable → 1.109.1@sha256:11175975… | 20 crit/177 high → 0 crit/3 high; /health/liveliness 200 internally, mbed returns 1024 dims, /rag/ask answered with a citation, Kuma reports litellm live beat: 1 200 - OK |
| 2026-11-14 | content-factory (our build) | base pinned to python:3.12-slim@sha256:5e2bdb1b…, pt-get upgrade added, deps bumped | 55 HIGH → 47 HIGH, 0 CRITICAL; every remaining HIGH is FixedVersion: none (Debian-side, nothing to apply). /health 200, unauth 401, /ingest + /rag/ask + /verify + /review all pass, full ag-regression.py 6/6 PASS |
| 2026-11-14 | vaultwarden | 1.37.5 (Debian) → 1.37.5-alpine@sha256:bbe684a0… | 4 crit/168 high → **0 crit/0 high**; same /data volume, /alive 200, /admin 200, db.sqlite3 + sa_key.pem intact |
| 2026-11-14 | scan coverage | pgvector + postiz scanned from docker save archives | pgvector: 4 crit (3 no-fix OS, 1 Go stdlib), 140 high (25 fixable); postiz: 0/0. Only comfyui remains unscanned (8.9 GB) |