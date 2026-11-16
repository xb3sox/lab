#!/usr/bin/env python3
"""Run the four committed ComfyUI workflows against a running server and report pass/fail.

This is the acceptance test for the locally built image (compose/heavy/comfyui-build/Dockerfile). The
graphs are the same ones the app submits - copied from apps/content-factory/{main,music,upscale}.py
and compose/heavy/workflows/*.json - so a pass here means the graphs the app POSTs still execute, not
that some hand-written test graph does.

Run inside the ComfyUI container (or anywhere that can reach it):

    python smoke-workflows.py --base-url http://127.0.0.1:18188

Exit code 0 only if every requested workflow produced its output file.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

# Same model names main.py uses (COMFY_CKPT / Z_UNET / Z_CLIP / Z_VAE defaults).
CKPT = "RealVisXL_V5.0_Lightning_fp16.safetensors"
Z_UNET = "z-image-turbo-Q4_K_M.gguf"
Z_CLIP = "qwen_3_4b.safetensors"
Z_VAE = "ae.safetensors"
UPSCALE_MODEL = "RealESRGAN_x4plus.pth"
ACESTEP_CKPT = "ace_step_v1_3.5b.safetensors"


def _post_json(url: str, body: dict, timeout: float = 60.0) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _get_json(url: str, timeout: float = 30.0):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read())


class VramSampler:
    """Peak `nvidia-smi` memory.used while a prompt runs; None when nvidia-smi is unavailable."""

    def __init__(self) -> None:
        self.peak_mb: int | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _used_mb(self) -> int | None:
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=10, check=True,
            ).stdout.strip().splitlines()[0]
            return int(out)
        except Exception:
            return None

    def _loop(self) -> None:
        while not self._stop.wait(1.0):
            used = self._used_mb()
            if used is not None and (self.peak_mb is None or used > self.peak_mb):
                self.peak_mb = used

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=10)


def submit_and_wait(base: str, workflow: dict, timeout: float) -> tuple[dict, str, float, int | None]:
    """POST /prompt, poll /history/<id> like the app does, return (history entry, id, seconds, peak MiB)."""
    with VramSampler() as sampler:
        started = time.time()
        reply = _post_json(f"{base}/prompt", {"prompt": workflow, "client_id": "factory"})
        prompt_id = reply.get("prompt_id")
        if not prompt_id:
            raise SystemExit(f"/prompt returned no prompt_id: {reply}")
        while time.time() - started < timeout:
            time.sleep(2)
            history = _get_json(f"{base}/history/{urllib.parse.quote(prompt_id, safe='')}")
            entry = history.get(prompt_id) if isinstance(history, dict) else None
            if entry:
                status = (entry.get("status") or {}).get("status_str")
                if status == "error":
                    raise SystemExit(f"prompt {prompt_id} failed: {json.dumps(entry)[:2000]}")
                if entry.get("outputs"):
                    return entry, prompt_id, round(time.time() - started, 1), sampler.peak_mb
        raise SystemExit(f"prompt {prompt_id} did not finish within {int(timeout)} s")


def _outputs(entry: dict) -> list[dict]:
    files: list[dict] = []
    for node_out in (entry.get("outputs") or {}).values():
        for value in node_out.values():
            if isinstance(value, list):
                files.extend(item for item in value if isinstance(item, dict) and item.get("filename"))
    return files


def sdxl_workflow(prompt: str, prefix: str) -> dict:
    """apps/content-factory/main.py, engine="sdxl" branch (ImgIn defaults: 768x768, 5 steps, cfg 1.5)."""
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": CKPT}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["1", 1]}},
        "3": {"class_type": "CLIPTextEncode",
              "inputs": {"text": "blurry, low quality, watermark, text", "clip": ["1", 1]}},
        "4": {"class_type": "EmptyLatentImage", "inputs": {"width": 768, "height": 768, "batch_size": 1}},
        "5": {"class_type": "KSampler", "inputs": {
            "model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0], "latent_image": ["4", 0],
            "seed": 12345, "steps": 5, "cfg": 1.5,
            "sampler_name": "dpmpp_sde", "scheduler": "sgm_uniform", "denoise": 1.0}},
        "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
        "7": {"class_type": "SaveImage", "inputs": {"images": ["6", 0], "filename_prefix": prefix}},
    }


def zimage_workflow(prompt: str, prefix: str) -> dict:
    """apps/content-factory/main.py, engine="zimage" branch."""
    return {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": Z_UNET}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": Z_CLIP, "type": "lumina2"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": Z_VAE}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "5": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 0]}},
        "6": {"class_type": "EmptySD3LatentImage", "inputs": {"width": 768, "height": 768, "batch_size": 1}},
        "7": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3.0}},
        "8": {"class_type": "KSampler", "inputs": {
            "model": ["7", 0], "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["6", 0],
            "seed": 12345, "steps": 8, "cfg": 1.0,
            "sampler_name": "res_multistep", "scheduler": "simple", "denoise": 1.0}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": prefix}},
    }


def music_workflow(seconds: float = 10.0) -> dict:
    """compose/heavy/workflows/ace-step-music.json verbatim (it is what music.py posts)."""
    return {
        "checkpoint": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ACESTEP_CKPT}},
        "model_sampling": {"class_type": "ModelSamplingSD3",
                           "inputs": {"model": ["checkpoint", 0], "shift": 5.0}},
        "tonemap": {"class_type": "LatentOperationTonemapReinhard", "inputs": {"multiplier": 1.0}},
        "latent_cfg": {"class_type": "LatentApplyOperationCFG",
                       "inputs": {"model": ["model_sampling", 0], "operation": ["tonemap", 0]}},
        "text_encode": {"class_type": "TextEncodeAceStepAudio", "inputs": {
            "clip": ["checkpoint", 1],
            "tags": "epic cinematic hip hop, 90 bpm, deep 808 bass, warm grand piano, vinyl crackle, "
                    "thoughtful, instrumental",
            "lyrics": "[inst]", "lyrics_strength": 0.99}},
        "negative_zero_out": {"class_type": "ConditioningZeroOut",
                              "inputs": {"conditioning": ["text_encode", 0]}},
        "empty_latent": {"class_type": "EmptyAceStepLatentAudio",
                         "inputs": {"seconds": seconds, "batch_size": 1}},
        "sampler": {"class_type": "KSampler", "inputs": {
            "model": ["latent_cfg", 0], "seed": 42, "steps": 30, "cfg": 5.0,
            "sampler_name": "euler", "scheduler": "simple",
            "positive": ["text_encode", 0], "negative": ["negative_zero_out", 0],
            "latent_image": ["empty_latent", 0], "denoise": 1.0}},
        "vae_decode": {"class_type": "VAEDecodeAudio",
                       "inputs": {"samples": ["sampler", 0], "vae": ["checkpoint", 2]}},
        "save_audio": {"class_type": "SaveAudio",
                       "inputs": {"audio": ["vae_decode", 0], "filename_prefix": "music/ace-step"}},
    }


def upscale_workflow(image_name: str, prefix: str) -> dict:
    """compose/heavy/workflows/upscale-4x.json with the per-call substitutions upscale.py makes."""
    return {
        "load_image": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "upscale_model": {"class_type": "UpscaleModelLoader", "inputs": {"model_name": UPSCALE_MODEL}},
        "upscale": {"class_type": "ImageUpscaleWithModel",
                    "inputs": {"upscale_model": ["upscale_model", 0], "image": ["load_image", 0]}},
        "save_image": {"class_type": "SaveImage",
                       "inputs": {"images": ["upscale", 0], "filename_prefix": prefix}},
    }


def wait_for_server(base: str, timeout: float = 180.0) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            stats = _get_json(f"{base}/system_stats", timeout=10)
            return stats
        except Exception as exc:  # noqa: BLE001 - any failure means "not up yet"
            last = exc
            time.sleep(2)
    raise SystemExit(f"ComfyUI did not answer /system_stats within {int(timeout)} s: {last}")


def require_nodes(base: str, class_types: set[str]) -> None:
    info = _get_json(f"{base}/object_info", timeout=120)
    missing = sorted(c for c in class_types if c not in info)
    if missing:
        raise SystemExit(f"missing node classes (custom nodes not loaded?): {missing}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("COMFY_URL", "http://127.0.0.1:18188"))
    ap.add_argument("--only", default="sdxl,zimage,music,upscale")
    ap.add_argument("--input-dir", default="/opt/ComfyUI/input")
    ap.add_argument("--output-dir", default="/opt/ComfyUI/output")
    args = ap.parse_args()
    base = args.base_url.rstrip("/")
    wanted = [name.strip() for name in args.only.split(",") if name.strip()]

    stats = wait_for_server(base)
    print(f"server: {json.dumps(stats.get('system', {}))}")
    require_nodes(base, {
        "CheckpointLoaderSimple", "CLIPTextEncode", "EmptyLatentImage", "KSampler", "VAEDecode",
        "SaveImage", "UnetLoaderGGUF", "CLIPLoader", "VAELoader", "ConditioningZeroOut",
        "EmptySD3LatentImage", "ModelSamplingAuraFlow", "ModelSamplingSD3",
        "LatentOperationTonemapReinhard", "LatentApplyOperationCFG", "TextEncodeAceStepAudio",
        "EmptyAceStepLatentAudio", "VAEDecodeAudio", "SaveAudio", "LoadImage",
        "UpscaleModelLoader", "ImageUpscaleWithModel",
    })

    # The upscale graph needs a real image in ComfyUI's input dir; take the newest output PNG, which is
    # what the app later feeds it (an asset from the media mount).
    source = None
    for name in sorted(os.listdir(args.output_dir)):
        if name.lower().endswith(".png"):
            source = os.path.join(args.output_dir, name)
    if source is None:
        raise SystemExit(f"no PNG in {args.output_dir} to use as upscale input")
    shutil.copyfile(source, os.path.join(args.input_dir, "candidate_up_input.png"))
    print(f"upscale input: {os.path.basename(source)}")

    jobs = {
        "sdxl": (sdxl_workflow("a red fox in a snowy pine forest at golden hour, cinematic, "
                               "sharp focus, 35mm", "smoke/sdxl_candidate"), 600),
        "zimage": (zimage_workflow("a red fox in a snowy pine forest at golden hour, cinematic, "
                                   "sharp focus, 35mm", "smoke/zimage_candidate"), 900),
        "music": (music_workflow(10.0), 600),
        "upscale": (upscale_workflow("candidate_up_input.png", "smoke/upscale_candidate"), 300),
    }

    results: list[dict] = []
    failed = 0
    for name in wanted:
        workflow, timeout = jobs[name]
        started = time.time()
        try:
            entry, prompt_id, seconds, peak = submit_and_wait(base, workflow, timeout)
        except (SystemExit, urllib.error.URLError) as exc:
            failed += 1
            print(f"FAIL {name}: {exc}")
            results.append({"workflow": name, "ok": False, "error": str(exc)})
            continue
        files = []
        for item in _outputs(entry):
            path = os.path.join(args.output_dir, item.get("subfolder") or "", item["filename"])
            files.append({
                "file": os.path.relpath(path, args.output_dir),
                "bytes": os.path.getsize(path) if os.path.exists(path) else None,
            })
        ok = bool(files) and all(f["bytes"] for f in files)
        failed += 0 if ok else 1
        result = {
            "workflow": name, "ok": ok, "seconds": seconds, "peak_vram_mb": peak,
            "files": files, "prompt_id": prompt_id,
        }
        results.append(result)
        print(f"{'PASS' if ok else 'FAIL'} {name}: {seconds}s, peak VRAM {peak} MiB, "
              f"{json.dumps(files)}")

    print(json.dumps({"results": results, "failed": failed}, indent=2))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
