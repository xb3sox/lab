# CreatorOS Lite — operator quickstart

One owner, one Windows host (`C:\lab` = repo, `D:\lab-data` = data), one workspace. This is the
shortest path from nothing to a published short on the system that is actually running. Every URL,
route and JSON shape below was exercised against the live lab on 2026-11-16 (`content-factory`
healthy, `tts` healthy, `comfyui` up); calls that change the lab are marked **write** and were not
fired during verification.

Every "blocked on a key" fix is the same three steps: add the env var to
`C:\lab\compose\apps\content-factory\.env` → `docker compose --project-directory
C:\lab\compose\apps\content-factory up -d --build` → `pwsh -File C:\lab\scripts\go-live-check.ps1`
(names it lane by lane). **Publishing is real as of 2026-11-16** (`BUFFER_TOKEN` set,
`PUBLISH_DRY_RUN=0`): a due publication is posted to the matching Buffer channel (LinkedIn,
Instagram, X are connected; a channel with no Buffer connection fails closed with a clear error).
Stock is **not configured** (no `PEXELS_API_KEY`/`PIXABAY_API_KEY`); everything else is ready.

## 0. Before the first click

**Auth.** Everything except `/health` and `/health/comfy` needs `x-api-key: <API_TOKEN>` or the
`cf_token` cookie with the same value; without it you get `401 {"detail":"unauthorized"}`. The token
is in `C:\lab\compose\apps\content-factory\.env` (`API_TOKEN`) and is passed into the container by
`compose.yaml`. In a browser: DevTools → Application → Cookies → `https://factory.lab.internal` →
add `cf_token` = that value, path `/`. There is no login page (`?token=` was removed).

Load it into PowerShell without printing it:

```powershell
$env:CF_TOKEN = (docker exec content-factory printenv API_TOKEN).Trim()
$H = @{ 'x-api-key' = $env:CF_TOKEN }
```

`https://factory.lab.internal` resolves to `127.0.0.1` here and the Caddy root CA is already trusted
in `Cert:\CurrentUser\Root`, so `Invoke-RestMethod` works as-is. `curl.exe` needs `--ssl-no-revoke`
(Windows schannel cannot check revocation for the private CA):

```powershell
curl.exe -s --ssl-no-revoke -H "x-api-key: $env:CF_TOKEN" https://factory.lab.internal/creator/health
```

**Times.** Dashboard `datetime-local` fields and API `due_at` values without an offset are
**Asia/Riyadh local (UTC+3)** — `2026-11-18T09:00` is stored as `06:00Z`. An explicit offset
(`…+02:00`, `…Z`) is converted as-is, never shifted.

## 1. The 60-second version

1. Open <https://factory.lab.internal/creator> (Command Center). Counts are real rows only; a clean
   lab shows zeros: posts in pipeline, awaiting approval, scheduled, published, spend this month.
2. **Create** — "New content": title, script, channel (youtube / instagram / tiktok / linkedin / x /
   threads) → "Create for review". The version enters the pipeline with status `review`.
3. **Attach images first** — open the item page (`/creator/item/{id}`; a pipeline card's title links
   there) → "Attach an asset" with an asset id from the Assets page. A render needs ≥ 1 image.
   Do this before approving: the approval snapshot hashes title, script, channel and `asset_ids`,
   so attaching after approval invalidates it. (Stock search is the other image source but has no
   key today.)
4. **Optional** — item page: "Generate music" (brief + seconds, ACE-Step on the ComfyUI GPU; the bed
   is attached automatically) and "Generate captions" (local `local-fast` LLM, ~33–49 s, stored in
   `content_version.meta.copy`; it does not change the approval hash). Upscaling is API-only.
5. **Approve** — review card on `/creator` or `/creator/pipeline` → "Approve". The decision
   freezes the snapshot for 24 h. Edit or attach anything afterwards and scheduling answers
   `approval is missing, expired or the content changed` — press Approve again for a fresh snapshot.
