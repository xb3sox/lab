"""Free-tier cloud generation lanes, fail-closed: Cloudflare Workers AI (images), HF ZeroGPU (video).

Both are official, documented APIs whose free tier errors out instead of billing:

* **Cloudflare Workers AI** -- ``@cf/black-forest-labs/flux-1-schnell`` (Apache-2.0 weights).
  Free plan: 10,000 Neurons/day, reset 00:00 UTC; "further operations will fail with an error"
  (no card on the account = no bill). ~4.8 Neurons per 512x512 tile + 9.6 per step.
  Env: ``CLOUDFLARE_ACCOUNT_ID`` + ``CLOUDFLARE_AI_TOKEN`` (a Workers-AI-scoped token).
* **Hugging Face ZeroGPU Space** -- ``Lightricks/ltx-video-distilled`` ``/image_to_video``
  (LTX-Video 0.9.8 13B distilled). Free account: 5 GPU-minutes/day. Env: ``HF_TOKEN``.
  Called over the plain Gradio HTTP API (upload -> call -> SSE result), no extra dependency.

Policy (AGENTS.md): external keys stay out of the plaintext ``.env`` until the budget gate
exists, so by default neither lane is configured and :func:`require` raises
:class:`CloudUnavailable` naming the missing env vars -- never a value. Prompts and tokens are
never logged and never put in a URL.
"""
from __future__ import annotations

import base64
import json
import os
from typing import Any

import httpx
from urllib.parse import urlparse

CF_MODEL = "@cf/black-forest-labs/flux-1-schnell"
CF_URL = "https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/" + CF_MODEL
CF_MAX_STEPS = 8
HF_SPACE_URL = "https://lightricks-ltx-video-distilled.hf.space"
HF_API = "image_to_video"
TIMEOUT = httpx.Timeout(300.0, connect=15.0)
MAX_DOWNLOAD = 200 * 1024 * 1024  # bytes; a 2 s clip is a few MB

LANES: dict[str, tuple[str, ...]] = {
    "cloudflare": ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_AI_TOKEN"),
    "hf-zerogpu": ("HF_TOKEN",),
}


class CloudUnavailable(RuntimeError):
    """The lane is not configured in this process (env var names only, never values)."""


class CloudError(RuntimeError):
    """The provider answered with an error (quota exhausted, bad request, outage)."""


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def configured(lane: str) -> bool:
    return all(_env(n) for n in LANES[lane])


def require(lane: str) -> None:
    missing = [n for n in LANES[lane] if not _env(n)]
    if missing:
        raise CloudUnavailable(f"{lane} lane not configured; set {', '.join(missing)}")


def _sniff(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[4:8] == b"ftyp":
        return ".mp4"
    if data[:4] == b"\x1aE\xdf\xa3":
        return ".webm"
    raise CloudError("provider returned an unrecognised file")


def cloudflare_image(prompt: str, *, seed: int, steps: int = 4,
                     client: httpx.Client | None = None) -> tuple[bytes, str]:
    """FLUX.1-schnell on Workers AI -> (bytes, extension)."""
    require("cloudflare")
    url = CF_URL.format(account=_env("CLOUDFLARE_ACCOUNT_ID"))
    body = {"prompt": prompt[:2048], "steps": max(1, min(int(steps), CF_MAX_STEPS)),
            "seed": int(seed)}
    c = client or httpx.Client(timeout=TIMEOUT)
    try:
        r = c.post(url, json=body, headers={"Authorization": f"Bearer {_env('CLOUDFLARE_AI_TOKEN')}"})
    except httpx.HTTPError as e:
        raise CloudError(f"cloudflare: {type(e).__name__}") from None
    if r.status_code != 200:
        raise CloudError(f"cloudflare: HTTP {r.status_code} (quota exhausted or bad request)")
    try:
        payload = r.json()
        b64 = (payload.get("result") or {}).get("image") or payload.get("image")
        data = base64.b64decode(b64, validate=True)
    except (ValueError, TypeError, AttributeError):
        raise CloudError("cloudflare: unexpected response") from None
    return data, _sniff(data)


def _sse_result(text: str) -> Any:
    """Gradio /call stream -> the data of the 'complete' event; raise on 'error'."""
    event = None
    for line in text.splitlines():
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:") and event in ("complete", "error"):
            if event == "error":
                raise CloudError("hf-zerogpu: space returned an error (quota or input)")
            return json.loads(line[5:].strip())
    raise CloudError("hf-zerogpu: no result in stream")


def hf_image_to_video(image: bytes, image_name: str, prompt: str, *, seed: int,
                      duration: float = 2.0, client: httpx.Client | None = None) -> tuple[bytes, str]:
    """LTX-Video 13B distilled on a ZeroGPU Space -> (bytes, extension)."""
    require("hf-zerogpu")
    h = {"Authorization": f"Bearer {_env('HF_TOKEN')}"}
    c = client or httpx.Client(timeout=TIMEOUT, follow_redirects=True)
    try:
        up = c.post(f"{HF_SPACE_URL}/gradio_api/upload", headers=h,
                    files={"files": (image_name, image, "image/png")})
        up.raise_for_status()
        path = up.json()[0]
        data = [prompt, "worst quality, inconsistent motion, blurry, jittery, distorted",
                {"path": path, "meta": {"_type": "gradio.FileData"}},
                512, 704, "image-to-video", float(duration), 9, int(seed), False, 1.0, True]
        call = c.post(f"{HF_SPACE_URL}/gradio_api/call/{HF_API}", headers=h, json={"data": data})
        call.raise_for_status()
        event_id = call.json()["event_id"]
        res = c.get(f"{HF_SPACE_URL}/gradio_api/call/{HF_API}/{event_id}", headers=h)
        res.raise_for_status()
        out = _sse_result(res.text)
        video = out[0].get("video", out[0]) if isinstance(out[0], dict) else out[0]
        url = video.get("url") if isinstance(video, dict) else None
        if not url:
            raise CloudError("hf-zerogpu: no video in result")
        # The URL comes from a third-party Space: send the token only to that Space's origin.
        same = urlparse(url)[:2] == urlparse(HF_SPACE_URL)[:2]
        vid = c.get(url, headers=h if same else None)
        vid.raise_for_status()
        if len(vid.content) > MAX_DOWNLOAD:
            raise CloudError("hf-zerogpu: result larger than the download cap")
    except httpx.HTTPStatusError as e:
        raise CloudError(f"hf-zerogpu: HTTP {e.response.status_code}") from None
    except httpx.HTTPError as e:
        raise CloudError(f"hf-zerogpu: {type(e).__name__}") from None
    except (KeyError, IndexError, TypeError, ValueError):
        raise CloudError("hf-zerogpu: unexpected response") from None
    return vid.content, _sniff(vid.content)


def describe() -> dict[str, dict[str, Any]]:
    """Lane -> {configured, env} (names only), for /creator/providers and /recipes."""
    return {lane: {"configured": configured(lane), "env": list(names)} for lane, names in LANES.items()}
