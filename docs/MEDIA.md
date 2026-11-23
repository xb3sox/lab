# MEDIA — motion, music, speech, lipsync, upscale

The media lanes and their decisions: cloud motion (kie/WaveSpeed/fal/Replicate), local ACE-Step music, Kokoro TTS, Hedra lipsync, RIFE/SeedVR2 upscale, plus the motion/sound shortlist rationale.

**Contents** — Motion lane (cloud) · Music lane · Speech lane · Lipsync lane · Upscale lane · Motion-lane sound · Creative recipes

Every lane reads in the same order: what it does → documented API → environment → first-call
verification → cost → integration → security → limits → tests → rollback. Lanes marked PROVISIONAL have
never been called live from this host. 

## Motion lane (cloud) — kie Kling 3.0, WaveSpeed Seedance 2.5, fal, Replicate (PROVISIONAL)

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
| Adapters | `C:\lab\apps\content-factory\motion.py` (+ `test_motion.py`); shared HTTP/path helpers live once in `media_http.py` and every lane imports them under its old private name |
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

### What it does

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

### Research log (what was actually read, 2026-11-16)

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

### Documented API facts

#### kie.ai — Kling 3.0 (`kling_kie`)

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

#### WaveSpeedAI — Seedance 2.5 (`seedance_wavespeed`)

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

#### The image-visibility constraint (the reason this lane looks the way it does)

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

### Assumptions where the docs are ambiguous (all marked PROVISIONAL in code)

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

### Cost expectation (documented list prices; **estimate only**)

The adapter records `ceil(seconds × rate)` **integer minor units** in `usage_entry.reserved_minor`
and leaves `settled_minor = 0`: it is a budget estimate, not a charge. No code in this app bills.

#### kie.ai Kling 3.0 (no audio, from https://kie.ai/kling-3-0)

| `mode` | Documented list price | 5 s estimate | 10 s estimate |
|---|---:|---:|---:|
| `std` (720p), `sound=false` | 15.1 credits/s ≈ **$0.0755/s** | 38 ¢ | 76 ¢ |
| `pro` (1080p), `sound=false` | 20.2 credits/s ≈ **$0.101/s** | 51 ¢ | 101 ¢ |
| `4K` (either audio) | 75.5 credits/s ≈ **$0.3775/s** | 189 ¢ | 378 ¢ |

With audio, the published rates are $0.1135/s (720p) and $0.151/s (1080p); 4K is the same with or
without audio. kie notes its prices are about 10% below Kling's official pricing and that bonus
credits on high-tier top-ups lower the effective price by about 10%.

#### WaveSpeedAI Seedance 2.5 (output-only, from the I2V model price table)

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

### Environment and `describe()`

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

### First call: how to verify the provisional shape

Nothing below has been run in this lab. It is the procedure the owner/lead should follow **once**
a key exists. Never paste a key into a shell command that gets logged; use the compose `.env`
(gitignored, ACL-locked). Each probe spends real money exactly once.

#### 0. Wire the code and the key (lead, outside this module)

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
## expect: "configured": true, "endpoint": "https://api.kie.ai", "provisional": true
```

#### 1. Raw probe — text-to-video, the cheapest way to see the real shape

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

#### 2. Image-to-video probe (only with a public still)

Publish one lab-owned still at a public HTTPS URL you control, then feed the **same** file as
`image_asset_id` and its public URL as `image_url`. The provider fetches the URL; the local file is
only validated. Do this on a lab-owned asset, never client footage (see below).

#### 3. The module path (real persistence)

After the shape is confirmed:

```powershell
## text-to-video (kie, 5 s, 720p std ≈ $0.38)
docker exec content-factory python -c "import motion, json; print(json.dumps(motion.generate('kling_kie', prompt='a slow dolly across a sunlit workshop')))"
## image-to-video needs an explicit public URL as well as the asset id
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

### Rollback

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

### Security and data-handling rules kept by the adapter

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

### Limits and known gaps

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

### Integration (lead)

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

### Tests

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

---

## Music lane — ACE-Step v1 on the existing ComfyUI lane

Text-to-music for content-factory, running on the **existing** `comfyui` GPU container through
ComfyUI's **native ACE-Step v1** nodes. No new container, no new image, no Python package install,
no ComfyUI restart, no ACE-Step 1.5. Model weights live on `D:` next to the SDXL/Z-Image files; the
only repo artifacts are the workflow JSON and this document.

| Item | Value |
|---|---|
| Container | `comfyui` (`heavy` project), image `ghcr.io/ai-dock/comfyui:v2-cuda-12.1.1-base-22.04@sha256:9f99d538…297e` |
| ComfyUI | 0.3.77, argv `--listen 0.0.0.0 --lowvram --preview-method none`, port `18188` (exposed, never published) |
| GPU | NVIDIA GeForce GTX 1060 6 GB (`6144 MiB`), `--lowvram` |
| Host RAM | 20.97 GB (`20,974,874,624 B`) — ComfyUI has no cgroup memory limit and shares it |
| Peer URL | `http://comfyui:18188` — reachable **only** from `core_gpu`; `content-factory` bridges it |
| Model | `ace_step_v1_3.5b.safetensors` (all-in-one: DiT + T5 text encoder + VAE), Apache-2.0 |
| Model path (host) | `D:\lab-data\models\comfyui\checkpoints\ace_step_v1_3.5b.safetensors` |
| Model path (comfyui) | `/opt/ComfyUI/models/checkpoints/ace_step_v1_3.5b.safetensors` |
| Workflow (repo) | `C:\lab\compose\heavy\workflows\ace-step-music.json` (API-format prompt, `1,798 B`) |
| Output dir (host) | `D:\lab-data\media\comfyui\music\` → comfyui `/opt/ComfyUI/output/music` → content-factory `/comfy-output/music` (**`:ro`**) |
| Format | FLAC 44.1 kHz stereo via `SaveAudio` (`filename_prefix=music/ace-step`) |
| Licence | Apache-2.0 (Comfy-Org repackage of `ACE-Step/ACE-Step-v1-3.5B`) — commercial use OK |

### Model files

`Comfy-Org/ACE-Step_ComfyUI_repackaged` redirects to the current repo **`Comfy-Org/ACE-Step`**
(HF API returned `id: Comfy-Org/ACE-Step`). Its tree contains exactly one model file —
`all_in_one/ace_step_v1_3.5b.safetensors` — so **v1 has no split `vae/` + `text_encoders/` downloads**:
the all-in-one checkpoint already carries the ACE VAE and the T5 encoder, and `CheckpointLoaderSimple`
returns **MODEL + CLIP + VAE** from it. `vae/` and `text_encoders/` were therefore not touched.

| File | Repo @ revision | Bytes | SHA-256 | Landed at |
|---|---|---|---|---|
| `all_in_one/ace_step_v1_3.5b.safetensors` | `Comfy-Org/ACE-Step` @ `ea4f3d349e84d5c098cc8e8b904a30fde59fc99a` | 7,699,743,341 (7.17 GiB) | `f07cad74c4adce52ca14ca1bdf74cf3c14cbafb0823b95eca4459467fa369f40` | `D:\lab-data\models\comfyui\checkpoints\ace_step_v1_3.5b.safetensors` |

The SHA-256 equals the Hugging Face LFS `oid` for that path (verified after download:
`Get-FileHash -Algorithm SHA256`).

Existing model files were **not** modified or moved (verified after the download):
`checkpoints\RealVisXL_V5.0_Lightning_fp16.safetensors` 6,938,065,512 B,
`vae\ae.safetensors` 335,304,388 B, `text_encoders\qwen_3_4b.safetensors` 8,044,982,048 B.

#### Download method (worth reusing)

Hugging Face CDN throttles this host to **~594 KB/s per connection** (measured over 100 s; a 25 MB
Cloudflare test from the same host did 19.2 MB/s, so the link is not the limit — the single HF
connection is). A single `curl -L --fail --retry 3 -o` would have needed ~3.6 h. Instead: same URL,
12 parallel `Range` requests via `curl.exe -L --fail --retry 5 -r start-end -o partNN`, then
concatenate in order and verify size + SHA-256:

```powershell
## measured: single connection ~594 KB/s (would be ~3.6 h) vs 3 min 12 s for 7.17 GiB in 12 x 642 MB
## chunks (~37.5 MB/s aggregate)
$n = 12; $size = [long]7699743341; $chunk = [long][math]::Ceiling($size / $n)
## ... 12 x Start-Process curl.exe -L --fail --retry 5 -r "$s-$e" -o partNN, wait, then:
## concatenate part00..part11 with FileStream.CopyTo into the final path, then
(Get-FileHash -Algorithm SHA256 'D:\lab-data\models\comfyui\checkpoints\ace_step_v1_3.5b.safetensors').Hash
```

### Workflow — `compose/heavy/workflows/ace-step-music.json`

API-format prompt (the `{"prompt": {…}}` node map) adapted from the official ComfyUI example
[`ace_step_1_t2m.json`](https://raw.githubusercontent.com/Comfy-Org/example_workflows/main/audio/ace-step/ace_step_1_t2m.json)
linked from the [ACE-Step 1.0 tutorial](https://docs.comfy.org/tutorials/audio/ace-step/ace-step-v1).
Pinned artifact: 1,798 B, SHA-256 `82664c500269bef24edbcc6f88a19afdaf6a366b73fb33f6f98c3bbcd36082c9`.

Graph (node id → class):

```
checkpoint      CheckpointLoaderSimple(ace_step_v1_3.5b.safetensors)  -> MODEL, CLIP, VAE
model_sampling  ModelSamplingSD3(shift=5.0)                           -> MODEL        (official uses 5.0)
tonemap         LatentOperationTonemapReinhard(multiplier=1.0)   ┐
latent_cfg      LatentApplyOperationCFG(model, operation)        ┘ -> MODEL        (official vocal-volume chain)
text_encode     TextEncodeAceStepAudio(clip, tags, lyrics, lyrics_strength=0.99) -> CONDITIONING
negative_zero_out ConditioningZeroOut(text_encode)                    -> CONDITIONING (negative)
empty_latent    EmptyAceStepLatentAudio(seconds=10.0, batch_size=1)   -> LATENT
sampler         KSampler(seed=42, steps=30, cfg=5.0, euler, simple, denoise=1.0)
vae_decode      VAEDecodeAudio(samples, vae)                          -> AUDIO
save_audio      SaveAudio(audio, filename_prefix="music/ace-step")    -> FLAC in output/music/
```

Differences from the official example (deliberate, keep them when you re-sync): the repaint branch
(`LoadAudio` + `VAEEncodeAudio`, bypassed upstream) is dropped; the three output nodes
(`SaveAudioMP3` V0 — the only one the official example leaves active — `SaveAudio`, `SaveAudioOpus`)
are collapsed into one **`SaveAudio`** so the pipeline gets lossless FLAC under `music/`; and the
default `steps` is **30** instead of 50 to fit the 6 GB card in a useful smoke-test time. Sample
`tags`/`lyrics` are defaults only — override them per job.

Parameterisation (all overridable per request, see the table):

| Node | Input | Meaning | Default in artifact | Notes |
|---|---|---|---|---|
| `text_encode` | `tags` | style/scene/instrument tags, comma-separated English | hip hop / lofi defaults | e.g. `"epic cinematic, 90 bpm, 808 bass, piano"` |
| `text_encode` | `lyrics` | lyrics with `[verse]`/`[chorus]`/`[bridge]` structure tags; `[inst]` = instrumental | `"[inst]"` | 19 languages via `[zh]`/`[ko]`/… + latinised text |
| `text_encode` | `lyrics_strength` | lyric adherence | 0.99 | official value |
| `empty_latent` | `seconds` | requested duration | 10.0 | 1.0–1000; **the main cost driver** |
| `sampler` | `seed` | noise seed | 42 | |
| `sampler` | `steps` | denoise steps | 30 | 50 = official example default |
| `sampler` | `cfg` | guidance | 5.0 | official value |
| `sampler` | `sampler_name` / `scheduler` | | `euler` / `simple` | official values |
| `save_audio` | `filename_prefix` | output prefix | `music/ace-step` | lands in `output/music/` |
| `tonemap` | `multiplier` | vocal prominence | 1.0 | raise to push vocals forward |
| `model_sampling` | `shift` | flow shift | 5.0 | official example value (model declares 3.0) |

### How to invoke

From **content-factory** (the only container that bridges `core_gpu`). content-factory has no
`curl`/`wget`, and its existing `/generate-image` already uses Python + `httpx`; use `urllib` or
that client:

```python
import json, pathlib, time, urllib.request