6. **Render** — item page → "Queue render". Subtitles are burned in by default; "Music asset id" is
   optional. The block shows `rendering`, then the MP4 (h264 + aac, 1080×1920). Rendering is not
   gated on approval — only publishing is.
7. **Watch it** — the item page plays the MP4. File:
   `D:\lab-data\media\content-factory\renders\<content_version_id>.mp4`; URL
   `/media/renders/<content_version_id>.mp4`.
8. **Schedule** — same review card on `/creator/pipeline`: "Publish at (local time — Asia/Riyadh)" →
   Schedule. A `publication` row is created `scheduled`; the 5-minute maintenance tick dispatches
   due rows.
9. **Publish** — no button: when `due_at` passes, the dispatcher re-checks the approval and enqueues
   a `publish` job. With `PUBLISH_DRY_RUN=1` the honest dry-run adapter leaves the publication at
   `processing` with `provider_id=dryrun:…` forever — never `confirmed`. Real publishing needs
   `BUFFER_TOKEN` **and** `PUBLISH_DRY_RUN=0` plus a rebuild (section 7).

`scripts/creator-selftest.py` runs this chain (create → approve → schedule → dispatch → dry-run
publish → TTS/ffmpeg render) through the real HTTP API and deletes its own rows afterwards.

## 2. Page-by-page tour

| Page | URL | What it is for |
|---|---|---|
| Command Center | `/creator` | KPI row (pipeline, awaiting approval, scheduled, published, spend this month), "New content" form, pipeline snapshot, greyed panels. |
| Pipeline | `/creator/pipeline` | Kanban by `content_version.status` (ideation / producing / review / scheduled). Review cards carry approve/reject; an approved card gets the schedule form. |
| Approvals | `/creator/approvals` | Decision history: status, first 12 chars of `snapshot_sha256`, expires, decided, note. Expired rows cannot be decided. |
| Assets | `/creator/assets` | Provenance first: model, licence, source URL, prompt. A missing licence is labelled `not recorded`. |
| Stock | `/creator/stock` | Pexels/Pixabay search + import with licence and source page. Today: "not configured — set `PEXELS_API_KEY` / `PIXABAY_API_KEY`". |
| Cost | `/creator/cost` | Our own usage ledger: integer minor units by currency, this month + latest 40 entries. Provider invoices are not connected. |
| Report | `/creator/report` | 7- or 30-day (`?days=30`) real-row summary: pipeline, approvals, publications, settled spend, top learnings. |
| Providers | `/creator/provider-status` | All 12 lanes grouped by job with a `configured` badge read from env **names** only. Today 3 of 11 are configured. |
| Item | `/creator/item/{id}` | One version: script, approval, publications, render video, `meta.copy` captions, music metadata, and the action forms (music, attach asset, captions, render, learning note). |
| Health (JSON) | `/creator/health` | `{"ok","db","db_ok","workspace_id","schema","counts","missing","errors"}` — footer link "health JSON". |

**"not connected"** is literal: the panel has no data source in this build, so it stays dark — no
sample charts, no estimates, no placeholder numbers. The Command Center greys out Reach & followers,
Revenue, Inbox replies and Autopilot for that reason; the cost page is our ledger, not invoices.

## 3. API cookbook

All examples use `$H` from section 0. **write** = mutates the lab.

```powershell
$F = 'https://factory.lab.internal'
# 1. create content (write) -> {"content_version_id":"…"}   (a browser form post gets 303 instead)
$cid = (Invoke-RestMethod -Method Post -Uri "$F/creator/content" -Headers $H -ContentType 'application/json' `
  -Body (@{ title = 'Quickstart smoke'; script = 'One vertical short.'; channel = 'youtube' } | ConvertTo-Json)).content_version_id

