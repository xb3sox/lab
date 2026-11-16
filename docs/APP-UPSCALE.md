# APP-UPSCALE — Real-ESRGAN 4x on the existing ComfyUI lane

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

## Model file

| File | Source | Bytes | SHA-256 | Landed at |
|---|---|---|---|---|
| `RealESRGAN_x4plus.pth` | `lllyasviel/Annotators` on Hugging Face (canonical `RealESRGAN_x4plus` weights, ~64 MB) | 67,040,989 (63.94 MiB) | `4fa0d38905f75ac06eb49a7951b426670021be3018265fd191d2125df9d682f1` | `D:\lab-data\models\comfyui\upscale_models\RealESRGAN_x4plus.pth` |

Download and verification (host):

```powershell
$dst = 'D:\lab-data\models\comfyui\upscale_models\RealESRGAN_x4plus.pth'
curl.exe -L --fail --retry 3 -o $dst 'https://huggingface.co/lllyasviel/Annotators/resolve/main/RealESRGAN_x4plus.pth'
(Get-Item $dst).Length        # 67040989
(Get-FileHash $dst -Algorithm SHA256).Hash.ToLower()
# 4fa0d38905f75ac06eb49a7951b426670021be3018265fd191d2125df9d682f1  <- the documented Real-ESRGAN x4plus hash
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

## Workflow — `compose/heavy/workflows/upscale-4x.json`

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

### ComfyUI execution-cache pitfall (fixed regression)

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

## How to invoke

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
# unique per submission: a constant prefix can be answered from ComfyUI's node cache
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

## The module — `apps/content-factory/upscale.py`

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

### Integration into `main.py` (lead) and the Dockerfile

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

## Live evidence (this host, 2026-11-16)

Real runs from inside the running `content-factory` container, source = the existing **approved**
asset `id=6`, `cf_1_18322820.png` (768×768, 561,340 B). The module was copied in only for the tests
and removed afterwards (see cleanup below); no service was restarted.

### Run A — first, uncached GPU pass (pre-fix code, unique-prefix behaviour not yet in play)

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

### Run B — after the fix, against the *cached* graph (the former 502 repro)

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

## Tests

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

## Limits and notes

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

## Rollback

Nothing was added to compose; no image, package or port. To remove the capability:

```powershell
# frees ~64 MB; ComfyUI re-lists upscale_models/ on the next request, no restart needed
Remove-Item 'D:\lab-data\models\comfyui\upscale_models\RealESRGAN_x4plus.pth' -Force
# generated upscales (MEDIA + ComfyUI output)
Get-ChildItem 'D:\lab-data\media\content-factory' -Filter 'upscale_*' | Remove-Item -Force
Remove-Item 'D:\lab-data\media\comfyui\upscale' -Recurse -Force -ErrorAction SilentlyContinue
# repo artifacts + the module from the image (rebuild content-factory without the Dockerfile COPY)
Remove-Item 'C:\lab\compose\heavy\workflows\upscale-4x.json','C:\lab\apps\content-factory\upscale.py','C:\lab\apps\content-factory\test_upscale.py','C:\lab\docs\APP-UPSCALE.md' -Force
```

Existing DB rows that point at deleted upscale files would be reported by `provenance.missing_provenance()`
/ the dashboard as broken files; delete those `asset` rows first if a hard rollback is required.
