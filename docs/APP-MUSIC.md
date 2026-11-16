# APP-MUSIC — ACE-Step v1 music on the existing ComfyUI lane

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

## Model files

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

### Download method (worth reusing)

Hugging Face CDN throttles this host to **~594 KB/s per connection** (measured over 100 s; a 25 MB
Cloudflare test from the same host did 19.2 MB/s, so the link is not the limit — the single HF
connection is). A single `curl -L --fail --retry 3 -o` would have needed ~3.6 h. Instead: same URL,
12 parallel `Range` requests via `curl.exe -L --fail --retry 5 -r start-end -o partNN`, then
concatenate in order and verify size + SHA-256:

```powershell
# measured: single connection ~594 KB/s (would be ~3.6 h) vs 3 min 12 s for 7.17 GiB in 12 x 642 MB
# chunks (~37.5 MB/s aggregate)
$n = 12; $size = [long]7699743341; $chunk = [long][math]::Ceiling($size / $n)
# ... 12 x Start-Process curl.exe -L --fail --retry 5 -r "$s-$e" -o partNN, wait, then:
# concatenate part00..part11 with FileStream.CopyTo into the final path, then
(Get-FileHash -Algorithm SHA256 'D:\lab-data\models\comfyui\checkpoints\ace_step_v1_3.5b.safetensors').Hash
```

## Workflow — `compose/heavy/workflows/ace-step-music.json`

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

## How to invoke

From **content-factory** (the only container that bridges `core_gpu`). content-factory has no
`curl`/`wget`, and its existing `/generate-image` already uses Python + `httpx`; use `urllib` or
that client:

```python
import json, pathlib, time, urllib.request

BASE = "http://comfyui:18188"
wf = json.loads(pathlib.Path("/wf/ace-step-music.json").read_text())  # ship the repo JSON into the
# image (COPY …), or inline the 10-node dict the way /generate-image does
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
# -> {"prompt_id": "ba532e5c-…", "number": 2, "node_errors": {}}      (empty node_errors = graph accepted)
docker exec comfyui curl -s http://127.0.0.1:18188/history/ba532e5c-ec01-479a-82bf-40529bbedfba
```

This exact path was executed as the acceptance test for the committed artifact (run 3 below), so the
checked-in JSON is proven submittable as-is.

## Observed results (this host, 2026-11-16)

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

## Integration hook for content-factory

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

## Rollback

Nothing was added to compose, no image, no package, no restart. To remove the capability:

```powershell
# frees 7.17 GiB; ComfyUI re-lists the folder on the next request, no restart needed
Remove-Item 'D:\lab-data\models\comfyui\checkpoints\ace_step_v1_3.5b.safetensors' -Force
# optional: generated audio (~2 MB) and the repo artifacts
Remove-Item 'D:\lab-data\media\comfyui\music' -Recurse -Force
Remove-Item 'C:\lab\compose\heavy\workflows\ace-step-music.json','C:\lab\docs\APP-MUSIC.md' -Force
```

## If it ever OOMs / fails (not reached here — documented fallback)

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
