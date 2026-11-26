---
name: lab-creative
description: Make cinematic stills, product/ad photography, animation, VFX and 3D/brand assets on this lab at zero cost, using local recipes only. Use when a task asks for an image, product shot, ad creative, social visual, storyboard, camera move, turntable, motion clip or asset pack generated here. Covers recipe choice, prompt craft per domain, the zero-cost/licence gate, QC, reproducibility and what the 6 GB GPU cannot do.
---

# Lab Creative: local recipes, zero cost, reviewed

There is one driver: the **content-factory API** (`https://factory.lab.internal`). It owns the
GPU lock, provenance, QC and the review queue. Do not call ComfyUI directly, and do not add a
ComfyUI MCP: that would be a second driver.

## Hard rules 🚫
- **Zero cost.** Use only recipes with `runnable: true` from `GET /recipes`. Never use unofficial/reverse-engineered
  wrappers (e.g. VibesAI-api: Meta session cookies, likely ToS breach). Never call paid tools for
  generation: Higgsfield, Comfy Cloud, kie/fal/Replicate/WaveSpeed, Blender `generate_3d`, or any
  `partner_*` node. If the user wants a paid lane, stop and ask; budgets come first (`AGENTS.md`).
- **Licence.** The recipe `licence` must be on the allowlist (openrail++, apache-2.0,
  bsd-3-clause). Never FLUX.1-dev or HunyuanVideo for commercial work.
- **Review.** Every output lands as `pending`. A human approves it at `/review`. Never approve
  your own output.
- **GPU.** The lab no longer runs ComfyUI (dropped 2026-11-26). ComfyUI recipes, music and
  upscale work only when `COMFY_URL` points at a ComfyUI; if `/health/comfy` fails, say so and
  use `photo-flux-cf`, stock or `/creator/design` instead.

## Call ⚙️
```powershell
$H = @{ 'x-api-key' = $env:CF_TOKEN }; $F = 'https://factory.lab.internal'
Invoke-RestMethod "$F/recipes" -Headers $H                       # catalog: id, domain, tags, vram, licence
Invoke-RestMethod "$F/generate-image" -Method Post -Headers $H -ContentType 'application/json' `
  -Body (@{ brand='acme'; recipe='photo-sdxl'; prompt='...'; width=832; height=1216; seed=42 } | ConvertTo-Json)
