# APP-MOTION — Cloud motion lane (kie Kling 3.0, WaveSpeed Seedance 2.5, fal, Replicate — PROVISIONAL)

Text-to-video and image-to-video for content-factory: one **prompt** (and, for image-to-video, one
explicit public **image_url**) becomes one MP4 downloaded into `MEDIA`, recorded as an asset with
provenance and a cost **estimate** in `usage_entry`.

> **Status: PROVISIONAL — never called live from this host.**
> None of `KIE_API_KEY`, `WAVESPEED_API_KEY`, `FAL_KEY` or `REPLICATE_API_TOKEN` has been used from
> this lab, so none of the four lanes has **ever made a paid call**. Every request shape below is
> transcribed from the providers' public documentation and exercised **only against faked responses**
> in `test_motion.py`. Each lane fails closed without its key, reports `provisional: true` in
> `describe()`, and must not be trusted for price, latency or output quality until the first live call
> has been run and recorded in [First call](#first-call-how-to-verify-the-provisional-shape). Nothing
> here claims a verified integration.

| Item | Value |
|---|---|
| Adapters | `C:\lab\apps\content-factory\motion.py` (+ `test_motion.py`) |
| Provider ids | `kling_kie` (kie.ai Kling 3.0), `seedance_wavespeed` (WaveSpeedAI Seedance 2.5), `fal_video` (fal queue), `replicate_video` (Replicate official model) |
| Registry | `providers.kling_kie` / `seedance_wavespeed` / `fal_video` / `replicate_video` |
| Auth | kie/WaveSpeed/Replicate: `Authorization: Bearer <key>`; fal: `Authorization: Key <key>`; **never printed, logged, or stored in a row** |
| Required env | one of `KIE_API_KEY`, `WAVESPEED_API_KEY`, `FAL_KEY`, `REPLICATE_API_TOKEN` (per lane; blank = that lane unavailable) |
| Optional env | `KIE_API_URL`, `WAVESPEED_API_URL`, `FAL_API_URL` (default `https://queue.fal.run`), `REPLICATE_API_URL` (default `https://api.replicate.com/v1`), `FAL_MODEL`, `REPLICATE_MODEL`, `MEDIA_DIR` |
| Models | kie `kling-3.0/video`; WaveSpeed `bytedance/seedance-2.5/{text,image}-to-video`; fal = `FAL_MODEL` (default `fal-ai/kling-video/v2.5-turbo/pro/text-to-video`); Replicate = `REPLICATE_MODEL` (default `google/veo-3-fast`, must be `owner/name`) |
| Inputs | text prompt (all lanes); prompt + **public image URL** (kie, WaveSpeed only — fal/Replicate are text-to-video only) |
| Output | `MEDIA/motion_<provider>_<sha256[:16]>.<ext>` (MP4 unless the provider says otherwise) |
| Ledger | `usage_entry`: `kind='other'`, `unit='second'`, `quantity=<requested seconds>`, `reserved_minor=<estimate>`, `settled_minor=0`, `provider=<provider id>`, `model=<model id>` |
| Provenance | `asset.licence='lab-owned'`, `asset.model=<model id>`, `asset.prompt=<prompt or "motion of asset <id>">`, `asset.source_url=NULL` |
| New container / port / package | none (stdlib `urllib` only) |

## What it does

`motion.generate(provider, *, prompt=None, image_asset_id=None, image_url=None, seconds=5,
resolution="720p", force=False)`:

1. validates the provider id, seconds, resolution, prompt and `image_url` (pure checks; a caller
   error raises `ValueError`/`MotionAssetError`);
2. **refuses a local-only still** for the image-to-video path with a clear `MotionAssetError`
   (see [The image-visibility constraint](#the-image-visibility-constraint)); text-to-video uses
   the prompt alone;
3. fails closed with `MotionUnavailable` when that provider's key is blank — **before** touching
   Postgres or the network;
4. loads the `image_asset_id` row (if given), resolves the file under `MEDIA` and sniffs it
   (PNG/JPEG/WebP, ≤ 25 MiB). The bytes are **only** validated locally; they are never sent;
5. computes a sha256 request hash (provider + model + prompt + image input + seconds + resolution)
   and returns an existing generated asset without any network call when a row with the same
   prompt + model already points at a `motion_<provider>_<hash>.<ext>` file under `MEDIA`
   (`force=True` bypasses this);
6. submits the job with the provider-specific documented call, polls with a 5 s interval up to a
   900 s deadline, then downloads the finished video (no API key sent to the result host) and
   writes it atomically into `MEDIA`;
7. records the asset row + provenance + `usage_entry` in **one transaction**. A failure before that
   transaction never inserts a row; a persistence failure removes the freshly written file (a
   pre-existing file is kept).

The route caller gets:
`{asset_id, file, provider, model, mode, prompt, image_asset_id, image_url_host, seconds,
resolution, reused, url, licence, cost_estimate_minor, cost_estimate_note, request_hash,
elapsed_seconds, provisional}`
where `cost_estimate_minor` is an integer minor-unit **estimate** (`ceil(seconds × documented
rate)`), `image_url_host` is the host of the caller-supplied public still (never the full signed
URL), and `elapsed_seconds` is wall time (`0.0` on an idempotent reuse).

## Research log (what was actually read, 2026-11-16)

Every fact below comes from these public pages; no key was used for any of them.

| Source | URL | What it gave |
|---|---|---|
| kie Market docs home | https://docs.kie.ai/ | navigation, "Market" unified jobs API |
| kie Kling 3.0 model page (OpenAPI YAML) | https://docs.kie.ai/market/kling/kling-3-0 and https://docs.kie.ai/market/kling/kling-3-0.md | submit endpoint, model id, full `input` schema, response/error codes, callback schema |
| kie Get Task Details (OpenAPI YAML) | https://docs.kie.ai/market/common/get-task-detail and https://docs.kie.ai/market/common/get-task-detail.md | poll endpoint, task states, `resultJson`/`failCode`/`failMsg`, retention, error handling |
| kie Base64 File Upload (OpenAPI YAML) | https://docs.kie.ai/file-upload-api/upload-file-base-64 and https://docs.kie.ai/file-upload-api/upload-file-base-64.md | documented upload bridge (base64/data-URL accepted there, not in the model call) |
| kie Kling 3.0 price page | https://kie.ai/kling-3-0 | per-resolution credit/second prices and the $-converted list prices |
| WaveSpeed REST API | https://wavespeed.ai/docs/rest-api | base URL, Bearer auth, submit/result envelopes, status table |
| WaveSpeed Get Result | https://wavespeed.ai/docs/get-result | result endpoint, status handling, `outputs`/`error` |
| WaveSpeed errors/retries/timeouts | https://wavespeed.ai/docs/errors-retries-timeouts | retry guidance, terminal statuses, "do not retry the submit" |
| WaveSpeed Seedance 2.5 T2V model | https://wavespeed.ai/docs/docs-api/bytedance/seedance-2.5/text-to-video | endpoint, T2V parameters, resolution set |
| WaveSpeed Seedance 2.5 I2V model | https://wavespeed.ai/docs/docs-api/bytedance/seedance-2.5/image-to-video | endpoint, I2V parameters, **per-resolution price table** |
| WaveSpeed Seedance 2.5 landing page | https://wavespeed.ai/seedance-2-5-api | endpoint family, "from $0.90 / 5 s at 480p" |
| WaveSpeed Upload Files API | https://wavespeed.ai/docs/upload-files-api and https://wavespeed.ai/docs/upload-files | upload-ticket + PUT flow, legacy multipart upload, 200 MB/100 MB caps, 7-day retention |
| WaveSpeed Base64 Output | https://wavespeed.ai/docs/base64-output | `enable_base64_output` is **output-only** (no base64 input) |

## Documented API facts

### kie.ai — Kling 3.0 (`kling_kie`)

| Step | Method + URL | Documented request | Documented response the adapter reads |
|---|---|---|---|
| submit | `POST https://api.kie.ai/api/v1/jobs/createTask` | JSON `{"model":"kling-3.0/video","input":{...}}`; header `Authorization: Bearer <key>`, `Content-Type: application/json` | body `{"code":200,"msg":"success","data":{"taskId":"task_kling-3.0_1765187774173"}}` |
| poll | `GET https://api.kie.ai/api/v1/jobs/recordInfo?taskId=<id>` | Bearer header | body `{"code":200,"msg":...,"data":{"taskId","model","state","resultJson","failCode","failMsg",...}}` |
| result | `GET <the finished video URL>` (provider CDN, no Bearer header) | — | MP4 bytes; `Content-Type` picks the extension |

Kling 3.0 `input` fields (from the OpenAPI document):

| Field | Type | Required | What we send |
|---|---|---|---|
| `prompt` | string, ≤ 2,500 chars | required when `multi_shots` is false | the prompt |
| `image_urls` | array of URI strings | optional | `[image_url]` for image-to-video only (1 URL = first frame) |
| `sound` | boolean | **required** | `false` (audio costs more in std/pro) |
| `duration` | string enum `"3"`–`"15"` | **required** | `str(seconds)` |
| `aspect_ratio` | `16:9` / `9:16` / `1:1` | optional when `image_urls` is given; "for text-to-video, set it explicitly" | `"16:9"` for text-to-video, omitted for image-to-video (auto from the still) |
| `mode` | `std` / `pro` / `4K` | **required** | `720p`→`std`, `1080p`→`pro`, `4k`→`4K` |
| `multi_shots` | boolean | **required** | `false` |
| `multi_prompt`, `kling_elements` | arrays | optional | not used in this round |

Task states (Get Task Details): `waiting` → `queuing` → `generating` → `success` | `fail`. The
adapter treats unknown states as a shape error (fails fast) and also accepts the callback's
`success`/`fail` spellings. Errors are returned with **HTTP 200**; the real status is the body
`code` (`200` OK, `401`, `402`, `404`, `422`, `429`, `433`, `455`, `500`, `501`, `505`) and `msg`
carries the reason. `resultJson` is a **JSON string** that must be parsed again; for video it is
`{"resultUrls": ["https://...mp4"]}`. `failCode`/`failMsg` explain a `fail` state. Generated files
are kept for 14 days. Some video tasks take longer than 10 minutes (a `408` timeout code exists).

### WaveSpeedAI — Seedance 2.5 (`seedance_wavespeed`)

| Step | Method + URL | Documented request | Documented response the adapter reads |
|---|---|---|---|
| submit (text) | `POST https://api.wavespeed.ai/api/v3/bytedance/seedance-2.5/text-to-video` | JSON model parameters; `Authorization: Bearer <key>` | `{"code":200,"message":"success","data":{"id":"task-abc123","status":"created","urls":{"get":".../predictions/task-abc123/result"}}}` |
| submit (image) | `POST https://api.wavespeed.ai/api/v3/bytedance/seedance-2.5/image-to-video` | same, plus `image` | same |
| poll | `GET https://api.wavespeed.ai/api/v3/predictions/<id>/result` | Bearer header | `{"code":200,"message":"success","data":{"id","status","outputs":["https://..."],"timings":{...}}}` |
| result | `GET <the finished video URL>` (provider CDN, no Bearer header) | — | MP4 bytes |

Seedance 2.5 parameters (from the model docs):

| Field | T2V | I2V | What we send |
|---|---|---|---|
| `prompt` | required | required | the prompt |
| `image` | — | required, start-image **URL** | `image_url` (image-to-video only) |
| `duration` | optional, 4–30 s, default 5 | same | `int(seconds)` |
| `resolution` | optional `480p`/`720p`/`1080p`/`4k`, default `720p` | same | canonical resolution |
| `generate_audio` | optional, default `true` | same | `false` (motion plate for our own mix) |
| `aspect_ratio`, references, `last_image` | optional | optional | not used in this round |

Status values: `created`, `processing`, `completed`, `failed`, `cancelled`, `timeout`, `deleted`.
The docs say: return `outputs` on `completed`; stop and report on the four failure statuses;
"any other status: keep polling"; wait at least 2 s between result reads; **do not auto-retry the
submit** (a dropped submit may still have been created and billed). The result error reason is in
`data.error` (the docs' sample code uses `result.get("error") or status`).

### The image-visibility constraint (the reason this lane looks the way it does)

This lab is **Tailscale-only**: a locally generated still in `MEDIA` has no address the provider
can fetch. Both providers' model calls take **URLs**, not base64/data-URI images:

* kie Kling 3.0 `input.image_urls` is `array[string format: uri]` — URL strings only;
* WaveSpeed Seedance 2.5 `image` is "Start image URL"; `enable_base64_output` exists but it is an
  **output** option (and cannot be combined with webhooks) — there is no base64 input.

So the image-to-video path **requires an explicit, caller-supplied public `image_url`**:

* `image_asset_id` alone → `MotionAssetError`: *"image-to-video via kling_kie needs an explicit
  public image_url: kling_kie fetches the image itself and does not accept base64/data-URI input,
  and this lab is Tailscale-only, so local asset 6 is not reachable… no public URL is invented for
  a local file…"*; no DB row is read and no network call happens;
* `image_asset_id` + `image_url` → the asset is validated under `MEDIA` (type/size, for provenance
  and sane input), the **public URL is what the provider receives**, the local bytes stay local;
* `image_url` alone → accepted, but a prompt is required (we will not invent a description);
* **text-to-video works from the prompt alone** on both providers.

Both platforms do document an **upload API** that would turn local bytes into a fetchable URL — kie
`POST https://api.kie.ai/api/file-base64-upload` (base64/data-URL in, `data.downloadUrl` on a
`tempfile.redpandaai.co` host, deleted after 24 h) and WaveSpeed
`POST https://api.wavespeed.ai/api/v3/media/uploads` (ticket → `PUT` to storage → `data.download_url`,
7-day retention; legacy multipart `POST /api/v3/media/upload/binary`). **They are deliberately not
wired in this provisional round:** that would add a second unverified API surface, send local
client-relevant bytes to third-party storage, and quietly break the "no invented public URL" rule.
A locally generated still therefore cannot be animated by this lane today without the operator
publishing it at a public URL. That is a documented limitation, not a hidden one.

## Assumptions where the docs are ambiguous (all marked PROVISIONAL in code)

1. **kie submit envelope shape.** The OpenAPI *schema* for `createTask` nests `code`/`msg`/`taskId`
   under `data`, while the example and the Get Task Details document use a top-level
   `code`/`msg`/`data.taskId`. The adapter requires a top-level `code` and accepts the task id from
   `data.taskId`, `data.task_id`, `data.id` or `data.prediction_id`.
2. **kie error transport.** "Errors are returned with HTTP 200; check `code`" — the adapter checks
   the body `code` on every response, and also treats a non-2xx HTTP status as a typed failure.
3. **kie result URL.** Assumed `JSON.parse(resultJson).resultUrls[0]`; fallbacks accepted are
   `data.response.resultUrls`, flat `url`/`video_url`/`download_url`/`output_url` and nested
   `result`/`output`/`asset`/`video.url`.
4. **kie resolution mapping.** Our interface has one `resolution` knob; Kling's is `mode`. We map
   `720p`→`std`, `1080p`→`pro`, `4k`→`4K` and **refuse `480p`** for `kling_kie` because Kling 3.0
   documents no `480p` mode.
5. **kie text-to-video aspect ratio.** The interface has no aspect-ratio knob, so text-to-video is
   sent with `aspect_ratio: "16:9"`; image-to-video omits it (docs: auto-adapt to the image).
6. **kie duration type.** Kling documents `duration` as a **string** enum (`"3"`…`"15"`), so the
   adapter sends `str(seconds)`; WaveSpeed documents seconds as a number, so it sends an int.
7. **WaveSpeed unknown statuses.** The docs explicitly say to keep polling for "any other status",
   so the adapter does exactly that (bounded by the 900 s deadline). That is deliberately different
   from kie, whose state vocabulary is closed and where an unknown state fails fast.
8. **WaveSpeed failure detail key.** Documented sample code reads `data.error`; the adapter also
   accepts `message`/`detail`/`failure_reason` in case the result schema differs.
9. **No retries.** WaveSpeed recommends exponential backoff on `429`/`5xx`; this adapter makes one
   attempt per poll (and never retries the submit) so a caller cannot silently multiply spend. A
   transient poll error therefore fails the call; the provider task may still finish remotely.
10. **Deadline vs provider guidance.** WaveSpeed says not to impose an overall deadline and kie says
    some video tasks exceed 10 minutes; the lab spec fixes a **900 s** deadline. The adapter stops
    watching at 900 s and says so (it does not resubmit); the task id is in the error message.
11. **Silent options.** `sound=false`, `multi_shots=false` (Kling requires both fields; sound costs
    more) and `generate_audio=false` (WaveSpeed's default is `true`) are fixed choices, not
    user-facing knobs, so a motion clip is a silent plate for our own TTS/music mix.
12. **Model id recorded in provenance.** kie: `kling-3.0/video`. WaveSpeed: the called endpoint id
    (`bytedance/seedance-2.5/text-to-video` or `.../image-to-video`), which is also part of the
    idempotency key. `describe()` reports WaveSpeed's base model `bytedance/seedance-2.5`.
13. **Prices.** We send no reference videos and no audio, so the estimate uses the documented
    no-audio / output-only list rates (see below). Actual billing may differ (credit-pack
    discounts, 1080p/4K tiers, reference-video billing).

## Cost expectation (documented list prices; **estimate only**)

The adapter records `ceil(seconds × rate)` **integer minor units** in `usage_entry.reserved_minor`
and leaves `settled_minor = 0`: it is a budget estimate, not a charge. No code in this app bills.

### kie.ai Kling 3.0 (no audio, from https://kie.ai/kling-3-0)

| `mode` | Documented list price | 5 s estimate | 10 s estimate |
|---|---:|---:|---:|
| `std` (720p), `sound=false` | 15.1 credits/s ≈ **$0.0755/s** | 38 ¢ | 76 ¢ |
| `pro` (1080p), `sound=false` | 20.2 credits/s ≈ **$0.101/s** | 51 ¢ | 101 ¢ |
| `4K` (either audio) | 75.5 credits/s ≈ **$0.3775/s** | 189 ¢ | 378 ¢ |

With audio, the published rates are $0.1135/s (720p) and $0.151/s (1080p); 4K is the same with or
without audio. kie notes its prices are about 10% below Kling's official pricing and that bonus
credits on high-tier top-ups lower the effective price by about 10%.

### WaveSpeedAI Seedance 2.5 (output-only, from the I2V model price table)

| `resolution` | Documented list price | 5 s estimate | 10 s estimate |
|---|---:|---:|---:|
| `480p` | $0.90 / 5 s = **$0.18/s** | 90 ¢ | 180 ¢ |
| `720p` (our default) | $1.80 / 5 s = **$0.36/s** | 180 ¢ | 360 ¢ |
| `1080p` | $4.50 / 5 s = **$0.90/s** | 450 ¢ | 900 ¢ |
| `4k` | $9.00 / 5 s = **$1.80/s** | 900 ¢ | 1800 ¢ |

**Correction to our earlier research:** the `$0.18/s` WaveSpeed figure is the **480p floor**, not
the 720p price. The registry (`providers.py`, untouched by this module) still says `$0.07/s` for
`kling_kie` and `$0.18/s` for `seedance_wavespeed`; those are rounded/floor hints. The adapter's
`describe().cost_hint` and estimate use the documented per-resolution table above.

There is **no budget cap and no spending guard** in the code. A successful generation is recorded
after the fact; a generation the provider still bills after an adapter error/timeout is not
recorded. Treat this lane as paid-API territory: one call = at most one submit, and a 5 s 720p
Kling clip is ≈ $0.38, a 5 s 720p Seedance clip ≈ $1.80.

## Environment and `describe()`

The compose file already forwards both keys (empty by default):

```yaml
      KIE_API_KEY: ${KIE_API_KEY:-}
      WAVESPEED_API_KEY: ${WAVESPEED_API_KEY:-}
```

`KIE_API_URL` / `WAVESPEED_API_URL` are optional; the documented defaults are used when unset.
`describe(provider)` reports booleans, env **names**, a **host-only** endpoint and the supports
matrix — never a value:

```json
{
  "provider": "kling_kie",
  "configured": false,
  "endpoint": null,
  "env_required": ["KIE_API_KEY"],
  "model": "kling-3.0/video",
  "cost_hint": "$0.0755/s at 720p std / $0.101/s at 1080p pro / $0.3775/s at 4K, without sound (list price; estimate only)",
  "provisional": true,
  "notes": "PROVISIONAL: kie.ai Kling 3.0 shape from https://docs.kie.ai/market/kling/kling-3-0 ...",
  "supports": {"text_to_video": true, "image_to_video": true, "image_base64": false}
}
```

With the key present, `endpoint` becomes `https://api.kie.ai` (or `https://api.wavespeed.ai`) —
`scheme://host[:port]` only, no path, no query, no credentials. Both lanes report
`image_base64: false` because that is what the docs support.

## First call: how to verify the provisional shape

Nothing below has been run in this lab. It is the procedure the owner/lead should follow **once**
a key exists. Never paste a key into a shell command that gets logged; use the compose `.env`
(gitignored, ACL-locked). Each probe spends real money exactly once.

### 0. Wire the code and the key (lead, outside this module)

1. `Dockerfile` — add `motion.py` to the `COPY main.py db.py ... ./` line (the image currently does
   not carry the module).
2. `main.py` — the import + route from [Integration](#integration-lead) below, and optionally the
   `/creator/providers` entry.
3. `C:\lab\compose\apps\content-factory\.env` — put `KIE_API_KEY=...` and/or
   `WAVESPEED_API_KEY=...` (the compose `environment:` block already forwards both).
4. Rebuild and check the report:

```powershell
docker compose --project-directory C:\lab\compose\apps up -d --build content-factory
docker exec content-factory python -c "import motion, json; print(json.dumps(motion.describe('kling_kie'), indent=2))"
# expect: "configured": true, "endpoint": "https://api.kie.ai", "provisional": true
```

### 1. Raw probe — text-to-video, the cheapest way to see the real shape

Run inside `content-factory` (no `curl` in the image). It prints key names/statuses only, never the
key. This is the **cheapest** probe: kie 5 s 720p std (`≈ $0.38`), WaveSpeed 5 s 480p (`≈ $0.90`).
Start with **one** provider, then record what differs from the tables above.

```powershell
@'
import json, os, time, urllib.request

PROVIDER = os.environ.get("MOTION_PROBE", "kling_kie")
PROMPT = "A slow dolly shot across a sunlit workshop; no text, no people."

if PROVIDER == "kling_kie":
    base, key = os.environ.get("KIE_API_URL", "https://api.kie.ai").rstrip("/"), os.environ["KIE_API_KEY"]
    submit_url = base + "/api/v1/jobs/createTask"
    submit_body = {"model": "kling-3.0/video", "input": {
        "prompt": PROMPT, "sound": False, "duration": "5", "mode": "std",
        "multi_shots": False, "aspect_ratio": "16:9"}}
else:
    base = os.environ.get("WAVESPEED_API_URL", "https://api.wavespeed.ai/api/v3").rstrip("/")
    key = os.environ["WAVESPEED_API_KEY"]
    submit_url = base + "/bytedance/seedance-2.5/text-to-video"
    submit_body = {"prompt": PROMPT, "duration": 5, "resolution": "480p",
                   "generate_audio": False}

def call(method, url, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())

submitted = call("POST", submit_url, submit_body)
print("submit keys:", sorted(submitted), "code:", submitted.get("code"), "msg:", submitted.get("msg") or submitted.get("message"))
data = submitted.get("data") or {}
task_id = data.get("taskId") or data.get("id")
print("task id:", task_id)

for attempt in range(180):
    time.sleep(5)
    if PROVIDER == "kling_kie":
        polled = call("GET", base + "/api/v1/jobs/recordInfo?taskId=" + task_id)
        state = (polled.get("data") or {}).get("state")
    else:
        polled = call("GET", base + "/api/v3/predictions/" + task_id + "/result")
        state = (polled.get("data") or {}).get("status")
    print(attempt, "state:", state, "code:", polled.get("code"))
    if str(state).lower() in ("success", "completed", "fail", "failed", "cancelled", "timeout", "deleted"):
        print("data keys:", sorted((polled.get("data") or {}).keys()))
        break
'@ | docker exec -i -e MOTION_PROBE=kling_kie content-factory python -
```

Record in this file: date, provider, task id shape, exact response `code`/`msg` fields, the state
vocabulary as observed, the result-URL field path, wall time to completion, and the price shown by
the provider. If any differs from the tables above, patch the corresponding small helper
(`_kling_submit` / `_seedance_submit`, `_poll`, `_kling_state` / `_seedance_state`,
`_kling_result_url` / `_seedance_result_url`) and its test **before** using the lane.

### 2. Image-to-video probe (only with a public still)

Publish one lab-owned still at a public HTTPS URL you control, then feed the **same** file as
`image_asset_id` and its public URL as `image_url`. The provider fetches the URL; the local file is
only validated. Do this on a lab-owned asset, never client footage (see below).

### 3. The module path (real persistence)

After the shape is confirmed:

```powershell
# text-to-video (kie, 5 s, 720p std ≈ $0.38)
docker exec content-factory python -c "import motion, json; print(json.dumps(motion.generate('kling_kie', prompt='a slow dolly across a sunlit workshop')))"
# image-to-video needs an explicit public URL as well as the asset id
docker exec content-factory python -c "import motion, json; print(json.dumps(motion.generate('kling_kie', prompt='slow push-in', image_asset_id=<asset id>, image_url='https://<public>/still.png')))"
```

Expect `{"asset_id": <new id>, "file": "motion_kling_kie_<hash>.mp4", "provider": "kling_kie",
"mode": "text_to_video", "seconds": 5, "resolution": "720p", "reused": false,
"cost_estimate_minor": 38, ..., "provisional": true}`. Then check from the host:

```powershell
Get-ChildItem D:\lab-data\media\content-factory\motion_*                    # the MP4
docker exec postgres psql -U postgres -d factory -c "select id, file, model, licence, prompt_sha256 from asset where file like 'motion_%'"
docker exec postgres psql -U postgres -d factory -c "select kind, unit, quantity, reserved_minor, settled_minor, provider, model from usage_entry where provider in ('kling_kie','seedance_wavespeed')"
```

A second identical call must return `"reused": true` with **no** network request and
`elapsed_seconds: 0.0`. A local-only image asset must raise the clear `MotionAssetError` from
[the constraint](#the-image-visibility-constraint) — no network, no row.

## Rollback

The lane is code-only: no DDL, no migration, no new container, no new Python package.

1. Remove the `import motion as creator_motion` line and the `POST /creator/motion` route from
   `main.py` (and the optional `/creator/providers` entry); remove `motion.py` from the
   `Dockerfile` `COPY` line. Rebuild.
2. Blank `KIE_API_KEY` / `WAVESPEED_API_KEY` in the compose `.env` and restart: `describe()` then
   reports `configured: false` and `generate()` raises `MotionUnavailable` before any DB/network
   call, so a forgotten route cannot spend money.
3. Deleting generated media is optional and manual: rows are `asset` rows whose `file` starts with
   `motion_` (no other table is touched apart from the matching `usage_entry` ledger lines) — do it
   in one transaction if auditability matters.
4. `providers.py` needs no rollback: this module never modified it.

## Security and data-handling rules kept by the adapter

* fail closed without the key; the key travels only in `Authorization: Bearer …` to the configured
  API host, is **never** sent to the result/download host, and is scrubbed (`***`) from every error
  message; both provider keys are scrubbed, not just the active one;
* all URLs must be `http(s)` without embedded credentials; error text is reduced to
  `scheme://host[:port]/path` (no query strings, no credentials); a redirect that leaves the host a
  request was sent to is refused **before the body is read**, on API calls and on the download;
* the local still must stay under `MEDIA` (path traversal, absolute paths and symlink escapes are
  refused), its type/size is checked (PNG/JPEG/WebP, ≤ 25 MiB), **its bytes are never transmitted**
  and its local path/name never appears in a request or a result — only the caller's public URL is
  sent;
* response bodies are read with a hard cap (2 MiB metadata, 256 MiB video), never trusting
  `Content-Length`; a completed task without a usable http(s) result URL is refused;
* no shell, no `subprocess`, no stdout key printing, no `sys.argv`, no new dependency (stdlib
  `urllib` only); no DDL; every SQL statement is parameterized; `asset` is the legacy table without
  `workspace_id`, and the `usage_entry` write carries the single workspace id;
* nothing runs at import time (no connection, no file read, no network).

**Client media:** no client footage, client face, client still or client audio may be sent to this
lane until the owner approves the provider's terms (and any required data-processing terms) for
that use. Both providers are paid third-party APIs that receive the prompt and, for image-to-video,
the public image URL and the generated output. The lane is for lab-owned assets only; every output
is recorded `licence='lab-owned'` because the owner holds the inputs, but the provider's terms
govern commercial use.

## Limits and known gaps

* **Unverified** (above): treat the first output as a probe, not a deliverable.
* **A local still cannot be animated** by this lane without an explicit public URL; the provider
  upload APIs that could bridge that are documented but deliberately unwired (see the constraint
  section).
* No budget cap, no per-day spend limit, no rate limiting; no retry/backoff (one attempt per stage).
* No resumable task: on timeout/shape error the remote job may still finish and bill, but the
  adapter cannot collect it; calling again pays again.
* The route can hold a worker thread for up to 15 minutes; the proxy in front may time out first.
* `width`/`height` are not extracted from the MP4 (no new dependency), so the asset row leaves them
  null; `source_url` is left null (the provider CDN URL expires and may carry a signature).
* No `aspect_ratio`, `multi_shots`, reference-image/video/audio, `last_image` or native-audio knobs
  are exposed yet; text-to-video is fixed to 16:9 and both lanes send silent output.
* `providers.py` cost hints still say `$0.07/s` / `$0.18/s`; the accurate documented rates are in
  this file and in `describe().cost_hint` (the registry was not modified by this module).

## Integration (lead)

1. `main.py` — import next to the other `creator_*` imports, plus one helper import:

```python
import motion as creator_motion
from fastapi.concurrency import run_in_threadpool
```

2. The exact route (`POST /creator/motion`; JSON or form body with `provider`, `prompt`,
   `image_asset_id`, `image_url`, `seconds`, `force`, optional `resolution`):

```python
@app.post("/creator/motion")
async def creator_motion_generate(request: Request):
    """Text-to-video / image-to-video via kie Kling 3.0 or WaveSpeed Seedance 2.5 (PROVISIONAL)."""
    is_json = "application/json" in request.headers.get("content-type", "")
    raw = await request.json() if is_json else dict(await request.form())
    payload = raw if isinstance(raw, dict) else {}
    try:
        seconds = int(str(payload.get("seconds") or creator_motion.DEFAULT_SECONDS).strip())
    except (TypeError, ValueError):
        raise HTTPException(400, "seconds is required (an integer)")
    image_asset_id = payload.get("image_asset_id")
    try:
        image_asset_id = None if image_asset_id in (None, "") else int(str(image_asset_id))
    except (TypeError, ValueError):
        raise HTTPException(400, "image_asset_id must be an integer asset id")
    force = str(payload.get("force") or "").lower() in ("1", "true", "yes", "on")
    try:
        # The lane can poll for up to 900 s: never run it on the event loop.
        return await run_in_threadpool(
            creator_motion.generate,
            str(payload.get("provider") or creator_motion.DEFAULT_PROVIDER),
            prompt=payload.get("prompt") or None,
            image_asset_id=image_asset_id,
            image_url=payload.get("image_url") or None,
            seconds=seconds,
            resolution=str(payload.get("resolution") or creator_motion.DEFAULT_RESOLUTION),
            force=force,
        )
    except creator_motion.MotionUnavailable as exc:
        raise HTTPException(
            503, f"motion lane not configured: "
                 f"{', '.join(exc.env_names) or 'KIE_API_KEY, WAVESPEED_API_KEY'}"
        )
    except creator_motion.MotionAssetError as exc:
        raise HTTPException(400, str(exc))
    except creator_motion.MotionRequestError as exc:
        raise HTTPException(502, str(exc))
    except ValueError as exc:  # unknown provider / bad seconds / bad resolution
        raise HTTPException(400, str(exc))
```

3. `/creator/providers` — optional, next to `"lipsync"`:

```python
        "motion": {
            "kling_kie": creator_motion.describe("kling_kie"),
            "seedance_wavespeed": creator_motion.describe("seedance_wavespeed"),
        },
```

4. `Dockerfile` — add `motion.py` to the `COPY main.py db.py ... ./` line.
5. compose — the two env lines are already present in
   `compose/apps/content-factory/compose.yaml` (empty defaults); only `.env` values are missing.
6. Registry — already done and untouched by this module: `providers.py` has `kling_kie` and
   `seedance_wavespeed` under the `video` job preference; `providers.pick("video")` fails closed
   naming the env vars and returns the first configured candidate.

This lane is deliberately **not** a `jobs` handler: one call can poll for up to 900 s, longer than
`jobs.py`'s 300 s watchdog, so it is a route call.

## Tests

Hermetic stdlib `unittest` — psycopg stubbed before `db` imports, fake `urlopen` for every HTTP
call (both providers: submit/poll/download, envelope errors, HTTP errors, foreign redirects,
unreadable/oversized bodies), fake DB, temp `MEDIA`, a real PNG fixture, injected clock/sleep:

```powershell
cd C:\lab\apps\content-factory
python -m unittest test_motion -v                  # Ran 103 tests ... OK
python -m unittest discover -p "test_*.py"         # full suite green (see note below)
```

The suite also asserts the provider registry is untouched (and that `motion.py` never imports it),
that a local-only image asset is refused before any DB/network work, that keys never appear in
results/rows/logs/errors, that all SQL is parameterized and workspace-scoped, and that a foreign
redirect is refused before the body is read.

> Count note: when this module landed, the baseline suite was `Ran 1152 tests ... OK (skipped=6)`.
> After `test_motion.py` (+103) and the concurrently landed retention tests, the full discover run
> was `Ran 1300 tests ... OK (skipped=7)`.
