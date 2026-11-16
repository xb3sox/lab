# comfyui-build — locally built ComfyUI on CUDA 12.6 / Ubuntu 24.04 (candidate, NOT in production)

Goal: replace `ghcr.io/ai-dock/comfyui:v2-cuda-12.1.1-base-22.04@sha256:9f99d538…`
(CUDA 12.1.1 / Ubuntu 22.04, **106 CRITICAL / 90 fixable / 1972 HIGH** in `docs/SECURITY-SCAN.md`)
with a locally built image on a current base that runs every committed workflow.

**Status: candidate built and partly verified, switch ABORTED on 2026-11-16.** `compose/heavy/compose.yaml`
was not changed; the ai-dock image above is still what runs. This directory is kept so the next attempt
starts from a working build, not from zero.

## Build recipe

| Input | Pin |
|---|---|
| Base | `nvidia/cuda:12.6.3-cudnn-runtime-ubuntu24.04@sha256:8aef630a54bc5c5146ae5ce68e6af5caa3df0fb690bb91544175c91f307e4356` |
| Python | 3.12.3 (Ubuntu 24.04 `python3` in a venv at `/opt/venv`) |
| PyTorch | `torch==2.6.0+cu126`, `torchvision==0.21.0+cu126`, `torchaudio==2.6.0+cu126` from `https://download.pytorch.org/whl/cu126` |
| ComfyUI | tag `v0.3.77`, commit `59afc3984868289f808d02fa5cd180edfb2de240` (asserted by the build) |
| ComfyUI-GGUF | `6ea2651e7df66d7585f6ffee804b20e92fb38b8a` |
| ComfyUI_essentials | `ef704350e7d44d3dc744d1b386cc65dd3e93a090` |
| ComfyUI-Manager | `cb8bcd7edfeac570179a564cb2f97002d7b68dc0` |
| Python packages | `constraints.txt` = `pip freeze` of the working ai-dock env minus the cu121-bound packages (see the header) |
| Runtime user | `ubuntu` (uid 1000, already in the CUDA base; no useradd) |

Entrypoint: `python main.py --listen 0.0.0.0 --port 18188 --lowvram --preview-method none --disable-auto-launch`
(port 18188 because the app's `COMFY_URL` is `http://comfyui:18188`; no cloudflared, no supervisor, no
ai-dock `init.sh`).

Build (image id of the tested build: `561817329cfd`, 10.4 GB):

```powershell
docker build -t comfyui:cu126-candidate C:\lab\compose\heavy\comfyui-build
```

### Why cu126 and not cu128/cu130

The GTX 1060 is compute capability 6.1 (Pascal). PyTorch's CUDA 12.6 wheels are the last ones still
compiled for Pascal/Maxwell; the cu128/cu129 line dropped them and CUDA 13 dropped everything below
sm_75. The build asserts `sm_60/sm_61` is present; measured on the built image:

```
torch.cuda.get_arch_list() == ['sm_50','sm_60','sm_70','sm_75','sm_80','sm_86','sm_90']
torch.cuda.get_device_capability(0) == (6, 1)
```

### Two host-network workarounds baked into the Dockerfile (keep them)

- **apt sources forced to https** + `Acquire::Retries=5`: the plain-HTTP Ubuntu mirror is served
  through a cache on this host that returned a stale `noble-updates/main` Packages index, and apt
  aborted the first build with `Hash Sum mismatch`. HTTPS is integrity-checked end to end.
- **Custom nodes fetched as codeload commit tarballs**, not `git clone`: a full clone of
  ComfyUI-Manager stalled for >5 min on this host. The SHA in the URL is the pin.
- `xformers`/`triton` are deliberately not installed (they are locked to a torch version); ComfyUI
  falls back to PyTorch SDPA — the log line is `Using pytorch attention`.

## What was verified before the abort

Verified on the throwaway container (same GPU reservation, model/output mounts, `core_gpu`, no
published ports, `cap_drop: ALL`, `no-new-privileges`):

- `/system_stats`: `comfyui_version 0.3.77`, `python 3.12.3`, `pytorch 2.6.0+cu126`,
  device `cuda:0 NVIDIA GeForce GTX 1060 6GB`, 6442188800 bytes VRAM.
- `object_info`: every node class the four committed workflows need is present
  (`UnetLoaderGGUF`, `TextEncodeAceStepAudio`, `EmptyAceStepLatentAudio`, `VAEDecodeAudio`,
  `UpscaleModelLoader`, `ModelSamplingAuraFlow`, `LatentOperationTonemapReinhard`, …).