# -> asset_id, url, recipe ("photo-sdxl@1"), seed, qc {ok, checks, issues}
```
Pass an explicit non-zero `seed` whenever the result must be reproducible (`seed=0` is random).
The asset row stores `recipe`, `seed`, `workflow_sha256`, `model_sha256` and `qc`. The same
recipe, params and seed give the same `workflow_sha256`.

## Choose a recipe 🎯
| Need | Recipe | Why |
|---|---|---|
| fast photoreal, product, ad still, portrait | `photo-sdxl` | about 40 s, 5 steps |
| editorial or cinematic still, finer detail | `photo-zimage` | slow (about 5 min), better fidelity |
| same person/look across shots | `character-sdxl` + `ref_asset_id` (`ref_weight` 0.5 default; higher copies the scene) | about 2.5 min |
| animate a still (2 s, 512x640, WebM) | `motion-ltxv` + `ref_asset_id` | about 9 min; describe the camera move |
| higher-quality still, no local GPU | `photo-flux-cf` (Cloudflare free tier, FLUX-schnell) | needs `CF_ACCOUNT_ID`+`CF_API_TOKEN`; errors (never bills) after 10k Neurons/day |
| higher-quality motion | `motion-ltxv13b-hf` (HF ZeroGPU, 5 GPU-min/day) | refused until the LTXV 0.9.8 licence is reviewed; needs `HF_TOKEN` |
| 4x upscale of an approved still | `POST /creator/upscale/{asset_id}` (Real-ESRGAN) | about 2.3 GB VRAM |
| music bed | `POST /creator/music` (ACE-Step) | evicts image models; batch music separately |
| voice | Kokoro TTS (CPU) | no GPU |
| final video: cuts, captions, beat, sfx | `POST /creator/render/{content_version_id}` (FFmpeg) | CPU |
| 3D product turntable, camera blocking, set dressing | Blender MCP (`execute_blender_code`, `search_assets` Poly Haven) | local; `generate_3d` is banned |

Social sizes: 1080x1920 (9:16 reels and stories), 1080x1350 (4:5 feed), 1080x1080. Generate at
the nearest multiple of 64 (832x1216, 896x1152, 1024x1024), then upscale or crop.

## Prompt craft by domain ✍️
- **Cinematic:** shot size + lens + light + grade. *"medium close-up, 50mm, f/1.8 shallow depth,
  golden hour rim light, teal-orange grade, anamorphic flare, 35mm film grain"*. Camera moves
  (dolly-in, orbit, crane, whip-pan) are for video. Until a video recipe ships, storyboard them as
  stills: 3 key frames with the same seed and shifted framing.
- **Photography:** subject, setting, light source, camera body/lens, then texture. Keep negative
  prompts short; Lightning SDXL ignores long ones.
- **Ads, posts, stories, banners:** never a diffusion model. Use `POST /creator/design`
  (HTML template -> PNG via browserless; exact text, vendored fonts): `template` bold|photo,
  `size` feed|story|square, `headline` (`*word*` = accent), `body`, `tag`, `cta`, `stats`, `accent`.
  For a photo background, first make the photo (`photo-zimage` + 4x upscale, stock, or the
  owner's product shot), then pass it as `photo_asset_id`. No text in image prompts.
  Set each brand's kit once (`POST /brands` with `kit`: accent, footer, tag, cta,
  logo_asset_id); designs then only need `brand` + `headline`.
- **Animation:** consistent character means a fixed seed plus an identical character block in
  every prompt. Motion comes from Blender (keyframes) or FFmpeg (Ken Burns `zoompan`, parallax
  layers).
- **VFX:** composite in FFmpeg (`overlay`, `colorkey`, `lut3d`, `gblur`, `vignette`, `noise`) or
  Blender compositor. Relight means rendering in Blender with an HDRI from Poly Haven.
- **Assets:** for icons, textures, patterns and mockups, use square sizes, *"flat, centered,
  isolated on white"*, then remove the background in post.

## Iterate 🔁
1. Generate. Read `qc.issues`: black, flat or wrong-size output means fix the params, not the
   prompt.
2. At most **2 retries**: a new seed, or one prompt change at a time. Keep the best and report
   all seeds.
3. Taste is the human's call at `/review`. Do not loop to chase it.

## Cannot do locally (GTX 1060 6 GB) ⛔
Lipsync avatars, long or high-res text-to-video, FLUX-class models, 12–44 GB Freefield apps. Short
image-to-video ships as `motion-ltxv` (2 s, 512x640); Wan 2.2 5B is not benchmarked. Say
so plainly instead of reaching for a paid tool.

## Add a recipe ➕
1. Add the graph and metadata to `apps/content-factory/recipes.py`. Placeholders use `{name}`.
   Include `vram_mb`, `licence` and `cost: 0`.
2. Regenerate `apps/content-factory/comfy-workflows/<file>.json` and `recipes.json`, and add the model hash to
   `models.sha256` and `MODEL_SHA256`.
3. `pytest apps/content-factory/test_recipes.py`, then rebuild content-factory (ask first).
Freefield (`neuregex/freefield`, MIT) is a reference for graph shape and prompt ideas. Copy JSON
by hand after review, and never install its nodes blind.

## Story ad template 🎬 (proven 2026-11-22)
3 Z-Image shots (hook → product → payoff, same style block + seed) + `POST /creator/music`
(15 s) + Kokoro VO → [`story-ad.filtergraph`](story-ad.filtergraph): push-in / pan / pull-out,
`xfade` smoothleft + fadewhite, fading `drawtext` captions, music ducked under VO
(`sidechaincompress`), `loudnorm -14`. Run with
`ffmpeg -loop 1 -t 5 -i s1.png ... -i vo.wav -i music.flac -/filter_complex story-ad.filtergraph`
(ffmpeg 8 renamed `-filter_complex_script`). Then `qc.check_video`. For one character across shots, make shot 1, then `character-sdxl` with `ref_asset_id` of
shot 1 for the rest. `POST /creator/render/{id}` with `style=story` does this edit in-pipeline.
