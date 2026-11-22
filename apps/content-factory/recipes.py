"""Creative recipes: the one catalog of ComfyUI workflows content-factory may run.

A recipe is a pinned workflow plus the facts an agent needs to choose it and the
facts a reviewer needs to trust it. The fields are domain, tags, model files, VRAM,
licence, cost and default parameters. The shape follows Freefield's
``app.json`` + API-workflow pair (neuregex/freefield, MIT).

Only recipes that fit the lab's GTX 1060 6 GB, cost nothing, and carry a licence on
:data:`LICENCE_ALLOWLIST` can run. :func:`require_runnable` enforces that before
any GPU work starts.

The committed copies live in ``compose/heavy/workflows/``: ``<workflow>.json`` for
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

#: Licences cleared for commercial social content (see docs/MEDIA.md -> Creative recipes).
LICENCE_ALLOWLIST: frozenset[str] = frozenset({
    "openrail++",      # SDXL / RealVisXL
    "apache-2.0",      # Z-Image-Turbo, Wan 2.2, ACE-Step, Kokoro
    "bsd-3-clause",    # Real-ESRGAN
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


#: id -> recipe. ``workflow`` names the committed file in compose/heavy/workflows/.
#: ``model`` maps a placeholder to (env var, default file name); ``sha256`` values
#: come from ``compose/heavy/workflows/models.sha256``.
RECIPES: dict[str, dict[str, Any]] = {
    "photo-sdxl": {
        "version": 1,
        "domain": "photo",
        "tags": ["photo", "product", "ad-still", "portrait", "fast"],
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
    return r


def model_files(recipe_id: str) -> dict[str, str]:
    """Placeholder -> model file name actually used (env overrides honoured)."""
    return {k: _env(env, default) for k, (env, default) in get(recipe_id)["model"].items()}


#: model file name -> sha256, copied from compose/heavy/workflows/models.sha256
#: (``test_recipes.py`` pins the two equal). An env-overridden file not listed here
#: records ``model_sha256 = NULL``; hashing 7 GB per request is not worth it.
MODEL_SHA256: dict[str, str] = {
    "RealVisXL_V5.0_Lightning_fp16.safetensors":
        "fabcadd9330dcc4f9702063428d40b9d4d07168d8acefc819b8d1d9db466b3ec",
    "z-image-turbo-Q4_K_M.gguf":
        "4ab6bceb1f0b82c9e725f123848018eac662a6fc1d467c019e13e701afb7b55c",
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


def build(recipe_id: str, *, prompt: str, seed: int, prefix: str, **params: Any) -> tuple[dict, str]:
    """Return (API-format workflow, output node id) for one run. Unknown params are ignored."""
    r = get(recipe_id)
    values: dict[str, Any] = dict(r["defaults"])
    values.update({k: v for k, v in params.items() if v is not None and k in r["defaults"]})
    if "min_steps" in r:
        values["steps"] = max(int(values["steps"]), r["min_steps"])
    values.update(model_files(recipe_id))
    values.update(prompt=prompt, seed=int(seed), prefix=prefix)
    return _fill(r["graph"](), values), r["out_node"]


def template(recipe_id: str) -> dict:
    """The graph with placeholders, as committed to compose/heavy/workflows/<workflow>."""
    return copy.deepcopy(get(recipe_id)["graph"]())


def workflow_sha256(workflow: dict) -> str:
    """sha256 over the canonical JSON of a built workflow, minus the per-run output prefix."""
    wf = copy.deepcopy(workflow)
    for node in wf.values():
        if node.get("class_type") == "SaveImage":
            node.get("inputs", {}).pop("filename_prefix", None)
    blob = json.dumps(wf, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()


def catalog() -> list[dict[str, Any]]:
    """What an agent reads to choose a recipe (committed as compose/heavy/workflows/recipes.json)."""
    out = []
    for rid in sorted(RECIPES):
        r = RECIPES[rid]
        out.append({
            "id": rid, "version": r["version"], "domain": r["domain"], "tags": r["tags"],
            "summary": r["summary"], "workflow": r["workflow"],
            "models": {k: default for k, (_env_name, default) in r["model"].items()},
            "vram_mb": r["vram_mb"], "est_sec": r["est_sec"], "licence": r["licence"],
            "cost": r["cost"], "defaults": r["defaults"],
        })
    return out