BASE = "http://comfyui:18188"
wf = json.loads(pathlib.Path("/wf/ace-step-music.json").read_text())  # ship the repo JSON into the
## image (COPY …), or inline the 10-node dict the way /generate-image does
wf["text_encode"]["inputs"]["tags"] = "warm lofi hip hop, 85 bpm, dusty drums, rhodes, rain"
wf["text_encode"]["inputs"]["lyrics"] = "[inst]"
wf["empty_latent"]["inputs"]["seconds"] = 10.0
wf["sampler"]["inputs"]["seed"] = 1234

req = urllib.request.Request(
    BASE + "/prompt",
    data=json.dumps({"prompt": wf, "client_id": "factory"}).encode(),
    headers={"Content-Type": "application/json"},
)
pid = json.load(urllib.request.urlopen(req, timeout=60))["prompt_id"]

while True:                                     # poll; cold runs take ~110 s on the 1060
    time.sleep(3)
    hist = json.load(urllib.request.urlopen(f"{BASE}/history/{pid}", timeout=30))
    if str(pid) in hist:
        entry = hist[str(pid)]
        if entry.get("status", {}).get("status_str") != "success":
            raise RuntimeError(entry.get("status"))
        audio = entry["outputs"]["save_audio"]["audio"][0]   # {"filename", "subfolder": "music", "type": "output"}
        src = pathlib.Path("/comfy-output") / audio["subfolder"] / audio["filename"]
        dst = pathlib.Path("/media") / "music-smoke.flac"
        dst.write_bytes(src.read_bytes())       # /comfy-output is the ro mount of D:\lab-data\media\comfyui
        break
```

Raw endpoints used: `POST /prompt` → `{"prompt_id": "…"}`; `GET /history/<prompt_id>` → node outputs
after completion; `GET /queue` while running; `POST /interrupt` to abort (as `/generate-image` does on
timeout). On cold start the job sits in `queue_running` for ~1.5–2 min before the first step runs —
a 300 s deadline (the image path's value) is too tight; use ≥ 600 s for music.

The same submission with `curl`, from inside the `comfyui` container (it has `curl` and ComfyUI
listens on `127.0.0.1:18188` there — handy for operator debugging). The repo file *is* the bare node
map, so wrap it in a `prompt` envelope first:

```powershell
$wf = Get-Content C:\lab\compose\heavy\workflows\ace-step-music.json -Raw
Set-Content D:\tmp\ace-payload.json -Value ('{"prompt":' + $wf + ',"client_id":"curl-smoke"}') -Encoding UTF8 -NoNewline
docker cp D:\tmp\ace-payload.json comfyui:/tmp/ace-payload.json
docker exec comfyui curl -s -X POST http://127.0.0.1:18188/prompt -H "Content-Type: application/json" --data-binary @/tmp/ace-payload.json
## -> {"prompt_id": "ba532e5c-…", "number": 2, "node_errors": {}}      (empty node_errors = graph accepted)
docker exec comfyui curl -s http://127.0.0.1:18188/history/ba532e5c-ec01-479a-82bf-40529bbedfba
```

This exact path was executed as the acceptance test for the committed artifact (run 3 below), so the
checked-in JSON is proven submittable as-is.

### Observed results (this host, 2026-11-16)

Three 10 s generations, 30 steps, `--lowvram`, same workflow (seed 42 then 4242, different tags):

| Run | Cache state | Submit → `execution_success` | GPU compute phase | Peak VRAM (5 s sampling) | ComfyUI RAM peak | Output | Bytes | Audio |
|---|---|---|---|---|---|---|---|---|
| 1 | cold (model load) | **106.3 s** (07:29:19 → 07:31:06) | ~66 s load + ~40 s sample/decode | **5,660 / 6,144 MiB** | 17.4 / 20.97 GB used (free floor 3.1 GB) | `music/ace-step_00001_.flac` | 975,741 | 9.938 s |
| 2 | warm (5/10 nodes cached: checkpoint, model_sampling, tonemap, latent_cfg, empty_latent) | **31.9 s** | ~32 s wall | 5,409 / 6,144 MiB | 17.2 GB used | `music/ace-step_00002_.flac` | 1,094,556 | 9.938 s |
| 3 | warm, raw `curl` POST of the committed artifact (seed 42, defaults) | **30.5 s** | — | — | — | `music/ace-step_00003_.flac` | 975,741 | 9.938 s |

Run 3 is byte-identical to run 1 (SHA-256 `500003ac…fb55` for both): with the same seed/params the
lane is deterministic, which makes it safe to use a content hash as the idempotency key.

Idle ComfyUI baseline on this card is ~1.6 GB VRAM used; after a music run the ACE-Step model stays
resident (~4.8 GiB), which is why run 2 is warm. **Any other GPU job (SDXL / Z-Image via
`/generate-image`) evicts it**, so budget the cold 106 s figure for the first music job after an image
batch, and serialize music with images through the existing `_GPU_LOCK`. Cost scales ~linearly with
`seconds` and `steps` (30 steps / 10 s = 32 s warm on this card).

Audio verified real (not silence) with `ffprobe`/`ffmpeg` inside content-factory:

```
codec_name=flac  sample_rate=44100  channels=2  duration=9.938141  size=975741
mean_volume: -15.0 dB   max_volume: -1.9 dB
```

Smoke-test sample copied to content-factory's media dir:

- `D:\lab-data\media\content-factory\music-smoke.flac` = `/media/music-smoke.flac` in the container
- 975,741 B, 9.938 s, SHA-256 `500003ace8282f5317c4bdf39fb3594c782a6e8d3201c8c102004ed919f8fb55`
  (byte-identical to `D:\lab-data\media\comfyui\music\ace-step_00001_.flac`)

### Integration hook for content-factory

**Use ComfyUI prompt submission directly. Do not add a `MUSIC_URL` shim (leave `MUSIC_URL` empty).**

- `content-factory` is the only container that bridges `core_gpu`, it already mounts
  `D:/lab-data/media/comfyui:/comfy-output:ro`, and `/generate-image` already implements the exact
  submit + poll + copy pattern. A `MUSIC_URL` shim would need a new container/service — out of scope
  and against the "no new service" rule. (The `MUSIC_URL` env comment in
  `compose/apps/content-factory/compose.yaml` says "empty until compose/apps/music exists" — it does
  not need to exist now.)
- Exact hook: in the music path (new endpoint or a `music.py` backend) reuse
  `COMFY_CLIENT` (`http://comfyui:18188`) inside `_GPU_LOCK`:
  1. Copy the node map from `C:\lab\compose\heavy\workflows\ace-step-music.json` into the app
     (inline dict like the `/generate-image` workflows, or ship the JSON into the image) and override
     `tags`, `lyrics`, `seconds`, `seed`, `steps`.
  2. `POST /prompt` `{"prompt": wf, "client_id": "factory"}`, poll `GET /history/<id>` (deadline ≥ 600 s).
  3. Read **`outputs["save_audio"]["audio"][0]`** → `{"filename", "subfolder": "music", "type": "output"}`.
     This differs from the image path in two ways the existing copy code does not handle: the key is
     `audio` (not `images`) **and** the file lives in the `music` subfolder — build
     `pathlib.Path("/comfy-output") / subfolder / filename`.
  4. Copy to `MEDIA / f"music_{hash12}.flac"`, return `{"url": f"/media/{name}", "seconds": elapsed}`.
  5. Provenance/ledger: insert the `asset` row and
     `creator_provenance.record_asset(cur, aid, model="ace-step-v1-3.5b", licence="lab-owned", prompt=tags)`;
     `usage_entry` with `kind='other'` (schema CHECK allows llm/image/embedding/render/storage/other),
     `unit='second'`, `quantity=<audio seconds>`, `provider='local'`, `model='ace-step-v1-3.5b'`.
  6. Keep an idempotency key of `sha256(tags + lyrics + seconds + steps + seed)` in the output prefix so
     a retry does not enqueue a duplicate generation.