# 2. approve (write; dashboard route, answers 303, not JSON)
curl.exe -s -i --ssl-no-revoke -X POST -H "x-api-key: $env:CF_TOKEN" -d "note=" "$F/creator/approve/$cid"
# HTTP/1.1 303 See Other, Location: /creator?msg=approved   (failure: ?msg=error&detail=…)

# 3. schedule (write) -> {"publication_id":"…","state":"scheduled"}
Invoke-RestMethod -Method Post -Uri "$F/creator/schedule/$cid" -Headers $H -ContentType 'application/json' `
  -Body (@{ due_at = '2026-11-18T09:00' } | ConvertTo-Json)   # local time; omit due_at = as soon as possible
# 422 {"detail":"approval is missing, expired or the content changed"} when the snapshot no longer matches

# 4. queue a render (write) -> {"job_id":"…"}
#    body: force, music_asset_id, music_brief, music_seconds (default 30), subtitles (default ON)
Invoke-RestMethod -Method Post -Uri "$F/creator/render/$cid" -Headers $H -ContentType 'application/json' `
  -Body (@{ force = $true; subtitles = $true } | ConvertTo-Json)

# 5. render status (read). Keys are always present; found=false for an unknown id.
Invoke-RestMethod -Uri "$F/creator/render/$cid" -Headers $H
# {"content_version_id","found","title","status","render","render_status","render_error",
#  "render_meta","music","subtitles","rendered","path","url"}
#  rendered:true only while meta.render is set AND the file exists; subtitles = {file,segments,chars,
#  language} or {"error":"…"} after a graceful fallback, null when disabled/never rendered.

# 6. upscale an image asset 4x (write, GPU, ~3–12 s) -> {"asset_id","file":"upscale_<id>_4x.png","width",
#    "height","seconds","model":"RealESRGAN_x4plus.pth","licence":"lab-owned","source_asset_id",
#    "source_file","reused","scale":4,"url"}   add ?force=true to re-run instead of reusing
Invoke-RestMethod -Method Post -Uri "$F/creator/upscale/6" -Headers $H

# 7. caption / hashtags / alt text (write when content_version_id is sent; ~33–49 s)
Invoke-RestMethod -Method Post -Uri "$F/creator/caption" -Headers $H -ContentType 'application/json' `
  -Body (@{ content_version_id = $cid } | ConvertTo-Json)
# -> {"content_version_id","caption","hashtags":["#…"],"alt_text","model":"local-fast"}
# send {"script":"…","channel":"x"} instead to get copy back without saving it

# 8. music bed (write, GPU: 10 s ≈ 32 s warm / ≈106 s cold; seconds 1–300)
Invoke-RestMethod -Method Post -Uri "$F/creator/music" -Headers $H -ContentType 'application/json' `
  -Body (@{ brief = 'warm lofi hip hop, 85 bpm, dusty drums'; seconds = 10 } | ConvertTo-Json)
# -> {"asset_id","file":"music_<12hex>.flac","licence","model":"ace-step-v1-3.5b","seconds","reused","url"}

# 9. publications summary (read) — exact live shape:
Invoke-RestMethod -Uri "$F/creator/publications/summary" -Headers $H
# {"scheduled":0,"dispatching":0,"processing":0,"confirmed":0,"failed":0,"unknown":0,"total":0,
#  "processing_dryrun":0,"processing_missing_provider":0,"processing_stale":0,"oldest_processing_at":null}