- **SDXL text-to-image: PASSED.** 86.2 s wall clock, peak VRAM 5211 MiB of 6144 MiB,
  output `D:\lab-data\media\comfyui\smoke\sdxl_candidate_00001_.png` (841,691 bytes, 768×768) —
  the same graph and defaults the app posts in `apps/content-factory/main.py` (`engine="sdxl"`,
  RealVisXL_V5.0_Lightning_fp16, 768×768, 5 steps, cfg 1.5, dpmpp_sde/sgm_uniform).
- Not reached: **Z-Image** (blocker below), **ACE-Step 10 s**, **Real-ESRGAN 4× upscale**.

## The blocker: Z-Image lane exhausts the Docker Desktop VM (two wedge events)

ComfyUI 0.3.77 on torch 2.6.0+cu126 logs `Enabled pinned memory 19003.0` — async weight offloading
sized from the VM's 20 GB RAM. The Z-Image lane loads a 7.5 GB Qwen3-4B text encoder plus a 3.6 GB
GGUF UNet on a 6 GB Pascal card at `--lowvram`, and that pushes the pinned pool into the VM ceiling:

```
free -m (inside docker-desktop): total 20003  used 19227  free 108   swap 4096/4096 FULL
```

Both wedges needed `wsl --terminate docker-desktop` from outside:
1. old `comfyui` (~8.8 GB RSS) **and** the candidate loaded at the same time;
2. the candidate alone, mid-Z-Image (GPU stuck at ~5006 MiB / 4–5 % util, `docker exec`/`docker ps`
   timing out, `docker stop` not landing).

After each recovery the stack came back; the old `comfyui` image is still the one in compose and it
were re-verified serving `/system_stats` (0.3.77) afterwards.

## Exact next step

ComfyUI **v0.3.77 already has the flags** (`comfy/cli_args.py`, verified against the tag source):

```
parser.add_argument("--async-offload", nargs='?', const=2, type=int, default=None, ... "Enabled by default on Nvidia.")
parser.add_argument("--disable-async-offload", action="store_true", help="Disable async weight offloading.")
parser.add_argument("--disable-pinned-memory", action="store_true", help="Disable pinned memory use.")
```

So: add `--disable-async-offload` (and `--disable-pinned-memory` if it still climbs) to the
`ENTRYPOINT` in the `Dockerfile`, then retry — Z-Image **first**, with only one ComfyUI instance
alive, watching `wsl -d docker-desktop -e free -m` while it runs. Expect some extra runtime and
page-mapped weight loads in exchange for no pinned-host-memory spike.

## Rules for the next swap test

- **Only one ComfyUI instance may run during a swap test.** `docker stop comfyui` before starting the
  candidate, and free the candidate before starting the old one again. Two instances on this 20 GB
  VM wedge the Docker engine (no docker API, no WSL shell) and take the whole stack down until the
  engine is restarted.
- Keep the test on the throwaway container (`--name comfyui-candidate`, `core_gpu`, `--gpus all`,
  the two bind mounts, no published ports). Do not switch compose until all four workflows pass.
- If the VM starts swapping, abort and remove the candidate; do not retry blindly.
- Z-Image's app-side deadline is 900 s (`main.py`), ACE-Step's is 600 s (`music.py`) — treat a
  workflow slower than that as a failure even if it eventually completes.

## Known-deferred node dependencies

`ComfyUI_essentials`' requirements are not installed as a file: `transparent-background` pulls
`flet` → `httpx` → `httpcore 1.x` (h11<0.15) while `huggingface-hub` 2.x pulls `httpx2` →
`httpcore2` (h11>=0.16). Those ranges are disjoint; the old ai-dock env only "had" it as an
inconsistent pip state. Installed instead: `numba`, `colour-science`, `rembg` (the node pack loads;
it imports these lazily inside node functions). `pixeloe` and `transparent-background` are the only
gaps and only the `PixelOE` / `TransparentBackground` segmentation nodes need them — no committed
workflow uses either. Add them once the flet/httpx2 conflict has an upstream fix.

## Verification harness

`smoke-workflows.py` posts the four committed graphs (same node ids, models and defaults as
`apps/content-factory/{main,music,upscale}.py` and `compose/heavy/workflows/*.json`) to
`/prompt`, polls `/history`, checks the output files exist, and reports wall time plus peak VRAM
sampled from `nvidia-smi`:

```powershell
docker cp C:\lab\compose\heavy\comfyui-build\smoke-workflows.py comfyui-candidate:/tmp/
docker exec comfyui-candidate python /tmp/smoke-workflows.py --base-url http://127.0.0.1:18188
```