- Any service-shaped `MUSIC_URL` adapter (the task-17 `music.py` lane) stays unconfigured for now;
  with `MUSIC_URL` unset `providers.describe()` should keep reporting the music lane as not configured
  until the lead wires the ComfyUI backend above.

### Rollback

Nothing was added to compose, no image, no package, no restart. To remove the capability:

```powershell
## frees 7.17 GiB; ComfyUI re-lists the folder on the next request, no restart needed
Remove-Item 'D:\lab-data\models\comfyui\checkpoints\ace_step_v1_3.5b.safetensors' -Force
## optional: generated audio (~2 MB) and the repo artifacts
Remove-Item 'D:\lab-data\media\comfyui\music' -Recurse -Force
Remove-Item 'C:\lab\compose\heavy\workflows\ace-step-music.json','C:\lab\docs\MEDIA.md' -Force
```

### If it ever OOMs / fails (not reached here — documented fallback)

Peak observed VRAM was 5,660 / 6,144 MiB, so headroom is ~0.5 GB on this card. If a longer
`seconds` (or a second model resident) ever triggers CUDA OOM, in order:

1. Lower `empty_latent.seconds` (e.g. 10 → 5) and/or `sampler.steps` (30 → 20–25) and retry once —
   `--lowvram` already streams weights, so this is usually enough.
2. `POST /free` (`{"unload_models": true, "free_memory": true}`) before submitting to drop the
   SDXL/Z-Image weights from VRAM; do not restart the container.
3. **GGUF fallback**: ComfyUI-GGUF *is* installed (`UnetLoaderGGUF`, `CLIPLoaderGGUF` present), but
   **no ready-made GGUF of ACE-Step v1 3.5B is published** — an HF search for ACE-Step + gguf returns
   only ACE-Step **1.5** quants (out of scope: 23 GB + custom node). A GGUF path would mean
   self-quantising the v1 DiT with city96 tooling plus a separate v1 VAE/T5 checkpoint.
4. Do **not** install ACE-Step 1.5 or add a container.

---

## Speech lane — Kokoro TTS (`compose/apps/tts`)