# 10. provider registry (read) — configured booleans and env names, never values
Invoke-RestMethod -Uri "$F/creator/providers" -Headers $H
# {"jobs":["tts","music","image","video","stock_image","stock_video","publish"],
#  "providers":[{"id","job","kind","env_required","configured","licence","cost_hint","notes"},…],
#  "stock":{…},"music":{…},"caption":{…},"upscale":{…}}
```

## 4. Where the files land

Container `/media` = `D:\lab-data\media\content-factory`.

| Path | What |
|---|---|
| `D:\lab-data\media\content-factory\renders\<cid>.mp4` | the short (h264 + aac, 1080×1920) |
| `…\renders\<cid>.png` / `<cid>.wav` / `<cid>.srt` | thumbnail, Kokoro voice, Whisper transcript burned in |
| `…\upscale_<asset_id>_4x.png` | 4x upscale |
| `…\music_<12hex>.flac` | ACE-Step bed |
| `…\stock_<provider>_<id>.<ext>` | imported stock still |
| `…\cf_*.png` | images generated by `POST /generate-image` |
| `…\tts-smoke.wav`, `…\music-smoke.flac` | old manual smoke files, safe to delete |
| `D:\lab-data\media\comfyui\{music,upscale}\` | ComfyUI scratch outputs, not deliverables |
| Postgres `factory` | `asset` rows (model/licence/source/prompt hash), `content_version.meta`, approval/publication/jobs rows |

Backups: the nightly `lab-backup` scheduled task writes `pg-*.sql.gz` (a `pg_dumpall` of every
database), volume tars, and `dir-content-factory-*.tar.gz` — a tar of the whole media directory, so
renders, upscales, music and stock are covered. Retention is 7 days, local only (no offsite copy yet).
Not backed up: `D:\lab-data\models` (SDXL, ACE-Step, Real-ESRGAN — re-downloadable) and the TTS
model-cache volume (`tts_ttsdata`, re-downloads on start).

## 5. The three verification commands

| Command | What it proves |
|---|---|
| `pwsh -File C:\lab\scripts\system-selftest.ps1` | 8 gated checks: containers healthy, `lint: clean`, change gate, CreatorOS E2E (real render, dry-run publish), provider registry, 11 schema tables, backup < 26 h, report chain. Stops at the first FAIL with exit 1; `-SkipLabGate` skips lint + change gate. |
| `pwsh -File C:\lab\scripts\go-live-check.ps1` | The 14-lane owner checklist: lane / state / env needed / next action, the dry-run warning, env-vs-registry cross-check. Advisory exit 0; `-Require buffer` (or `-Require buffer,pexels`) is a hard gate (exit 1). Today it prints `4 of 13 lanes ready` and `exit 1` for `-Require buffer`. |
| `Get-Content C:\lab\scripts\creator-selftest.py -Raw \| docker exec -i content-factory python -` | The CreatorOS end-to-end check through the real HTTP API, DB, Kokoro TTS and ffmpeg; prints `PASS` lines and `CREATOROS SELFTEST PASSED`, then deletes everything it created. It mutates the DB temporarily, so run it deliberately. |

## 6. Troubleshooting

| Symptom | Exact check | Fix |
|---|---|---|
| Render never appears | `docker exec postgres psql -U postgres -d factory -c "select kind,status,attempts,left(last_error,80) from jobs where kind='render' order by created_at desc limit 3;"`; `docker logs content-factory --tail 40` | Read `last_error`: no `asset_ids` → attach an image; TTS/whisper/ffmpeg error → check `http://tts:8880/health`, `http://whisper-asr:9000/health`, then re-queue with `{"force":true}`. A failing job gets up to 5 attempts with backoff, so fix the cause first. |
| Subtitles missing | `GET /creator/render/{cid}` → `subtitles` is `null` (disabled/never ran) or `{"error":"…"}`; check `D:\lab-data\media\content-factory\renders\<cid>.srt`; `docker exec content-factory python -c "import urllib.request;print(urllib.request.urlopen('http://whisper-asr:9000/health').read().decode())"` | Bring `whisper-asr` up, then re-render with `{"force":true}`. The MP4 is still produced when ASR/filter fails — the error is recorded, never a failed job. |
| Music slow / GPU OOM | First music after an image batch is cold (~106 s for 10 s of audio) — not a failure. Check `http://comfyui:18188/system_stats` (`vram_free`) via the content-factory container; peak measured 5.4–5.7 GB of 6 GB | Lower `seconds` (10 → 5) and/or `steps`, retry once; `POST /free {"unload_models":true,"free_memory":true}` on ComfyUI; do not restart `comfyui`. Video/image jobs evict the model on purpose. |
| Upscale "phantom" 502 | `{"detail":"upscale comfyui output file is not present under the /comfy-output mount"}` = ComfyUI answered from its execution cache; look for the reported file under `D:\lab-data\media\comfyui\upscale\` | Retry once — every request now sends a unique `SaveImage` prefix, so the next run really executes. The deployed `/app/upscale.py` already has the fix; rebuild only if that file predates it. |
| Publish stuck at `processing` | `GET /creator/publications/summary` → `processing_dryrun` > 0 means rehearsals; otherwise `docker exec postgres psql -U postgres -d factory -c "select state,provider_id,due_at from publication order by created_at desc limit 10;"` | `dryrun:` rows are honest and never confirm. For real publishing: `BUFFER_TOKEN` + `PUBLISH_DRY_RUN=0` + rebuild. Reconciliation runs each 5-minute tick; a `processing` row older than 24 h becomes `unknown` (never blind-retried). |
| Stock 503 | `curl.exe -s --ssl-no-revoke -H "x-api-key: $env:CF_TOKEN" "https://factory.lab.internal/creator/stock/search?provider=pexels&q=dog"` → `{"detail":"stock not configured: PEXELS_API_KEY"}` | Add `PEXELS_API_KEY` (and/or `PIXABAY_API_KEY`) to the content-factory `.env`, rebuild, then `go-live-check.ps1 -Require pexels`. |
| Caption 503 | `GET /creator/providers` → `caption.configured`; `503 caption lane not configured: …` means `LITELLM_URL`/`LITELLM_KEY` is missing, `502` means the local model call failed | Restore LiteLLM (`llm.lab.internal` / `http://litellm:4000`) and the keys, then retry — a call legitimately takes ~33–49 s; the dashboard flashes the error instead of a 500. |
| Dashboard 401 | `curl.exe -s --ssl-no-revoke -o NUL -w "%{http_code}" https://factory.lab.internal/creator` → `401` | Set the `cf_token` cookie (section 0) or send `x-api-key`; a blank `API_TOKEN` makes the container refuse to start by design. |

