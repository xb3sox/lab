# APP-LIPSYNC — Hedra-class talking-head lane (PROVISIONAL, unverified)

Talking-head video for content-factory: one **image asset + one audio asset → one MP4**, sent to a
Hedra-class API and copied back into `MEDIA`. This is the seventh recommended lane and the only one
in the setup matrix that had no code path before round 7.

> **Status: PROVISIONAL — never called live from this host.**
> There is no `HEDRA_API_KEY` in this lab. The HTTP shape below is transcribed from Hedra's public
> documentation and is exercised **only against faked responses** in `test_lipsync.py`. The adapter
> fails closed without the key, is labelled `provisional: true` in `describe()`, and every registry
> note says so. Do **not** trust an output, a price or a latency number from this lane until the
> first live call has been run and the shape recorded in [First call](#first-call-how-to-verify-the-provisional-shape).

| Item | Value |
|---|---|
| Provider | Hedra (Character-3 talking head); any compatible proxy via `HEDRA_API_URL` |
| Adapter | `C:\lab\apps\content-factory\lipsync.py` (+ `test_lipsync.py`, 94 tests) |
| Registry | `providers.hedra_lipsync` — job `lipsync`, kind `api`, licence `lab-owned`, cost hint `~$0.05-0.15/s of output` |
| Auth | `x-api-key: $HEDRA_API_KEY` — **the key is never printed, logged, or stored in a row** |
| Required env | `HEDRA_API_KEY` (the lane is unavailable without it) |
| Optional env | `HEDRA_API_URL` (default `https://api.hedra.com/web-app/public`), `MEDIA_DIR` |
| Model | `character-3` (default; any slug accepted via the `model=` argument) |
| Inputs | image asset: PNG/JPEG/WebP ≤ 25 MiB; audio asset: WAV/MP3/FLAC ≤ 100 MiB |
| Output | `MEDIA/lipsync_<image_asset_id>_<audio_asset_id>.<ext>`, MP4 unless the provider says otherwise |
| Ledger | `usage_entry` row: `kind='other'`, `unit='second'`, `quantity=audio seconds`, `provider='hedra'`, `model=<model>` |
| Provenance | `asset.model=<model>`, `licence='lab-owned'`, `prompt='lipsync of asset <image> with audio <audio>'`, `prompt_sha256` set, `source_url=NULL` |
| New container / port / package | none |

## What it does

`lipsync.generate(asset_id, audio_asset_id, model="character-3", force=False)`:

1. fails closed if `HEDRA_API_KEY` is blank — **before** touching Postgres or the network;
2. loads both legacy `asset` rows and resolves their files under `MEDIA` (no traversal, no absolute
   paths), then sniffs the bytes: the image must be PNG/JPEG/WebP, the audio WAV/MP3/FLAC. The file
   name on the row is not trusted;
3. computes the source-audio length when it can (WAV byte rate, FLAC `STREAMINFO`; MP3 → 0, see
   [Limits](#limits-and-known-gaps));
4. returns an existing generated asset without any network call when a row for the same
   provenance prompt + model already points at an existing
   `lipsync_<image>_<audio>.<ext>` file (`force=True` bypasses this);
5. uploads both files to `POST {HEDRA_API_URL}/assets` (one multipart `file` part each), creates the
   video with `POST {HEDRA_API_URL}/generations`, polls `GET {HEDRA_API_URL}/generations/{id}` every
   5 s up to 900 s, then downloads the finished video and writes it atomically into `MEDIA`;
6. records the asset row + provenance + `usage_entry` in **one transaction**. A failure before that
   transaction never inserts a row; a persistence failure removes the freshly written file (a
   pre-existing file is kept).

The chat/route caller gets:
`{asset_id, file, seconds, model, reused, url, licence, source_asset_id, audio_asset_id, elapsed_seconds, provisional}`
where `seconds` is the source-audio length (the billed quantity, 0 when unknown) and
`elapsed_seconds` is wall time (0.0 on an idempotent reuse).

## API shape assumed (documented, **not yet observed**)

| Step | Method + URL | Request assumed | Response fields the adapter reads |
|---|---|---|---|
| upload image/audio | `POST {HEDRA_API_URL}/assets` | `multipart/form-data`, single part `file` (filename `cf_lipsync_<image\|audio>_<asset_id>.<ext>`, correct `Content-Type`) | `id` or `asset_id` (string, bounded) |
| create generation | `POST {HEDRA_API_URL}/generations` | JSON `{"type":"video","ai_model":"<model>","start_keyframe_id":"<uploaded image id>","audio_id":"<uploaded audio id>"}` | `id` or `generation_id` |
| poll | `GET {HEDRA_API_URL}/generations/{id}` | `x-api-key` header | `status` — pending: `queued`/`pending`/`processing`/`running`/`created`/`submitted`/`in_progress`; done: `complete`/`completed`/`success`/`succeeded`/`ready`; error: `error`/`failed`/`failure`/`cancelled`/`canceled`; error reason from `error`/`error_message`/`failure_reason`/`message`/`detail` |
| download | `GET <video URL from the completed generation>` | no `x-api-key` header (the key never leaves the API host) | body bytes; `Content-Type` picks the extension |

Download URL keys accepted: flat `url`, `video_url`, `download_url`, `output_url`, or the same keys
inside `result` / `output` / `asset` / `video`. Only `http(s)` URLs without embedded credentials are
accepted. A redirect that leaves the host of the request is refused **before the body is read**, on
API calls and on the download alike.

These nine assumptions are exactly what could be wrong:

1. base URL / path prefix (`/web-app/public`, `/assets`, `/generations`);
2. header name `x-api-key`;
3. multipart field name `file` (no extra `type` field is sent);
4. upload response id key (`id` / `asset_id`);
5. generation request body keys (`type`, `ai_model`, `start_keyframe_id`, `audio_id`);
6. generation response id key (`id` / `generation_id`);
7. status vocabulary (see table above — unknown values fail fast instead of polling for 15 min);
8. result URL key/location;
9. `character-3` as the model id and the `~$0.05-0.15/s` price.

If a live call differs, fix the corresponding helper (`_provider_id` call sites, `_create_generation`,
`_generation_status`, `_download_url`) and its test — the mapping is deliberately concentrated in
five small functions so a shape fix is a few lines, not a rewrite.

## Environment and `describe()`

```python
HEDRA_API_KEY = ...                                  # required; blank = lane unavailable
HEDRA_API_URL = "https://api.hedra.com/web-app/public"  # optional; default shown
```

`describe()` (what `/creator/providers` returns under `lipsync`) reports booleans and env **names**
only, plus a **host-only** endpoint:

```json
{
  "provider": "hedra",
  "job": "lipsync",
  "configured": false,
  "endpoint": null,
  "env_required": ["HEDRA_API_KEY"],
  "api_url_env": "HEDRA_API_URL",
  "default_api_url": "https://api.hedra.com/web-app/public",
  "default_model": "character-3",
  "licence": "lab-owned",
  "provisional": true,
  "poll_deadline": 900.0,
  "poll_interval": 5.0,
  "request_timeout": 120.0,
  "download_timeout": 300.0,
  "max_image_bytes": 26214400,
  "max_audio_bytes": 104857600,
  "max_output_bytes": 268435456,
  "notes": "Hedra API shape documented from public docs; first live call must be verified before trusting"
}
```

With the key present it also reports `endpoint` as `https://api.hedra.com` for the default base (no
path, no query, no credentials — the URL is reduced to `scheme://host[:port]`).

## First call: how to verify the provisional shape

Nothing below has been run in this lab yet; it is the procedure the owner/lead should follow **once**
a key exists. Never paste the key into a shell command that gets logged; use the host environment or
the compose `.env` (gitignored, ACL-locked).

### 0. Wire the key (lead, outside this module)

`compose/apps/content-factory/compose.yaml` currently passes 13 owner keys and **not** this one.
Add to the `environment:` block:

```yaml
      HEDRA_API_KEY: ${HEDRA_API_KEY:-}
      HEDRA_API_URL: ${HEDRA_API_URL:-https://api.hedra.com/web-app/public}
```

and put `HEDRA_API_KEY=...` in `C:\lab\compose\apps\content-factory\.env`. The Dockerfile must also
carry the module (`COPY ... lipsync.py ./`). Then rebuild:

```powershell
docker compose --project-directory C:\lab\compose\apps\content-factory up -d --build
docker exec content-factory python -c "import lipsync, json; print(json.dumps(lipsync.describe(), indent=2))"
# expect: "configured": true, "endpoint": "https://api.hedra.com", "provisional": true
```

### 1. Raw probe (one generation — the cheapest way to see the real shape)

Run from inside `content-factory` (no `curl` in the image) against one approved image and one short
WAV under `/media`. It prints only key names, ids and statuses — never the key:

```powershell
@'
import json, os, time, urllib.request, uuid

BASE = os.environ.get("HEDRA_API_URL", "https://api.hedra.com/web-app/public").rstrip("/")
KEY = os.environ["HEDRA_API_KEY"]          # header only, never printed
IMG, AUD = "/media/<approved-image>.png", "/media/<short-voice>.wav"

def upload(path):
    boundary = "----probe" + uuid.uuid4().hex
    body = b"\r\n".join([
        f"--{boundary}".encode(),
        f'Content-Disposition: form-data; name="file"; filename="{os.path.basename(path)}"'.encode(),
        b"Content-Type: application/octet-stream", b"",
        open(path, "rb").read(), f"--{boundary}--".encode(), b""])
    req = urllib.request.Request(BASE + "/assets", data=body, method="POST",
        headers={"x-api-key": KEY,
                 "Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())

image, audio = upload(IMG), upload(AUD)
print("uploaded image keys:", sorted(image))
print("uploaded audio keys:", sorted(audio))
image_id = image.get("id") or image.get("asset_id")
audio_id = audio.get("id") or audio.get("asset_id")

req = urllib.request.Request(BASE + "/generations", method="POST",
    data=json.dumps({"type": "video", "ai_model": "character-3",
                     "start_keyframe_id": image_id, "audio_id": audio_id}).encode(),
    headers={"x-api-key": KEY, "Content-Type": "application/json"})
with urllib.request.urlopen(req, timeout=120) as r:
    generation = json.loads(r.read())
print("generation keys:", sorted(generation))
gid = generation.get("id") or generation.get("generation_id")

for _ in range(180):
    time.sleep(5)
    req = urllib.request.Request(BASE + "/generations/" + str(gid),
                                 headers={"x-api-key": KEY})
    with urllib.request.urlopen(req, timeout=120) as r:
        polled = json.loads(r.read())
    print("status:", polled.get("status"), "keys:", sorted(polled))
    if str(polled.get("status")).lower() in ("complete", "completed", "success", "error", "failed"):
        print("result url present:", any(k in polled for k in
              ("url", "video_url", "download_url", "output_url")) or
              any(isinstance(polled.get(k), dict) for k in ("result", "output", "asset", "video")))
        break
'@ | docker exec -i content-factory python -
```

Record the observed key names/statuses here (date, id shapes, first-call wall time, price shown by
the provider). If any differs from the table above, patch the adapter and its test before using the
lane. **This probe spends one generation; nothing else does.**

### 2. The module path (real persistence)

After the shape is confirmed (and only on a non-client asset):

```powershell
docker exec content-factory python -c "import lipsync, json; print(json.dumps(lipsync.generate(<image asset id>, <audio asset id>)))"
```

Expect `{"asset_id": <new id>, "file": "lipsync_<image>_<audio>.mp4", "seconds": <audio seconds>, "model": "character-3", "reused": false, ...,
"provisional": true}`. Then check, from the host:

```powershell
Get-ChildItem D:\lab-data\media\content-factory\lipsync_*           # the MP4
docker exec postgres psql -U postgres -d factory -c "select id, file, model, licence, prompt_sha256 from asset where file like 'lipsync_%'"
docker exec postgres psql -U postgres -d factory -c "select kind, unit, quantity, provider, model from usage_entry where provider='hedra'"
```

A second identical call must return `"reused": true` with **no** network request (watch the
`lipsync:` log line count) and `elapsed_seconds: 0.0`.

## Cost expectation

Listed as `~$0.05–0.15/s of output` (provider list price; unverified). That is roughly:

| Output length | Estimated cost |
|---|---|
| 10 s | $0.50 – $1.50 |
| 15 s | $0.75 – $2.25 |
| 30 s | $1.50 – $4.50 |

**There is no spending guard in the code.** The ledger records the audio seconds *after* a successful
call; a generation the provider still bills after an adapter error/timeout is not recorded. Treat the
lane as paid-API territory: use it deliberately, not as a retry loop. `POLL_DEADLINE` is 900 s; the
adapter never resubmits a generation on timeout or on an unknown status, so a single user action can
produce at most one generation per call.

## Integration (lead)

1. `main.py` — import + route (returns JSON; body field `audio_asset_id`, optional `force`):

```python
import lipsync as creator_lipsync


@app.post("/creator/lipsync/{asset_id}")
async def creator_lipsync_generate(asset_id: int, request: Request):
    """Talking-head video from one image asset + one audio asset (Hedra, provisional)."""
    is_json = "application/json" in request.headers.get("content-type", "")
    raw = await request.json() if is_json else dict(await request.form())
    payload = raw if isinstance(raw, dict) else {}
    try:
        audio_asset_id = int(str(payload.get("audio_asset_id") or "").strip())
    except (TypeError, ValueError):
        raise HTTPException(400, "audio_asset_id is required (an integer asset id)")
    force = str(payload.get("force") or "").lower() in ("1", "true", "yes", "on")
    try:
        return creator_lipsync.generate(asset_id, audio_asset_id, force=force)
    except creator_lipsync.LipsyncUnavailable as exc:
        raise HTTPException(
            503, f"lipsync lane not configured: {', '.join(exc.env_names) or 'HEDRA_API_KEY'}"
        )
    except creator_lipsync.LipsyncAssetError as exc:
        raise HTTPException(400, str(exc))
    except creator_lipsync.LipsyncRequestError as exc:
        raise HTTPException(502, str(exc))
```

2. `/creator/providers` — add `"lipsync": creator_lipsync.describe()` next to `"upscale"`.
3. Dockerfile — add `lipsync.py` to the `COPY main.py db.py ... ./` line.
4. compose — the two env lines from step 0 above.
5. Registry — already done: `providers.py` has `hedra_lipsync`, `"lipsync"` in `JOBS`, and
   `"lipsync": ("hedra_lipsync",)` in `PREFERENCE`; `providers.pick("lipsync")` fails closed naming
   `HEDRA_API_KEY` and returns the entry once the key is present.

This lane is deliberately **not** a `jobs` handler: one call can poll for up to 900 s, longer than
`jobs.py`'s 300 s watchdog, so it is a route call (FastAPI runs `def` routes in a worker thread).
The HTTP client/proxy in front of content-factory may time out before the provider does; the remote
job is then still running and the adapter has no resumable lookup for it (see Limits).

## Security and data-handling rules kept by the adapter

* fail closed without the key; the key travels only in `x-api-key` to the configured API host, is
  never sent to the download host, and is scrubbed from every error message (`***`);
* all URLs are `http(s)`; error text is reduced to `scheme://host[:port]/path` (no query strings,
  no credentials); no redirect may leave the host a request was sent to;
* source files must stay under `MEDIA` (path traversal, absolute paths and symlink escapes resolve
  outside the root and are refused); sizes are capped (25 MiB image, 100 MiB audio, 256 MiB result);
  response bodies are read with a hard byte cap, never trusting `Content-Length`;
* types are sniffed from magic bytes, so a `.png` row pointing at a WAV is refused before upload;
* no shell, no `subprocess`, no argv, no new dependency (stdlib `urllib` only); no DDL; every SQL
  statement is parameterized; `asset` is the legacy table without `workspace_id`, and the
  `usage_entry` write carries the single workspace id; the API key never appears in a row or log.

**Client media:** no client footage, client face or client voice may be uploaded to this lane until
the owner approves the provider's terms (and any required data-processing terms) for that use. The
lane is for lab-owned assets only; every output is recorded `licence='lab-owned'` because the owner
holds the inputs, but the provider's terms govern commercial use.

## Limits and known gaps

* **Unverified** (above): treat the first output as a probe, not a deliverable.
* Audio length is only derived for WAV (exact, from the RIFF `fmt `/`data` chunks) and FLAC (from
  `STREAMINFO`). MP3 reports `quantity=0` deliberately — frame-accurate duration would need a scan
  or a new dependency, and an invented number in the cost ledger is worse than an honest zero.
* No budget cap and no per-day spend limit; nothing rate-limits the lane.
* No resumable generation: a timeout kills the adapter's result even if the provider completes the
  job; calling again pays again.
* The route can hold a worker thread for up to ~15 minutes; the proxy in front may time out first.
* `width`/`height` are not extracted from the MP4 (no new dependency), so the asset row leaves them
  null.
* `scripts/go-live-check.ps1` and `docs/SETUP-MATRIX.md` predate this lane: the go-live script's
  lane table does **not** include `hedra_lipsync` yet, so it will not gate on this key until the lead
  adds it.

## Tests

Hermetic stdlib `unittest` — psycopg stubbed before `db` imports, fake `urlopen` for every HTTP call
(upload, generation, poll, download, errors, foreign redirects), fake DB, temp `MEDIA`, real PNG/WAV/
FLAC fixtures, injected clock/sleep:

```powershell
cd C:\lab\apps\content-factory
python -m unittest test_lipsync test_providers -v   # Ran 145 tests ... OK
python -m unittest test_lipsync -v                  # Ran 94 tests ... OK
python -m unittest discover -p "test_*.py"          # Ran 1152 tests ... OK (skipped=6)
```

Coverage highlights: fail-closed key handling before DB/network; env/URL validation; `describe()`
shape, host-only endpoint and no secret values; asset resolution (missing row/file, traversal, magic
bytes, caps, empty); WAV/FLAC duration parsing plus the honest MP3 `None`; both multipart uploads;
the documented generation body; poll loop success/error/unknown/deadline; download URL extraction,
extension choice, bounded read, key-free request and foreign-redirect refusal; asset + provenance +
`usage_entry` transaction; idempotent reuse and `force`; cleanup on DB failure; parameterized
workspace-scoped SQL; no DDL; key/URL-scrubbed errors; no import-time network call.

## Rollback

```powershell
# generated media (only files this lane wrote)
Get-ChildItem 'D:\lab-data\media\content-factory' -Filter 'lipsync_*' | Remove-Item -Force
# DB rows: usage ledger first, then the assets it created
docker exec postgres psql -U postgres -d factory -c "delete from usage_entry where provider='hedra'"
docker exec postgres psql -U postgres -d factory -c "delete from asset where file like 'lipsync_%'"
# module + tests + doc
Remove-Item 'C:\lab\apps\content-factory\lipsync.py','C:\lab\apps\content-factory\test_lipsync.py','C:\lab\docs\APP-LIPSYNC.md' -Force
# remove the hedra_lipsync record from providers.py (+ "lipsync" in JOBS/PREFERENCE) and its tests
# remove HEDRA_API_KEY / HEDRA_API_URL from compose/apps/content-factory (compose + .env)
docker compose --project-directory C:\lab\compose\apps\content-factory up -d --build
```

No container, network, port or package was added, so nothing else has to be undone. Rows inserted by
this lane are exactly the ones with `asset.file like 'lipsync_%'` and `usage_entry.provider='hedra'`.