Internal-only voice service for content-factory. Serves Kokoro-82M through
[SpeakCrate](https://github.com/hwdsl2/speakcrate) (`hwdsl2/kokoro-server`), an OpenAI-compatible
`POST /v1/audio/speech`. No Caddy vhost: the only consumer is the render job inside `content-factory`,
which reaches it by container name on `core_edge`.

| Item | Value |
|---|---|
| Compose project | `tts` (`C:\lab\compose\apps\tts`) |
| Image | `hwdsl2/kokoro-server@sha256:f4d8160cabfa88c2d1cc61d962e22e69fbb507ad324e4c0ed32336e327b21d2e` |
| Digest source | `docker image inspect --format '{{index .RepoDigests 0}}' hwdsl2/kokoro-server:latest` |
| Size | 2,037,479,479 B on disk (2.04 GB); 676,766,577 B compressed pull (645 MB, 11 layers, linux/amd64) |
| Container | `tts` (healthcheck-enabled) |
| Network | `core_edge` only (external `core_edge`); resolves as `tts` |
| Ports | `expose: ["8880"]` only — nothing published (`docker port tts` is empty) |
| Peer URL | `http://tts:8880` (from `content-factory` and any other `core_edge` member) |
| Health | `GET /health` → `{"status":"ok","engine":"kokoro"}` |
| API docs | `GET /docs` (FastAPI Swagger UI, internal only) |
| Model cache | named volume `tts_ttsdata` → `/var/lib/kokoro` (313 MB after first start) |
| RAM | 1.44–1.49 GiB after model load (contains the PyTorch runtime); upstream minimum ~1.5 GB |
| Voices | 54 across 9 languages (`GET /v1/voices`); default `af_heart`; OpenAI aliases (`alloy`, `nova`, …) |
| Hardening | `cap_drop: [ALL]`, `no-new-privileges`, `dns: [1.1.1.1, 8.8.8.8]`, json-file `10m`/`3`, no Docker socket, `TZ: Asia/Riyadh` |
| Healthcheck | `python -c "urllib.request.urlopen('http://127.0.0.1:8880/health')"` every 30 s, timeout 10 s, retries 3, `start_period: 180s` |

### Why CPU

Kokoro-82M is an 82M-parameter model (~313 MB cache) and runs comfortably on CPU: measured **RTF 0.37**
(2.17 s wall for 5.85 s of 24 kHz audio) on the i7-8700K. The 6 GB GTX 1060 stays with ComfyUI on the
GPU-serialized `heavy` stack; the `:cuda` tag is 4.33 GB compressed vs 645 MB here and would put TTS in
the GPU queue. CPU also keeps the container off `core_gpu`.

The image declares `/var/lib/kokoro` (not `/data`), so the named volume mounts there. It is a model cache
only: not backed up (`scripts/backup.ps1` untouched), it re-downloads on demand.

### Auth

Default in this stack: **auth disabled**, because the service is internal-only on the trusted lab network
and never published. `KOKORO_API_KEY` is passed as `${KOKORO_API_KEY:-}` (explicitly empty), which the
image documents as the way to turn off the Bearer token it would otherwise auto-generate for a fresh
persistent volume. Verified inside the container: `/var/lib/kokoro/.auth_enabled` is `0`, and a request
with no `Authorization` header returns 200.

To enable auth later:

1. Generate a key and put `KOKORO_API_KEY=<value>` in `C:\lab\compose\apps\tts\.env` (gitignored — never
   commit it; ACL-lock the file: `icacls <path> /inheritance:r /grant:r "BUILTIN\Administrators:(F)" "NT AUTHORITY\SYSTEM:(F)" "$env:USERNAME:(F)"`).
2. `docker compose --project-directory C:\lab\compose\apps up -d tts` (env changes recreate the container).
3. Put the same value as `TTS_API_KEY` in `C:\lab\compose\apps\content-factory\.env` and restart
   `content-factory`; the render client sends `Authorization: Bearer $TTS_API_KEY`.

Env names only (never values): `KOKORO_VOICE`, `KOKORO_API_KEY`, `KOKORO_DISABLE_USAGE_COUNTS` (set to
`1`, stops the image's anonymous GitHub download-count ping) on `tts`; `TTS_URL`, `TTS_VOICE`,
`TTS_API_KEY` on `content-factory` (already declared there as
`TTS_URL=${TTS_URL:-http://tts:8880}`, `TTS_VOICE=${TTS_VOICE:-af_heart}`, `TTS_API_KEY=${TTS_API_KEY:-}`).

### API

`POST /v1/audio/speech`, body: `model` (`tts-1` | `tts-1-hd` | `kokoro`), `input` (≤ 4096 chars),
`voice` (Kokoro id or OpenAI alias), `response_format` (`mp3` default; `wav`, `flac`, `opus`, `aac`,
`pcm`), `speed` (0.25–4.0), `stream_format` (`audio` | `sse`), `volume_multiplier` (0.1–2.0). Response is
binary audio with the matching `Content-Type`. Also `GET /v1/voices`, `GET /v1/models`, `GET /health`,
`GET /docs`.

### Verified 2026-11-16 (commands and observed output)

Start:

```powershell
docker compose --project-directory C:\lab\compose\apps up -d tts
docker ps --filter name=tts --format '{{.Names}}\t{{.Status}}'
## tts	Up (healthy)    # first start downloads the model (~313 MB) in ~60 s
```

Reachability + a real synthesis **from the content-factory container** (the actual client path):

```powershell
docker exec content-factory python -c "import urllib.request; print(urllib.request.urlopen('http://tts:8880/health',timeout=5).read().decode())"
## {"status":"ok","engine":"kokoro"}

$py = @'
import urllib.request, json
body = json.dumps({"model":"tts-1","input":"The quick brown fox jumps over the lazy dog. This is the lab TTS smoke test.","voice":"af_heart","response_format":"wav"}).encode()
r = urllib.request.urlopen(urllib.request.Request("http://tts:8880/v1/audio/speech", data=body, headers={"Content-Type":"application/json"}), timeout=180)
d = r.read(); print("speech", r.status, r.headers.get("content-type"), len(d), "bytes")
open("/media/tts-smoke.wav","wb").write(d)
'@
$py | docker exec -i content-factory python -
## speech 200 audio/wav 280844 bytes
## saved /media/tts-smoke.wav 280844   (host: D:\lab-data\media\content-factory\tts-smoke.wav, RIFF/WAV, 24 kHz mono 16-bit, 5.85 s)
```

No-Auth check (expected with auth disabled): `GET /v1/models` with no header → 200, lists `tts-1`,
`tts-1-hd`, `kokoro`.

### Uptime Kuma monitor

`scripts/kuma-monitors.cjs` `desired` entry (added 2026-11-16):

```js
{ name: 'tts', type: 'http', url: 'http://tts:8880/health' },
```

Kuma is itself on `core_edge`, so it resolves the container name — verified from inside the Kuma
container (`require('dns').lookup('tts')` → `172.18.0.19`), so no `*.lab.internal` hostname is needed.
Run result: `added tts (id 21) linked to channel 1`, then on the next beat
`beat tts: UP msg=200 - OK` and `all monitored services up` (exit 0).

### Ops

```powershell
docker logs tts                                     # start/readiness lines
docker exec tts kokoro_manage --listvoices          # or GET /v1/voices
docker stats --no-stream tts                        # RAM
## repin after an upstream bump:
docker pull hwdsl2/kokoro-server:latest
docker image inspect --format '{{index .RepoDigests 0}}' hwdsl2/kokoro-server:latest
## paste into compose.yaml, then:
docker compose --project-directory C:\lab\compose\apps up -d tts
```

Rollback:

```powershell
docker compose --project-directory C:\lab\compose\apps stop tts
```

`down` stops and removes the container and leaves the `tts_ttsdata` model cache (add `-v` to drop it;
the next start re-downloads ~313 MB). While `tts` is down, the content-factory render job fails as
retryable and keeps the content in review — it never produces a silent video.

Follow-up outside this module: add this image/digest to the `docs/OPERATIONS.md` CVE ledger
(`scripts/scan-images.ps1`) next time the ledger is regenerated; the tts stack is not in its 21-image
table yet.

---

## Lipsync lane — Hedra-class talking head (PROVISIONAL, unverified)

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

### What it does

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

### API shape assumed (documented, **not yet observed**)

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

### Environment and `describe()`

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

### First call: how to verify the provisional shape

Nothing below has been run in this lab yet; it is the procedure the owner/lead should follow **once**
a key exists. Never paste the key into a shell command that gets logged; use the host environment or
the compose `.env` (gitignored, ACL-locked).

#### 0. Wire the key (lead, outside this module)

`compose/apps/content-factory/compose.yaml` currently passes 13 owner keys and **not** this one.
Add to the `environment:` block:

```yaml
      HEDRA_API_KEY: ${HEDRA_API_KEY:-}
      HEDRA_API_URL: ${HEDRA_API_URL:-https://api.hedra.com/web-app/public}
```

and put `HEDRA_API_KEY=...` in `C:\lab\compose\apps\content-factory\.env`. The Dockerfile must also
carry the module (`COPY ... lipsync.py ./`). Then rebuild:

```powershell
docker compose --project-directory C:\lab\compose\apps up -d --build content-factory
docker exec content-factory python -c "import lipsync, json; print(json.dumps(lipsync.describe(), indent=2))"
## expect: "configured": true, "endpoint": "https://api.hedra.com", "provisional": true
```

#### 1. Raw probe (one generation — the cheapest way to see the real shape)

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

#### 2. The module path (real persistence)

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

### Cost expectation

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

### Integration (lead)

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

### Security and data-handling rules kept by the adapter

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

### Limits and known gaps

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
* `scripts/go-live-check.ps1` and `docs/OPERATIONS.md` predate this lane: the go-live script's
  lane table does **not** include `hedra_lipsync` yet, so it will not gate on this key until the lead
  adds it.

### Tests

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

### Rollback

```powershell
## generated media (only files this lane wrote)
Get-ChildItem 'D:\lab-data\media\content-factory' -Filter 'lipsync_*' | Remove-Item -Force
## DB rows: usage ledger first, then the assets it created
docker exec postgres psql -U postgres -d factory -c "delete from usage_entry where provider='hedra'"
docker exec postgres psql -U postgres -d factory -c "delete from asset where file like 'lipsync_%'"
## module + tests + doc
Remove-Item 'C:\lab\apps\content-factory\lipsync.py','C:\lab\apps\content-factory\test_lipsync.py','C:\lab\docs\MEDIA.md' -Force
## remove the hedra_lipsync record from providers.py (+ "lipsync" in JOBS/PREFERENCE) and its tests
## remove HEDRA_API_KEY / HEDRA_API_URL from compose/apps/content-factory (compose + .env)
docker compose --project-directory C:\lab\compose\apps up -d --build content-factory
```

No container, network, port or package was added, so nothing else has to be undone. Rows inserted by
this lane are exactly the ones with `asset.file like 'lipsync_%'` and `usage_entry.provider='hedra'`.

---

## Upscale lane — Real-ESRGAN 4x on the existing ComfyUI lane

Image upscaling for content-factory, running on the **existing** `comfyui` GPU container through
ComfyUI's native `LoadImage → UpscaleModelLoader → ImageUpscaleWithModel → SaveImage` nodes. No new
container, no new image, no Python package, no ComfyUI or content-factory restart. Model weights live
on `D:` next to the SDXL/Z-Image/ACE-Step files; the only repo artifacts are the workflow JSON, the
`upscale.py` module and this document.

| Item | Value |
|---|---|
| Container | `comfyui` (`heavy` project), unchanged |
| ComfyUI | 0.3.77, argv `--listen 0.0.0.0 --lowvram --preview-method none`, port `18188` (exposed, never published) |
| GPU | NVIDIA GeForce GTX 1060 6 GB (`6,442,188,800 B` VRAM), `--lowvram` |
| Peer URL | `http://comfyui:18188` — reachable only from `core_gpu`; `content-factory` bridges it |
| Model | `RealESRGAN_x4plus.pth` (Real-ESRGAN x4, RRDBNet), 4x scale |
| Model path (host) | `D:\lab-data\models\comfyui\upscale_models\RealESRGAN_x4plus.pth` |
| Model path (comfyui) | `/opt/ComfyUI/models/upscale_models/RealESRGAN_x4plus.pth` |
| Workflow (repo) | `C:\lab\compose\heavy\workflows\upscale-4x.json` (API-format prompt, `554 B`, SHA-256 `478cf8c201e04a08866899ad2b70e1c7841b9d86daba19af57d7589f2ef485de`) |
| Input dir | **not mounted** into content-factory → source image is pushed with `POST /upload/image` |
| Output | `D:\lab-data\media\comfyui\upscale\` → comfyui `/opt/ComfyUI/output/upscale` → content-factory `/comfy-output/upscale` (**`:ro`**) |
| Format | PNG via `SaveImage` (`filename_prefix=upscale/upscale_<asset_id>_<10 hex>`, unique per request) |
| Licence | Real-ESRGAN is BSD-3-Clause; every upscale asset is recorded `licence='lab-owned'` (locally generated) |
| Producer | `C:\lab\apps\content-factory\upscale.py` (+ `test_upscale.py`, 85 tests) |

### Model file

| File | Source | Bytes | SHA-256 | Landed at |
|---|---|---|---|---|
| `RealESRGAN_x4plus.pth` | `lllyasviel/Annotators` on Hugging Face (canonical `RealESRGAN_x4plus` weights, ~64 MB) | 67,040,989 (63.94 MiB) | `4fa0d38905f75ac06eb49a7951b426670021be3018265fd191d2125df9d682f1` | `D:\lab-data\models\comfyui\upscale_models\RealESRGAN_x4plus.pth` |

Download and verification (host):

```powershell
$dst = 'D:\lab-data\models\comfyui\upscale_models\RealESRGAN_x4plus.pth'
curl.exe -L --fail --retry 3 -o $dst 'https://huggingface.co/lllyasviel/Annotators/resolve/main/RealESRGAN_x4plus.pth'
(Get-Item $dst).Length        # 67040989
(Get-FileHash $dst -Algorithm SHA256).Hash.ToLower()
## 4fa0d38905f75ac06eb49a7951b426670021be3018265fd191d2125df9d682f1  <- the documented Real-ESRGAN x4plus hash
```

The canonical `xinntao/Real-ESRGAN` GitHub release asset URL
(`v0.2.5.0/RealESRGAN_x4plus.pth`) answered **HTTP 404** from this host at download time, so the
byte-identical Hugging Face mirror above was used; the SHA-256 proves it is the real checkpoint (not
a random `.pth`). ComfyUI's `UpscaleModelLoader` accepts `.pth` and `.safetensors`; the same folder
also works for `4x-UltraSharp.safetensors` if an operator prefers it.

No other model file was touched (only the new path was written):

```
D:\lab-data\models\comfyui\upscale_models\   (was empty except .gitkeep)
  RealESRGAN_x4plus.pth   67,040,989 B
```

ComfyUI re-scans `upscale_models/` per request — after the file landed,
`GET /object_info/UpscaleModelLoader` returned
`model_name: ["COMBO", {"options": ["RealESRGAN_x4plus.pth"]}]` **without a restart**. Any extra
checkpoint dropped in that folder is selectable through `model_name` immediately.

### Workflow — `compose/heavy/workflows/upscale-4x.json`

API-format prompt (bare node map, the same shape `main.py`'s `/generate-image` submits). It is
runnable as committed from the `comfyui` container because `example.png` ships in ComfyUI's input dir.

```
load_image      LoadImage(image="example.png")                                  -> IMAGE
upscale_model   UpscaleModelLoader(model_name="RealESRGAN_x4plus.pth")         -> UPSCALE_MODEL
upscale         ImageUpscaleWithModel(upscale_model, image)                    -> IMAGE (4x)
save_image      SaveImage(images, filename_prefix="upscale/upscale_<asset_id>_<10 hex>") -> PNG
```

Parameterisation: exactly three inputs change per request — `load_image.image` (the name returned by
`POST /upload/image`), `upscale_model.model_name`, `save_image.filename_prefix`. The graph has **no
seed**; the SaveImage prefix is **unique per submitted job** (see the cache pitfall below), so the
same source + model still produces deterministic pixels, but each job writes its own output file.
`upscale.py` inlines this node map as `COMFY_WORKFLOW` (the image build context does not include the
compose tree) and `test_upscale.py` fails if the inlined dict ever drifts from the committed file.
The artifact itself keeps the plain `upscale/upscale` prefix so it stays runnable as-is; the module
overrides it per call with `output_prefix(asset_id)` → `upscale/upscale_<asset_id>_<10 hex>`.

Note the wired input key is **`upscale_model`** (not `upscaler_model`): ComfyUI 0.3.77 returns
`required_input_missing: upscale_model` for the wrong spelling, which is how the first smoke run
failed and how the artifact above was fixed.

#### ComfyUI execution-cache pitfall (fixed regression)

ComfyUI caches **every node by its input signature**. If a repeated graph has identical inputs,
ComfyUI answers it entirely from cache: `/history` reports `status: success` and the previous
`SaveImage` filename, but `SaveImage` never executes, so **no file is written**. The first version of
this lane used a constant `filename_prefix`, so after its output was deleted the next call returned
200-with-a-phantom-filename and the copy step failed with
`502 upscale comfyui output file is not present under the /comfy-output mount` (found in live
verification). `upscale.py` now puts `uuid4().hex[:10]` in `save_image.filename_prefix`, so that
node's signature differs on every submitted job and it always executes. The copy step still trusts
only the filename `/history` reports, and if that file is absent anyway the module raises a clear
"retry the job" error instead of a fake success. The idempotency reuse path never looks at this
prefix — it keys on the source asset + model (next section) — so a changing prefix cannot cause a
duplicate generation. Regression tests: `test_each_run_passes_a_unique_prefix_to_save_image`,
`test_output_prefix_is_unique_and_traceable`,
`test_missing_output_file_surfaces_a_clear_retry_not_a_phantom_success`.

### How to invoke

The normal path is the module (next section). Raw API path, from `content-factory` (it has no `curl`;
use Python/urllib) or from the `comfyui` container for operator debugging:

```python
import json, pathlib, time, urllib.request, uuid

BASE = "http://comfyui:18188"
PNG = pathlib.Path("/media/cf_1_18322820.png").read_bytes()
boundary = "----probe" + uuid.uuid4().hex
parts = [
    f"--{boundary}", 'Content-Disposition: form-data; name="image"; filename="src.png"',
    "Content-Type: image/png", "", PNG,
    f"--{boundary}", 'Content-Disposition: form-data; name="type"', "", "input",
    f"--{boundary}", 'Content-Disposition: form-data; name="overwrite"', "", "true",
    f"--{boundary}--", "",
]
body = b"\r\n".join(p.encode("latin-1") if isinstance(p, str) else p for p in parts)
req = urllib.request.Request(
    BASE + "/upload/image", data=body, method="POST",
    headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
name = json.load(urllib.request.urlopen(req, timeout=120))["name"]      # e.g. "src.png"

wf = json.loads(pathlib.Path("upscale-4x.json").read_text())
wf["load_image"]["inputs"]["image"] = name
## unique per submission: a constant prefix can be answered from ComfyUI's node cache
wf["save_image"]["inputs"]["filename_prefix"] = f"upscale/manual_{uuid.uuid4().hex[:10]}"
req = urllib.request.Request(
    BASE + "/prompt",
    data=json.dumps({"prompt": wf, "client_id": "factory"}).encode(),
    headers={"Content-Type": "application/json"}, method="POST")
pid = json.load(urllib.request.urlopen(req, timeout=60))["prompt_id"]

while True:
    time.sleep(2)
    hist = json.load(urllib.request.urlopen(f"{BASE}/history/{pid}", timeout=30))
    if hist:
        entry = hist[str(pid)]
        assert entry["status"]["status_str"] == "success", entry["status"]
        image = entry["outputs"]["save_image"]["images"][0]   # {"filename","subfolder":"upscale"}
        src = pathlib.Path("/comfy-output") / image["subfolder"] / image["filename"]
        print(src, src.stat().st_size)
        break
```

`curl` from inside `comfyui` (it listens on `127.0.0.1:18188` there) is the same two calls:
`curl -F image=@/tmp/src.png http://127.0.0.1:18188/upload/image`, then
`curl -X POST …/prompt --data-binary @payload.json` where `payload.json` is
`{"prompt": <the JSON file>, "client_id": "curl-smoke"}`.

### The module — `apps/content-factory/upscale.py`

| Function / name | Purpose |
|---|---|
| `upscale_asset(asset_id, model_name=None, force=False) -> dict` | Upload the asset's image, run the 4x graph, copy the result into `MEDIA`, insert asset + provenance. Returns `{asset_id, file, width, height, seconds, model, licence, source_asset_id, source_file, reused, scale, url}` |
| `describe() -> dict` | Configuration snapshot for `/creator/providers`: `configured`, env **names**, endpoints (credentials/query stripped), model, scale, limits, `output_dir` |
| `available() -> bool` / `comfy_url()` | `COMFY_URL` check; `comfy_url()` raises `UpscaleUnavailable` when unset |
| `UpscaleUnavailable(env_names)` | typed fail-closed error; `env_names == ("COMFY_URL",)` when the lane is unset |
| `UpscaleAssetError` | bad source asset/model (is a `ValueError`, so a route can map it to 400) |
| `UpscaleRequestError` | ComfyUI request/HTTP/shape/output failure (map to 502) |
| `COMFY_LOCK` | module-level `threading.Lock`; serialises **submit + poll** so two upscales cannot stack on the shared card. `main.py` should alias it to `_GPU_LOCK` (same trick as `music.py`) |
| `output_prefix(asset_id)` | `upscale/upscale_<asset_id>_<10 hex>` — the unique per-request `SaveImage` prefix that defeats ComfyUI's execution cache |
| `build_workflow(image_name, model_name, prefix)` | deep-copies the committed graph and applies the three overrides (pure) |

Constants worth knowing: `DEFAULT_MODEL="RealESRGAN_x4plus.pth"`, `SCALE=4`,
`COMFY_POLL_DEADLINE=300.0`, `COMFY_REQUEST_TIMEOUT=120.0`, `MAX_IMAGE_BYTES=25 MiB`,
`MAX_OUTPUT_BYTES=64 MiB`, `LICENCE="lab-owned"`, output `MEDIA/upscale_<asset_id>_4x.png`.

Environment: only `COMFY_URL` is required (compose already sets `COMFY_URL=http://comfyui:18188`).
`UPSCALE_MODEL` optionally picks another installed checkpoint; `COMFY_OUTPUT_DIR` overrides the
read-only mount (tests/ops only); `MEDIA_DIR` follows the app convention.

Security rules kept by the module: argument-free `urllib` HTTP (no shell, no argv), parameterized SQL
only (no f-string SQL), no new dependency, no secret (the lane has none), URLs are scrubbed to
`scheme://host[:port]/path` in errors, the uploaded filename is generated (`cf_upscale_<asset_id>.<ext>`,
`overwrite=true`) so nothing user-controlled becomes a path, output/history paths are rejected if they
escape `/comfy-output`, and the source must sniff as a real PNG/JPEG/WebP/BMP/TIFF/GIF (the row's file
name is not trusted). A ComfyUI job that times out is **not** interrupted (`POST /interrupt` could kill
an unrelated SDXL render); its output is left under `/comfy-output/upscale` for manual reuse.

Idempotency: `prompt="upscale of asset <id>"` + `model` is the key — never the per-request ComfyUI
prefix. A second call returns the existing asset row and file without touching the network
(`seconds: 0.0, reused: true`); `force=True` re-runs the job and inserts a new row pointing at the
same deterministic `MEDIA/upscale_<id>_4x.<ext>`. If `UPSCALE_MODEL`/the default is not installed,
the module falls back to the first checkpoint ComfyUI reports (logged) and uses that name for the
idempotency key.

Tenancy: the legacy `asset` table has no `workspace_id`, so its rows cannot be tenant-filtered;
`query`/`tx` are still called with the single workspace id only because `db.py` pins the session.

#### Integration into `main.py` (lead) and the Dockerfile

Route snippet (return JSON; `force` optional):

```python
import upscale as creator_upscale

creator_upscale.COMFY_LOCK = _GPU_LOCK          # share the one GPU slot with music/images


@app.post("/creator/upscale/{asset_id}")
def creator_upscale_image(asset_id: int, force: bool = False):
    """Upscale an existing image asset 4x through the ComfyUI lane."""
    try:
        return creator_upscale.upscale_asset(asset_id, force=force)
    except creator_upscale.UpscaleUnavailable as exc:
        raise HTTPException(
            503, f"upscale lane not configured: {', '.join(exc.env_names) or 'COMFY_URL'}"
        )
    except creator_upscale.UpscaleAssetError as exc:
        raise HTTPException(400, str(exc))
    except creator_upscale.UpscaleRequestError as exc:
        raise HTTPException(502, str(exc))
```

`/creator/providers` gets the fourth lane for free with
`"upscale": creator_upscale.describe()` in `creator_providers_status()`.

The image is built with an explicit `COPY`, so `Dockerfile` needs `upscale.py` in the list:

```dockerfile
COPY main.py db.py creator_schema.py jobs.py creator_ui.py creator_api.py approval.py publisher.py dispatch.py provenance.py report.py providers.py render.py learning.py stock.py music.py caption.py upscale.py ./
```

Then rebuild + redeploy content-factory as usual (that is a deployment step for the lead, not a
ComfyUI restart).

### Live evidence (this host, 2026-11-16)

Real runs from inside the running `content-factory` container, source = the existing **approved**
asset `id=6`, `cf_1_18322820.png` (768×768, 561,340 B). The module was copied in only for the tests
and removed afterwards (see cleanup below); no service was restarted.

#### Run A — first, uncached GPU pass (pre-fix code, unique-prefix behaviour not yet in play)

| Metric | Value |
|---|---|
| Input | `cf_1_18322820.png`, **768×768**, 561,340 B (approved asset id 6) |
| Source upload | `POST /upload/image` → `{"name": "cf_upscale_6.png", "subfolder": "", "type": "input"}` |
| ComfyUI output | `upscale/upscale_6_00001_.png`, 7,667,946 B → `/comfy-output/upscale/…` |
| Output (copied) | `MEDIA/upscale_6_4x.png`, **3072×3072** (real IHDR read), 7,667,946 B |
| Wall time | **12.2 s** (module `seconds`; 12.3 s including the sampler thread) |
| VRAM before | `vram_free 5,407,375,360` / `vram_total 6,442,188,800` (Baseline ≈ 987 MiB used, models unloaded) |
| VRAM during | `vram_free_min 4,055,274,724` → **≈ 2,276 MiB peak used**; `torch_vram_total_max 4,630,511,616` (4.31 GiB allocated incl. reserved) |
| VRAM after | back to `vram_free 5,407,375,360` (model unloaded, card left free) |
| GPU job | `status_str: "success"`, one prompt, no retry, no interrupt |
| Idempotent second call | **0.03 s**, `reused: true`, same `asset_id`, no HTTP request |
| DB row inserted | `id=30`, `brand_id=1`, `prompt="upscale of asset 6"`, `file="upscale_6_4x.png"`, `width=3072 height=3072 steps=null`, `model="RealESRGAN_x4plus.pth"`, `licence="lab-owned"`, `source_url=null`, `prompt_sha256=e2cf2c58cabd731d0b69cb6308dc28a3fad597ba080595c4b32c8733f9e18c79`, `status="pending"` |

This run happened to be uncached, which is why it passed. It also proved the exact bug scenario:
after its output file was removed, the next call on an unchanged graph was answered from ComfyUI's
cache (see Run B).

#### Run B — after the fix, against the *cached* graph (the former 502 repro)

Same container, same source asset, module fixed with the unique SaveImage prefix; ComfyUI still had
`load_image`, `upscale_model` and `upscale` cached from Run A, which is exactly the state that used
to produce a phantom success.

| Metric | Value |
|---|---|
| Run | `upscale_asset(6, force=True)` → `asset_id=32` |
| SaveImage prefix | **`upscale/upscale_6_7493e25131`** (`upscale/upscale_<asset_id>_<10 hex>`) |
| ComfyUI output | `upscale/upscale_6_7493e25131_00001_.png`, **7,667,957 B — file exists** |
| History | `status: "success"`; `execution_cached: ["load_image", "upscale_model", "upscale"]`; `save_image` absent from the cache list ⇒ it executed and really wrote the file |
| Copied | `MEDIA/upscale_6_4x.png`, 7,667,957 B, **3072×3072** (real IHDR read), then cleaned up |
| Wall time | **3.2 s** (only `SaveImage` + copy ran; compute nodes were cached) |
| VRAM | `vram_free 5,407,375,360` before and after (no model load needed), baseline ≈ 987 MiB used |
| Idempotent second call | 0.03 s, `reused: true`, same `asset_id`, no HTTP |
| DB row | `id=32`, same provenance fields as Run A (`model`, `licence`, `prompt_sha256` unchanged) |

Before the fix, the same cached-graph state reported `status: success` with the *old* filename and
the module raised `502 upscale comfyui output file is not present under the /comfy-output mount`.
With the unique prefix the reported filename is always new and the file is always on disk; if a
reported file is ever missing the module raises the same clear "retry the job" error by design.

Command used (module staged at `/app/upscale.py`, `/system_stats` sampled every 0.25 s while the
module ran, so the true peak is captured even though ComfyUI unloads the model after each job):

```
docker cp upscale.py content-factory:/app/upscale.py
docker exec content-factory python /tmp/live_upscale_test.py     # Run A
docker exec content-factory python /tmp/live_upscale_test3.py    # Run B (cached-graph regression)
```

Cleanup afterwards (all test artifacts gone, model + capability stay installed):

```
delete asset rows 30/31/32 (row count back to 6: 2 approved / 4 rejected)
rm /media/upscale_6_4x.png                          (absent)
rm -r /comfy-output/upscale                          (host D:\lab-data\media\comfyui\upscale removed,
                                                     including the stale upscale_00001_.png from the
                                                     pre-fix repro)
rm /opt/ComfyUI/input/cf_upscale_6.png              (comfyui input dir back to 3d/ + example.png)
rm /app/upscale.py, /tmp/live_upscale_test*.py      (staged copies removed)
asset id=6 still approved/untouched; RealESRGAN_x4plus.pth still installed
```

The running `content-factory` image was built before this fix: the module in the image is the
pre-fix revision. The fixed `upscale.py` is on disk and was exercised through the container exactly
as above; **rebuild + redeploy content-factory to pick it up** (the image's `/app/upscale.py` must be
replaced; its route in `main.py` is already wired).

### Tests

Hermetic stdlib `unittest` (psycopg stubbed before `db` import, fake `urlopen`, fake DB, temp MEDIA
and temp `/comfy-output`; generated real PNGs through `zlib`+`struct`, no network, no ComfyUI, no
Postgres):

```powershell
cd C:\lab\apps\content-factory
python -m unittest test_upscale -v     # Ran 85 tests ... OK
python -m unittest discover -p "test_*.py"   # Ran 988 tests ... OK (skipped=6)
```

Coverage highlights: fail-closed env handling, asset-id/model-name validation, magic-byte image
sniffing (extension mismatch, traversal, empty/oversized files), exact graph + artifact drift,
unique per-request `SaveImage` prefix (shape + two consecutive runs differ + no phantom success on a
cached/absent output), object_info parsing for old and new ComfyUI shapes plus model fallback,
multipart upload shape (field/filename/mime/overwrite/subfolder), `/prompt` submission, `/history`
polling with the 300 s deadline and error status, output-shape/path-escape refusal, the MEDIA copy
with real dimensions, the asset+provenance transaction, idempotent reuse and `force`, cleanup on DB
failure, lock scope (submit+poll only), parameterized SQL, no DDL, no `usage_entry` writes, and
URL-scrubbed errors.

### Limits and notes

- This is a GPU lane: one job at a time. `content-factory` should alias `upscale.COMFY_LOCK =
  _GPU_LOCK` so an upscale serialises with `/generate-image` and music; the module already holds its
  own lock otherwise.
- 768×768 → 3072×3072 took 12.2 s on the 1060 on the first (uncached) pass. A cold first job
  additionally pays the checkpoint load; the 64×48 graph smoke took 2.0 s once the model was
  resident. When ComfyUI already has `load_image`/`upscale` cached (identical source + model), only
  `SaveImage` and the copy run: **3.2 s** and no model load. Bigger sources cost roughly by area: a
  1536×1536 source lands at 6144×6144 and can exceed the 64 MiB output cap — that is refused with a
  typed error instead of writing a partial file.
- Source images are capped at 25 MiB and must sniff as PNG/JPEG/WebP/BMP/TIFF/GIF. Video and audio
  assets are rejected before any upload.
- ComfyUI output files accumulate under `D:\lab-data\media\comfyui\upscale\` (one PNG per submitted
  job, now with a unique `_<10 hex>` suffix — that uniqueness is what keeps the cache honest). They
  are harmless (the lane reuses `MEDIA/upscale_<id>_4x.png`), but a periodic cleanup of that folder
  is the operator's call.
- No new container, no port, no dependency, no restart, no `MUSIC_URL`-style shim; the lane is only
  reachable from `content-factory` on `core_gpu`.
- Real-ESRGAN is trained for natural images/photos; text-heavy/UI screenshots can show artefacts.

### Rollback

Nothing was added to compose; no image, package or port. To remove the capability:

```powershell
## frees ~64 MB; ComfyUI re-lists upscale_models/ on the next request, no restart needed
Remove-Item 'D:\lab-data\models\comfyui\upscale_models\RealESRGAN_x4plus.pth' -Force
## generated upscales (MEDIA + ComfyUI output)
Get-ChildItem 'D:\lab-data\media\content-factory' -Filter 'upscale_*' | Remove-Item -Force
Remove-Item 'D:\lab-data\media\comfyui\upscale' -Recurse -Force -ErrorAction SilentlyContinue
## repo artifacts + the module from the image (rebuild content-factory without the Dockerfile COPY)
Remove-Item 'C:\lab\compose\heavy\workflows\upscale-4x.json','C:\lab\apps\content-factory\upscale.py','C:\lab\apps\content-factory\test_upscale.py','C:\lab\docs\MEDIA.md' -Force
```

Existing DB rows that point at deleted upscale files would be reported by `provenance.missing_provenance()`
/ the dashboard as broken files; delete those `asset` rows first if a hard rollback is required.

---

## Motion-lane sound — sfx and beat, and what was rejected

The lab's weakest lane is "move": `docs/CONTENT.md` still says *assembly — ffmpeg; Remotion
once templates exist*, and `apps/content-factory/motion.py` is provisional cloud wiring with no
keys. This document records the motion/sound shortlist decision and the two adapters that
shipped with it.

Nothing new is containerised: no new service, no new image, no new published port, no CVE-ledger
entry. The **existing** content-factory image does gain `librosa` on the next rebuild — that is the
~450 MB the beat lane costs; the sfx half needs none of it.

| Item | Status | Where |
|---|---|---|
| Openverse audio (free SFX + music beds) | **shipped**, no dependency; routes appear after an image rebuild | `apps/content-factory/sfx.py` |
| Beat grid + beat detection | **shipped**; `grid()` is dependency-free, `analyze()` needs `librosa` (same rebuild) | `apps/content-factory/beat.py` |
| Manim (formula/chart scenes) | **not installed** — planned, on-demand CLI, never a service | below |
| Remotion (assembly lane) | **not installed** — already in `README.md` → Open work, its official skills pointer below | below |
| 8 motion style/prompt repos | **not installed** — skill layer, links below | below |
| three.quarks, react-postprocessing, Tweakpane, EffectCraft, WhisperX | **rejected** | below |

### What shipped

#### 1. `sfx.py` — Openverse audio (the "sound" half of a scene)

`https://api.openverse.org/v1/audio/` is free, needs **no key** for anonymous use, and aggregates
Freesound, Jamendo and Wikimedia Commons. Two verbs, the same fail-closed shape as `stock.py`:

* `search(query, per_page)` returns candidate rows and downloads nothing (`GET /creator/sfx/search`).
* `import_asset(result)` downloads one chosen row into `MEDIA` as
  `sfx_<provider>_<uuid>.<ext>` and writes asset row + provenance + usage entry in one
  transaction (`POST /creator/sfx/import`). Only `result["id"]` is used: the licence, provider,
  title, filetype and URL are re-fetched from `GET /v1/audio/<id>/`, so a hand-built request body
  cannot record rights metadata the item does not have.

Licence mapping is **closed on purpose**: `provenance.LICENCES` can only record a fixed set, so
this lane accepts `cc0`/`pdm` → `cc0` and `by` → `cc-by` and drops BY-SA, BY-NC, BY-ND, BY-NC-SA,
BY-NC-ND. A clip whose licence the lab cannot describe is a clip it must not import. The request
already asks for `license=cc0,pdm,by`; the local check is defence in depth.

Download guards (the URL comes from an untrusted API response): `https` only, no userinfo, no
explicit port, host must be one of `freesound.org` / `jamendo.com` / `wikimedia.org` (whole-label
suffix match), `Content-Type` must be `audio/*` or a generic `application/octet-stream`, body
capped at 25 MB, streamed to a uniquely named `.part` sibling, published with `os.replace` only
**after** the transaction commits (a failed rename undoes its rows). `urllib` follows redirects and
forwards headers while doing it, so two layers apply: a redirect handler strips `Authorization` the
moment the origin changes (scheme + host + port), and the **final** URL is re-checked — a CDN answer
that bounces to `169.254.169.254`, `localhost` or any non-CDN host is refused, and an API redirect
off `api.openverse.org` is reported.

Env (both blank = anonymous, which works; a **half**-configured pair fails loudly):

```powershell
OPENVERSE_CLIENT_ID=      # optional: raises the rate limit
OPENVERSE_CLIENT_SECRET=  # optional: same pair
```

Verified against the live API on 2026-11-21 (anonymous, from this host): `q=rain on a window`
returned 3 Freesound rows, all `cc-by`, `audio/mpeg` on `cdn.freesound.org`, 3.2 MB / 3.2 MB / 21.7 MB previews -- the largest is still inside the 25 MB cap.

#### 2. `beat.py` — cut on the beat

* `grid(bpm, seconds, offset=0)` is **pure arithmetic**: no import, no file, no GPU. Returns
  `{bpm, interval, beat_count, beats, bar_starts, bars, truncated}`. The route
  (`POST /creator/beat` with `{"bpm": 120, "seconds": 30}`) appears once the image is rebuilt; the
  function itself works in any Python with the repo on its path.
* `analyze(name)` detects tempo + onsets with **librosa** for one file under `MEDIA`
  (`POST /creator/beat` with `{"file": "music_ab12.flac"}`). `librosa` is in
  `requirements.txt`, so the rebuild installs it. **Before** that rebuild the route does not exist
  at all (404, and `/app/sfx.py`/`/app/beat.py` are absent from the container); the
  `BeatUnavailable` → 503 path is only reachable if the dependency is ever removed from the image.
  It never guesses a tempo, and no `res_type` is pinned: `kaiser_fast` would route through
  `resampy`, which librosa does not install, and every 44.1 kHz file would fail to decode.

Path rules: a *name* relative to `MEDIA` only — absolute paths, `..`, blank names and non-audio
suffixes are refused, and the resolved file must stay inside `MEDIA`.

**Activating both lanes** — done 2026-11-21 01:14 (`content-factory` recreated on
`content-factory:0.1.0` @ `sha256:417e551d…`, 1.12 GB). The routes only exist in a rebuilt image
(the container does not bind-mount its source, and `apps/content-factory/Dockerfile` must `COPY`
the two modules, which it now does):

```powershell
## the umbrella `apps` project (it `include`s content-factory/compose.yaml); do NOT run this from
## compose\apps\content-factory -- that path is a different compose project and the container name clashes
docker compose --project-directory C:\lab\compose\apps up -d --build content-factory
## +~490 MB of numpy/scipy/sklearn wheels for the beat lane; the sfx half needs none of it
```

Per `AGENTS.md`, a rebuild that adds packages means refreshing the image's row in
`docs/OPERATIONS.md` — the lane adds no new container and no new Caddy site, but it does change
what is inside one image.

#### 3. Dashboard surface — `GET /creator/sound`

Both lanes are reachable from the dashboard (2026-11-21), one page, one nav entry **Sound**:

* **Sound effects & music beds** — a GET search form, one card per result with a playable CDN
  preview (`<audio preload="none">`), the licence badge, the source page, and an import form that
  posts to `POST /creator/sfx/import-form`. **The form carries only `{"id": …}`**: the licence,
  provider and URL are re-read from `GET /v1/audio/<id>/`, so the page cannot record rights the
  item does not have. Import → `303 ?msg=sfx` (or the item page with `?msg=attached`).
* **Beat grid** — one GET form, two modes: a file name under MEDIA (a `<datalist>` of the audio
  assets already imported, analysed with librosa) or a known BPM + span (pure `beat.grid`). File
  wins when both are filled. The result renders bpm/interval/beats/bars (or duration/sample rate)
  and the first 32 beat or bar marks; nothing is stored.

Layering, deliberately: the page composes the adapters and renders what they return — it holds no
licence rule, no validation and no write. Typed adapter failures become a `.banner.err`; an absent
`sfx`/`beat` module degrades to "not installed"; a dead database renders the standard
"not connected" banner instead of a 500. `beat.ANALYZE_LOCK` keeps the CPU decode to one file at a
time because the page makes that path reachable by any visitor. Tests:
`apps/content-factory/test_creator_ui.py` (fastapi/psycopg stubs, fake adapters, 21 tests).

### Not installed, on purpose

**Manim** (`github.com/ManimCommunity/manim`) — good fit for formula/chart scenes on CPU, but it
is a CLI with a LaTeX/cairo stack: a multi-GB image for an occasional job. Keep it an on-demand
`run --rm` invocation against a pinned image, never a service, and only when a brief actually needs
a rendered equation. No compose block exists for it and none is planned until that happens.

**Remotion** — the assembly lane `README.md` → Open work already names. It needs Node in the content-factory
image, so it is a build decision, not a config toggle. Pointer worth reading first:
`github.com/remotion-dev/skills` (official video skills for coding agents) — it is a skill for
whoever writes the Remotion template, not a runtime dependency.

### The 18-item shortlist: what was adopted, what is a skill, what is noise

"Skill layer" means the repo is a prompt/technique library for an agent, not a service this lab
can host. Links only — **nothing from this list is installed**; clone into `~/.agents/skills/`
when a task actually needs it, and note that `reanimate` overlaps the `reverse-any-video` skill
already installed.

| Repo | What it is | Verdict |
|---|---|---|
| `NiazMorshed2007/reanimate` | rebuild an animation frame by frame from a reference | skill layer (overlaps `reverse-any-video`) |
| `LottieFiles/motion-design-skill` | timing/easing like a trained animator | skill layer — best of the batch for feel |
| `Vincentwei1021/mg-styles-15` | 15 motion styles, one prompt each | skill layer |
| `alchaincyf/huashu-art-motion` | paintings that move, 35 art styles | skill layer |
| `alexgreensh/anidoodle` | doodles and loops in code | skill layer |
| `Leonxlnx/cinetic` | launch films straight from code | skill layer |
| `Tejashmakwana/motionmaxxing` | prompt set for designer-level motion | skill layer |
| `EL4CTEO/blender-skills` | Blender tricks for an agent | skill layer (Blender itself: no spare GPU) |
| `Alchemist0823/three.quarks` | particle system | **rejected** — npm lib for a canvas app this lab does not have |
| `pmndrs/react-postprocessing` | post-processing for three.js | **rejected** — same |
| `cocopon/tweakpane` | parameter sliders | **rejected** — same |
| `storytold/effectcraft` | Rust compositor | **rejected** — no consumer, no lane |
| `m-bain/whisperX` | word-level timestamps | **rejected for now** — needs GPU headroom the 1060 does not have; `whisper.cpp` already burns SRT |
| `FFmpeg/FFmpeg` | encode/output | **already have** — `render.py` drives it |
| `ManimCommunity/manim` | formulas to animation | planned CLI, above |
| `remotion-dev/skills` | official Remotion agent skills | pointer for the planned lane |
| `librosa/librosa` | beat detection | **adopted** — `beat.py` (rebuild to activate) |
| `api.openverse.org/v1/` | free sounds and music | **adopted** — `sfx.py` |

### Verify

```powershell
cd C:\lab\apps\content-factory
python -m unittest test_sfx test_beat -v      # 79 tests, hermetic (fake urlopen, fake librosa, fake DB)
```

After the rebuild (routes exist only in a rebuilt image — the container does not bind-mount source):

```powershell
## anonymous Openverse search (token from D:\lab-data\exports\app-basic-auth.txt)
curl.exe -s -H "x-api-key: <factory token>" "https://factory.lab.internal/creator/sfx/search?q=rain&per_page=3"
## beat grid, no librosa needed
curl.exe -s -X POST -H "x-api-key: <factory token>" -H "content-type: application/json" `
  -d '{"bpm":120,"seconds":30}' https://factory.lab.internal/creator/beat
## lane status (auth=anonymous, beat.available=false until the rebuild)
curl.exe -s -H "x-api-key: <factory token>" https://factory.lab.internal/creator/providers
```

`docs/CONTENT.md` stays the operator walkthrough; this file is the motion/sound decision log.

## Creative recipes

**What.** Local image recipes with one registry: `apps/content-factory/recipes.py` (graph + domain,
tags, model files, `vram_mb`, licence, `cost`). Committed copies: `compose/heavy/workflows/<file>.json`,
`recipes.json` (catalog), `models.sha256` (model manifest). `test_recipes.py` pins all three to the
module. Agents choose with the `lab-creative` skill (`C:\lab\skills\lab-creative`).

**API.** `GET /recipes` lists the catalog with `runnable`. `POST /generate-image` takes `recipe` (it
overrides the legacy `engine`, which maps sdxl→`photo-sdxl` and zimage→`photo-zimage`).

**Gate ($0).** `require_runnable` refuses `cost≠0`, a licence off the allowlist (openrail++,
apache-2.0, bsd-3-clause) and `vram_mb > 6000`, with HTTP 400 before any GPU work.

**Reproducibility.** The asset row gets `recipe` (`id@version`), `seed`, `workflow_sha256` (canonical
JSON of the built graph, minus the per-run output prefix) and `model_sha256` (from the manifest; NULL
when the model file is env-overridden). Pass a non-zero seed; `seed=0` means random.

**QC.** `qc.py` (ffprobe/ffmpeg, no GPU). Image: size matches the request, not black (YAVG < 20),
not flat (luma range < 24). Video (ready, not wired yet): `blackdetect` > 20 %, `freezedetect` > 50 %,
`ebur128` outside −24..−9 LUFS. The result goes in `asset.qc`. A QC failure flags the asset and
never blocks review.

**Ref recipes (2026-11-22).** `character-sdxl` (IP-Adapter Plus SDXL + ViT-H, Apache-2.0; node
`cubiq/ComfyUI_IPAdapter_plus@a0f451a`, GPL-3) and `motion-ltxv` (LTX-Video 2B Q4_K_M GGUF, RAIL-M; T5
Q4_K_M; native LTXV nodes) take `ref_asset_id`, uploaded to ComfyUI as `cf_ref_<id>`. Measured on the
GTX 1060: character 142 s, motion 522 s for 49 frames at 512x640. Pascal trap: IP-Adapter builds fp16
K/V while ComfyUI computes fp32 (manual cast) -> dtype error; the recipe adds `ModelComputeDtype=fp16`.
Custom nodes are pinned by commit in the heavy entrypoint (`node()` helper; GGUF `6ea2651`).
Model hashes match the Hugging Face LFS oids (`models.sha256`).

**Free cloud lanes (2026-11-22, `cloudgen.py`).** `photo-flux-cf` = Cloudflare Workers AI
FLUX.1-schnell (free plan 10,000 Neurons/day, "further operations will fail with an error"; ~4.8
Neurons/512px tile + 9.6/step). `motion-ltxv13b-hf` = HF ZeroGPU Space `Lightricks/ltx-video-distilled`
`/image_to_video` over the plain Gradio HTTP API (free account 5 GPU-min/day); its licence
(`ltxv-owl-0.9.8`) is not on the allowlist yet, so it is refused until reviewed. Both are unconfigured
by default (`CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_AI_TOKEN`, `HF_TOKEN` empty in compose) and report it in
`/creator/providers.cloud`. Rejected: `mir-ashiq/VibesAI-api` (reverse-engineered Meta Vibes, session
cookies, likely ToS breach); Gemini Veo/Imagen (paid only).

**Decisions (2026-11-22).** The official Comfy MCP is not registered: it would be a second ComfyUI
driver, bypass `_GPU_LOCK`/provenance/review, and bring `install_node`/`partner_generate`.
Freefield (MIT) is a reference only (its apps need 12–44 GB). Next, behind a benchmark: LTX-Video 2B
GGUF and Wan 2.2 5B GGUF i2v (needs a VM-memory test), and a VLM judge (`qwen2.5vl:3b`, run after a
batch with `keep_alive:0`). Licences: ⛔ FLUX.1-dev, HunyuanVideo; 🟡 LTX-Video OWL, SD3.5.

## Related

[README](../README.md) · [AGENTS](../AGENTS.md) · [Architecture](ARCHITECTURE.md) · [Operations](OPERATIONS.md) · [Content](CONTENT.md) · [Agent tooling](AGENT-TOOLING.md)