## 7. Go-live checklist (5 steps)

1. **Keys** — edit `C:\lab\compose\apps\content-factory\.env` (already holds `API_TOKEN`,
   `DB_PASSWORD`, `LITELLM_KEY`). Minimum for the full flow: `BUFFER_TOKEN` (publish) and
   `PEXELS_API_KEY` (stock). `compose.yaml` already passes every lane name through.
2. **Turn dry-run off** — add `PUBLISH_DRY_RUN=0` to the same `.env` (the compose default is
   `${PUBLISH_DRY_RUN:-1}`). Without this a token alone still stops every publication at
   `processing`.
3. **Apply** — `docker compose --project-directory C:\lab\compose\apps up -d --build content-factory`
   (a plain restart keeps the old environment).
4. **Gate** — `pwsh -File C:\lab\scripts\go-live-check.ps1 -Require buffer` must exit 0, then
   `pwsh -File C:\lab\scripts\system-selftest.ps1`.
5. **First real publish** — schedule one approved item with `due_at` now (or just wait for the next
   5-minute tick). Watch `publication.state` go `scheduled → dispatching → processing` and confirm
   `confirmed` with `external_url` after provider readback; if it lands in `unknown`, inspect the
   row's `last_error` before doing anything else — never re-upload blindly.

More detail: `docs/CREATOROS-LITE.md` (what was shipped), `docs/SETUP-MATRIX.md` (every lane and its
env var), `docs/VERIFICATION.md` (command-by-command proof), `docs/APP-TTS.md`,
`docs/APP-MUSIC.md`, `docs/APP-UPSCALE.md` (the voice, music and upscale lanes).
