"""Creative recipes: the one catalog of ComfyUI workflows content-factory may run.

A recipe is a pinned workflow plus the facts an agent needs to choose it and the
facts a reviewer needs to trust it. The fields are domain, tags, model files, VRAM,
licence, cost and default parameters. The shape follows Freefield's
``app.json`` + API-workflow pair (neuregex/freefield, MIT).

Only recipes that fit the lab's GTX 1060 6 GB, cost nothing, and carry a licence on
:data:`LICENCE_ALLOWLIST` can run. :func:`require_runnable` enforces that before
any GPU work starts.

The committed copies live in ``apps/content-factory/comfy-workflows/``: ``<workflow>.json`` for
each graph and ``recipes.json`` for the catalog. ``test_recipes.py`` pins them
equal to what this module builds, the same way ``music.py`` and ``upscale.py``
pin theirs.

Reproducibility: :func:`workflow_sha256` hashes the fully built graph (seed
included), so the same recipe + params + seed gives the same digest. Provenance
stores that digest beside the seed.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from typing import Any

#: Licences cleared for commercial social content (see docs/RUNBOOK.md -> Creative recipes).
LICENCE_ALLOWLIST: frozenset[str] = frozenset({
    "openrail++",      # SDXL / RealVisXL
    "apache-2.0",      # Z-Image-Turbo, Wan 2.2, ACE-Step, Kokoro
    "bsd-3-clause",    # Real-ESRGAN
    "rail-m",          # LTX-Video 0.9 (Lightricks RAIL-M: commercial OK, use restrictions apply)
})
#: VRAM ceiling of the only GPU (GTX 1060 6 GB), minus headroom.
VRAM_BUDGET_MB = 6000

NEGATIVE = "blurry, low quality, watermark, text"


def _env(name: str, default: str) -> str:
    return (os.environ.get(name) or default).strip() or default


def _sdxl_graph() -> dict[str, dict]:
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "{ckpt}"}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "{prompt}", "clip": ["1", 1]}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "{negative}", "clip": ["1", 1]}},
        "4": {"class_type": "EmptyLatentImage",
              "inputs": {"width": "{width}", "height": "{height}", "batch_size": 1}},
        "5": {"class_type": "KSampler", "inputs": {
            "model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0], "latent_image": ["4", 0],
            "seed": "{seed}", "steps": "{steps}", "cfg": "{cfg}",
            "sampler_name": "{sampler}", "scheduler": "{scheduler}", "denoise": 1.0}},
        "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
        "7": {"class_type": "SaveImage", "inputs": {"images": ["6", 0], "filename_prefix": "{prefix}"}},
    }


def _zimage_graph() -> dict[str, dict]:
    return {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": "{unet}"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "{clip}", "type": "lumina2"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "{vae}"}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": "{prompt}", "clip": ["2", 0]}},
        "5": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 0]}},
        "6": {"class_type": "EmptySD3LatentImage",
              "inputs": {"width": "{width}", "height": "{height}", "batch_size": 1}},
        "7": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3.0}},
        "8": {"class_type": "KSampler", "inputs": {
            "model": ["7", 0], "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["6", 0],
            "seed": "{seed}", "steps": "{steps}", "cfg": 1.0,
            "sampler_name": "res_multistep", "scheduler": "simple", "denoise": 1.0}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": "{prefix}"}},
    }


def _character_graph() -> dict[str, dict]:
    """SDXL + IP-Adapter Plus: the reference image ({ref}) keeps the same person across shots."""
    g = _sdxl_graph()
    g["8"] = {"class_type": "CLIPVisionLoader", "inputs": {"clip_name": "{clip_vision}"}}
    g["9"] = {"class_type": "IPAdapterModelLoader", "inputs": {"ipadapter_file": "{ipadapter}"}}
    g["10"] = {"class_type": "LoadImage", "inputs": {"image": "{ref}"}}
    # Pascal runs fp16 weights with fp32 compute, but IP-Adapter builds fp16 K/V -> dtype clash.
    # Computing this graph in fp16 matches them (~2x slower on a GTX 1060, measured 213 s).
    g["12"] = {"class_type": "ModelComputeDtype", "inputs": {"model": ["1", 0], "dtype": "fp16"}}
    g["11"] = {"class_type": "IPAdapterAdvanced", "inputs": {
        "model": ["12", 0], "ipadapter": ["9", 0], "image": ["10", 0], "clip_vision": ["8", 0],
        "weight": "{ref_weight}", "weight_type": "linear", "combine_embeds": "concat",
        "start_at": 0.0, "end_at": 1.0, "embeds_scaling": "V only"}}
    g["5"]["inputs"]["model"] = ["11", 0]
    return g


def _ltxv_graph() -> dict[str, dict]:
    """LTX-Video 2B (GGUF) image-to-video: animates the reference still ({ref}) into a WebM clip."""
    return {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": "{unet}"}},
        "2": {"class_type": "CLIPLoaderGGUF", "inputs": {"clip_name": "{clip}", "type": "ltxv"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "{vae}"}},
        "4": {"class_type": "LoadImage", "inputs": {"image": "{ref}"}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": "{prompt}", "clip": ["2", 0]}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "{negative}", "clip": ["2", 0]}},
        "7": {"class_type": "LTXVImgToVideo", "inputs": {
            "positive": ["5", 0], "negative": ["6", 0], "vae": ["3", 0], "image": ["4", 0],
            "width": "{width}", "height": "{height}", "length": "{length}", "batch_size": 1,
            "strength": 1.0}},
        "8": {"class_type": "LTXVConditioning", "inputs": {
            "positive": ["7", 0], "negative": ["7", 1], "frame_rate": "{fps}"}},
        "9": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "10": {"class_type": "LTXVScheduler", "inputs": {
            "steps": "{steps}", "max_shift": 2.05, "base_shift": 0.95, "stretch": True,
            "terminal": 0.1}},
        "11": {"class_type": "SamplerCustom", "inputs": {
            "model": ["1", 0], "add_noise": True, "noise_seed": "{seed}", "cfg": "{cfg}",
            "positive": ["8", 0], "negative": ["8", 1], "sampler": ["9", 0], "sigmas": ["10", 0],
            "latent_image": ["7", 2]}},
        "12": {"class_type": "VAEDecode", "inputs": {"samples": ["11", 0], "vae": ["3", 0]}},
        "13": {"class_type": "SaveWEBM", "inputs": {
            "images": ["12", 0], "filename_prefix": "{prefix}", "codec": "vp9", "fps": "{fps}",
            "crf": 30.0}},
    }


#: id -> recipe. ``workflow`` names the committed file in apps/content-factory/comfy-workflows/.
#: ``model`` maps a placeholder to (env var, default file name); ``sha256`` values
#: come from ``apps/content-factory/comfy-workflows/models.sha256``.
RECIPES: dict[str, dict[str, Any]] = {
    "photo-sdxl": {
        "version": 1,
        "domain": "photo",
        "tags": ["photo", "product", "portrait", "fast"],
        "summary": "RealVisXL Lightning: photoreal stills in ~5 steps.",
        "workflow": "sdxl-photo.json",
        "graph": _sdxl_graph,
        "out_node": "7",
        "model": {"ckpt": ("COMFY_CKPT", "RealVisXL_V5.0_Lightning_fp16.safetensors")},
        "vram_mb": 5800,
        "est_sec": 40,
        "timeout_s": 300,
        "licence": "openrail++",
        "cost": 0,
        "defaults": {"width": 768, "height": 768, "steps": 5, "cfg": 1.5,
                     "sampler": "dpmpp_sde", "scheduler": "sgm_uniform", "negative": NEGATIVE},
    },
    "photo-zimage": {
        "version": 1,
        "domain": "photo",
        "tags": ["photo", "cinematic-still", "editorial", "quality"],
        "summary": "Z-Image-Turbo GGUF Q4: higher fidelity, slow on 6 GB.",
        "workflow": "zimage-photo.json",
        "graph": _zimage_graph,
        "out_node": "10",
        "model": {"unet": ("Z_UNET", "z-image-turbo-Q4_K_M.gguf"),
                  "clip": ("Z_CLIP", "qwen_3_4b.safetensors"),
                  "vae": ("Z_VAE", "ae.safetensors")},
        "vram_mb": 6000,
        "est_sec": 300,
        "timeout_s": 900,
        "licence": "apache-2.0",
        "cost": 0,
        "defaults": {"width": 768, "height": 768, "steps": 8},
        "min_steps": 8,
    },
    "character-sdxl": {
        "version": 1,
        "domain": "photo",
        "tags": ["character", "consistent-person", "story", "series"],
        "summary": "RealVisXL + IP-Adapter Plus: same person/look as a reference asset (ref_asset_id).",
        "workflow": "character-sdxl.json",
        "graph": _character_graph,
        "out_node": "7",
        "needs_ref": True,
        "model": {"ckpt": ("COMFY_CKPT", "RealVisXL_V5.0_Lightning_fp16.safetensors"),
                  "ipadapter": ("IPADAPTER_MODEL", "ip-adapter-plus_sdxl_vit-h.safetensors"),
                  "clip_vision": ("CLIP_VISION", "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors")},
        "vram_mb": 6000,
        "est_sec": 220,
        "timeout_s": 600,
        "licence": "openrail++",
        "cost": 0,
        "defaults": {"width": 768, "height": 960, "steps": 6, "cfg": 1.5,
                     "sampler": "dpmpp_sde", "scheduler": "sgm_uniform", "negative": NEGATIVE,
                     "ref_weight": 0.5},
    },
    "motion-ltxv": {
        "version": 1,
        "domain": "cinematic",
        "tags": ["motion", "video", "i2v", "camera-move", "animate-still"],
        "summary": "LTX-Video 2B GGUF: animates a still (ref_asset_id) into a ~2 s WebM clip.",
        "workflow": "motion-ltxv.json",
        "graph": _ltxv_graph,
        "out_node": "13",
        "needs_ref": True,
        "media": "video",
        "model": {"unet": ("LTXV_UNET", "ltx-video-2b-v0.9-Q4_K_M.gguf"),
                  "clip": ("LTXV_CLIP", "t5-v1_1-xxl-encoder-Q4_K_M.gguf"),
                  "vae": ("LTXV_VAE", "LTX-Video-VAE-BF16.safetensors")},
        "vram_mb": 6000,
        "est_sec": 600,
        "timeout_s": 1800,
        "licence": "rail-m",
        "cost": 0,
        "defaults": {"width": 512, "height": 640, "length": 49, "fps": 24, "steps": 25, "cfg": 3.0,
                     "negative": "worst quality, blurry, jittery, distorted, watermark, text"},
    },
}

# Free-tier cloud lanes (cloudgen.py): no ComfyUI graph, no local GPU; fail closed without a token.
RECIPES["photo-flux-cf"] = {
    "version": 1, "domain": "photo", "provider": "cloudflare",
    "tags": ["photo", "product", "ad-still", "quality", "cloud-free-tier"],
    "summary": "FLUX.1-schnell on Cloudflare Workers AI free tier (10k Neurons/day, errors when spent).",
    "workflow": None, "graph": None, "out_node": None,
    "model": {"model": ("CF_FLUX_MODEL", "@cf/black-forest-labs/flux-1-schnell")},
    "vram_mb": 0, "est_sec": 10, "timeout_s": 300, "licence": "apache-2.0", "cost": 0,
    "defaults": {"steps": 4},
}
RECIPES["motion-ltxv13b-hf"] = {
    "version": 1, "domain": "cinematic", "provider": "hf-zerogpu", "needs_ref": True,
    "media": "video",
    "tags": ["motion", "video", "i2v", "cloud-free-tier", "quality"],
    "summary": "LTX-Video 0.9.8 13B distilled on a HF ZeroGPU Space (5 GPU-min/day free).",
    "workflow": None, "graph": None, "out_node": None,
    "model": {"model": ("HF_LTXV_SPACE", "Lightricks/ltx-video-distilled")},
    "vram_mb": 0, "est_sec": 120, "timeout_s": 600,
    # LTXV 0.9.8 Open Weights License: not reviewed yet -> refused until it is added to the allowlist.
    "licence": "ltxv-owl-0.9.8", "cost": 0,
    "defaults": {"duration": 2.0},
}

#: Legacy ``engine`` names on POST /generate-image -> recipe id.
ENGINE_TO_RECIPE: dict[str, str] = {"sdxl": "photo-sdxl", "zimage": "photo-zimage"}


class RecipeError(ValueError):
    """Unknown recipe, or one that may not run here (cost, licence, VRAM)."""


def get(recipe_id: str) -> dict[str, Any]:
    try:
        return RECIPES[recipe_id]
    except KeyError:
        raise RecipeError(f"unknown recipe {recipe_id!r}; known: {', '.join(sorted(RECIPES))}") from None


def require_runnable(recipe_id: str) -> dict[str, Any]:
    """Return the recipe, or raise RecipeError if it would spend, break licence, or not fit."""
    r = get(recipe_id)
    if r["cost"] != 0:
        raise RecipeError(f"recipe {recipe_id!r} costs {r['cost']}; paid recipes are refused")
    if r["licence"] not in LICENCE_ALLOWLIST:
        raise RecipeError(f"recipe {recipe_id!r} licence {r['licence']!r} is not on the allowlist")
    if r["vram_mb"] > VRAM_BUDGET_MB:
        raise RecipeError(f"recipe {recipe_id!r} needs {r['vram_mb']} MB VRAM > {VRAM_BUDGET_MB}")
    provider = r.get("provider", "comfy")
    if provider != "comfy":
        import cloudgen
        try:
            cloudgen.require(provider)
        except cloudgen.CloudUnavailable as e:
            raise RecipeError(str(e)) from None
    return r


def model_files(recipe_id: str) -> dict[str, str]:
    """Placeholder -> model file name actually used (env overrides honoured)."""
    return {k: _env(env, default) for k, (env, default) in get(recipe_id)["model"].items()}


#: model file name -> sha256, copied from apps/content-factory/comfy-workflows/models.sha256
#: (``test_recipes.py`` pins the two equal). An env-overridden file not listed here
#: records ``model_sha256 = NULL``; hashing 7 GB per request is not worth it.
MODEL_SHA256: dict[str, str] = {
    "RealVisXL_V5.0_Lightning_fp16.safetensors":
        "fabcadd9330dcc4f9702063428d40b9d4d07168d8acefc819b8d1d9db466b3ec",
    "z-image-turbo-Q4_K_M.gguf":
        "4ab6bceb1f0b82c9e725f123848018eac662a6fc1d467c019e13e701afb7b55c",
    "ltx-video-2b-v0.9-Q4_K_M.gguf":
        "c78e0bdac228d646d490c711afbe052813f62d89837926fc2f4155890bc51a37",
}


def model_sha256(recipe_id: str) -> str | None:
    return MODEL_SHA256.get(primary_model(recipe_id))


def primary_model(recipe_id: str) -> str:
    """The model name provenance records (first model slot)."""
    return next(iter(model_files(recipe_id).values()))


def _fill(node: Any, values: dict[str, Any]) -> Any:
    if isinstance(node, dict):
        return {k: _fill(v, values) for k, v in node.items()}
    if isinstance(node, list):
        return [_fill(v, values) for v in node]
    if isinstance(node, str) and node.startswith("{") and node.endswith("}") and node[1:-1] in values:
        return values[node[1:-1]]
    return node


def build(recipe_id: str, *, prompt: str, seed: int, prefix: str, ref: str | None = None,
          **params: Any) -> tuple[dict, str]:
    """Return (API-format workflow, output node id) for one run. Unknown params are ignored.

    ``ref`` is the ComfyUI input-image name for recipes with ``needs_ref`` (required there).
    """
    r = get(recipe_id)
    if r.get("needs_ref") and not ref:
        raise RecipeError(f"recipe {recipe_id!r} needs a reference image (ref_asset_id)")
    values: dict[str, Any] = dict(r["defaults"])
    values.update({k: v for k, v in params.items() if v is not None and k in r["defaults"]})
    if "min_steps" in r:
        values["steps"] = max(int(values["steps"]), r["min_steps"])
    values.update(model_files(recipe_id))
    values.update(prompt=prompt, seed=int(seed), prefix=prefix)
    if ref:
        values["ref"] = ref
    return _fill(r["graph"](), values), r["out_node"]


def template(recipe_id: str) -> dict:
    """The graph with placeholders, as committed to apps/content-factory/comfy-workflows/<workflow>."""
    return copy.deepcopy(get(recipe_id)["graph"]())


def workflow_sha256(workflow: dict) -> str:
    """sha256 over the canonical JSON of a built workflow, minus the per-run output prefix."""
    wf = copy.deepcopy(workflow)
    for node in wf.values():
        node.get("inputs", {}).pop("filename_prefix", None)   # SaveImage / SaveWEBM per-run name
    blob = json.dumps(wf, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()


def catalog() -> list[dict[str, Any]]:
    """What an agent reads to choose a recipe (committed as apps/content-factory/comfy-workflows/recipes.json)."""
    out = []
    for rid in sorted(RECIPES):
        r = RECIPES[rid]
        provider = r.get("provider", "comfy")
        out.append({
            "id": rid, "version": r["version"], "domain": r["domain"], "tags": r["tags"],
            "summary": r["summary"], "workflow": r["workflow"],
            "models": {k: default for k, (_env_name, default) in r["model"].items()},
            "vram_mb": r["vram_mb"], "est_sec": r["est_sec"], "licence": r["licence"],
            "cost": r["cost"], "defaults": r["defaults"],
            "needs_ref": bool(r.get("needs_ref")), "media": r.get("media", "image"),
            "provider": provider,
        })
    return out
