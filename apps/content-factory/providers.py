"""Provider registry for CreatorOS Lite: which free/OSS service can do a job right now.

This is the one honest place to ask "what can I use right now". Every entry names
the environment variables it needs, and ``configured`` is true only when *all* of
them are present and non-empty **in this process**. No defaults are invented here,
so a lane the deployment does not wire up is reported unavailable instead of
assumed working. Nothing in this module reads, returns or logs an env *value*: the
table exposes booleans and variable names only, which is what makes it safe to
render on a dashboard or print in a report.

Conventions (matching ``publisher.py``'s env-gated, fail-closed adapters):

* no network, no database, no psycopg import -- this module only describes; the
  caller still does the work (and may use :func:`provenance_for` to record it);
* :func:`pick` returns the most preferred *configured* provider, or raises
  :class:`NoProvider` listing the env names that would enable the job;
* preference is local/free first, then free GPU, then the cheapest paid API, then
  manual/hero fallbacks;
* licence ids mirror ``provenance.LICENCES``. They are repeated here as
  ``LICENCE_IDS`` so importing this module never pulls in psycopg;
  ``test_providers.py`` asserts the two vocabularies agree.

Lab notes that matter:

* local lanes need their URL env vars set explicitly. ``compose/apps/content-factory``
  sets ``COMFY_URL`` and ``TTS_URL``; ``MUSIC_URL`` becomes configured when the
  music stack is added to that compose file. A missing URL means "not configured"
  here even where a consumer falls back to a hard-coded default -- the registry
  errs on the side of under-claiming;
* an empty ``BUFFER_TOKEN`` (the compose default) is *not* configured:
  ``PUBLISH_DRY_RUN=1`` exercises the publication state machine but can never
  publish, so dry-run is not a provider;
* Pexels and Pixabay keys also reach their video endpoints, so both are
  ``stock_video`` candidates; ``stock_image`` stays their primary job;
* media generated through a paid API (kie, WaveSpeed, Modal, Kaggle, Fish) is
  recorded as licence ``lab-owned``: the output belongs to the owner, and the
  provider's terms govern commercial use. :func:`provenance_for` returns the
  provider's page as the service origin; the concrete asset URL is known only
  after fetching, so the caller must pass that URL instead when it has one;
* ``hedra_lipsync`` is the one **provisional** lane: its API shape comes from
  Hedra's public documentation, no key exists in this lab yet, so a first live
  call is still unverified. The registry still reports it configured only when
  ``HEDRA_API_KEY`` is actually present -- the label is honest, the wiring real.
"""

from __future__ import annotations

import os
from typing import Any

#: Jobs the registry can answer. Every job has at least one candidate provider.
JOBS: tuple[str, ...] = (
    "tts",
    "music",
    "image",
    "video",
    "lipsync",
    "stock_image",
    "stock_video",
    "publish",
)

#: Allowed provenance licence ids, mirroring ``provenance.LICENCES``. Kept local so
#: this module imports nothing that needs psycopg; a test pins the two in sync.
LICENCE_IDS: tuple[str, ...] = (
    "lab-owned",
    "pexels",
    "pixabay",
    "cc0",
    "cc-by",
    "provided-by-owner",
)

#: Preference order per job, most preferred first. Local/free, then free GPU, then
#: the cheapest paid API, then the hero-quality fallback. Deterministic by design.
PREFERENCE: dict[str, tuple[str, ...]] = {
    "tts": ("kokoro", "fish_tts"),
    "music": ("ace_step",),
    "image": ("comfyui",),
    "video": ("wan_modal", "kaggle", "fal_video", "kling_kie", "replicate_video",
              "seedance_wavespeed"),
    "lipsync": ("hedra_lipsync",),
    "stock_image": ("pexels", "pixabay"),
    "stock_video": ("pexels", "pixabay"),
    "publish": ("postiz", "buffer"),
}

# The registry itself. Order is stable (it is the order the provider table is
# read in); ``describe`` is the only public window into it. ``model`` and
# ``source_url`` are provenance metadata and are exposed through
# ``provenance_for`` rather than by ``describe``.
_PROVIDERS: tuple[dict[str, Any], ...] = (
    {
        "id": "kokoro",
        "job": "tts",
        "kind": "local",
        "env_required": ("TTS_URL",),
        "licence": "lab-owned",
        "model": "kokoro",
        "source_url": None,
        "cost_hint": "free",
        "notes": "Local Kokoro TTS (compose/apps/tts), OpenAI-compatible "
                 "/v1/audio/speech; TTS_API_KEY optional.",
    },
    {
        "id": "ace_step",
        "job": "music",
        "kind": "local",
        # Runs through the existing ComfyUI lane (ace_step_v1_3.5b all-in-one checkpoint,
        # native nodes); MUSIC_URL remains an optional REST alternative for a future
        # standalone ACE-Step service.
        "env_required": ("COMFY_URL",),
        "licence": "lab-owned",
        "model": "ace-step-v1-3.5b",
        "source_url": None,
        "cost_hint": "free",
        "notes": "Local ACE-Step v1 music via ComfyUI (10 s in ~32 s warm, 5.4-5.7 GB VRAM); "
                 "MUSIC_URL optional for a standalone REST lane.",
    },
    {
        "id": "comfyui",
        "job": "image",
        "kind": "local",
        "env_required": ("COMFY_URL",),
        "licence": "lab-owned",
        "model": "comfyui",
        "source_url": None,
        "cost_hint": "free",
        "notes": "Local ComfyUI image lane (SDXL or Z-Image); checkpoint is a "
                 "deploy-time choice.",
    },
    {
        "id": "wan_modal",
        "job": "video",
        "kind": "api",
        "env_required": ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"),
        "licence": "lab-owned",
        "model": "wan2.2-fun-camera",
        "source_url": "https://modal.com",
        "cost_hint": "free (Modal $30/mo credits)",
        "notes": "Wan 2.2 Fun-Camera motion drafts on Modal GPU credits.",
    },
    {
        "id": "kaggle",
        "job": "video",
        "kind": "api",
        "env_required": ("KAGGLE_USERNAME", "KAGGLE_KEY"),
        "licence": "lab-owned",
        "model": "wan2.2-fun-camera",
        "source_url": "https://www.kaggle.com",
        "cost_hint": "free (30 GPU h/week)",
        "notes": "Kaggle T4x2 batch lane; asynchronous, not for interactive renders.",
    },
    {
        "id": "fal_video",
        "job": "video",
        "kind": "api",
        "env_required": ("FAL_KEY",),
        "licence": "lab-owned",
        "model": "fal-ai/kling-video/v2.5-turbo/pro/text-to-video",
        "source_url": "https://fal.ai",
        "cost_hint": "~$0.095/s at 720p (list price; per-model price varies)",
        "notes": "fal.ai queue text-to-video lane (adapter in motion.py; model id from FAL_MODEL, "
                 "default above). PROVISIONAL: shape from the fal queue docs, no live call "
                 "verified yet; text-to-video only.",
    },
    {
        "id": "kling_kie",
        "job": "video",
        "kind": "api",
        "env_required": ("KIE_API_KEY",),
        "licence": "lab-owned",
        "model": "kling-3.0-std",
        "source_url": "https://kie.ai",
        "cost_hint": "$0.0755/s (720p std, no audio)",
        "notes": "Kling 3.0 std motion finals via kie (api.kie.ai createTask/recordInfo); paid API, "
                 "PROVISIONAL adapter in motion.py, no live call verified yet; image-to-video needs a "
                 "public image_url (no base64 input).",
    },
    {
        "id": "replicate_video",
        "job": "video",
        "kind": "api",
        "env_required": ("REPLICATE_API_TOKEN",),
        "licence": "lab-owned",
        "model": "google/veo-3-fast",
        "source_url": "https://replicate.com",
        "cost_hint": "~$0.10/s at 720p (list price; per-model price varies)",
        "notes": "Replicate official-model text-to-video lane (adapter in motion.py; model id "
                 "from REPLICATE_MODEL, default above). PROVISIONAL: /models/<id>/predictions "
                 "shape from the HTTP docs, no live call verified yet; text-to-video only.",
    },
    {
        "id": "seedance_wavespeed",
        "job": "video",
        "kind": "api",
        "env_required": ("WAVESPEED_API_KEY",),
        "licence": "lab-owned",
        "model": "seedance-2.5",
        "source_url": "https://wavespeed.ai",
        "cost_hint": "from $0.18/s (480p; 720p $0.36/s)",
        "notes": "Seedance 2.5 hero finals via WaveSpeed (api.wavespeed.ai v3 predictions); most "
                 "expensive lane; PROVISIONAL adapter in motion.py, no live call verified yet.",
    },
    {
        # PROVISIONAL: the HTTP shape comes from Hedra's public docs and no key exists in
        # this lab yet, so the first live call is still unverified (see docs/MEDIA.md).
        "id": "hedra_lipsync",
        "job": "lipsync",
        "kind": "api",
        "env_required": ("HEDRA_API_KEY",),
        "licence": "lab-owned",
        "model": "character-3",
        "source_url": "https://www.hedra.com",
        "cost_hint": "~$0.05-0.15/s of output",
        "notes": "Hedra Character-3 talking-head lane (image + audio -> video), adapter in "
                 "lipsync.py; PROVISIONAL: shape from public docs, no live call verified "
                 "yet (set HEDRA_API_KEY; HEDRA_API_URL optional).",
    },
    {
        "id": "fish_tts",
        "job": "tts",
        "kind": "api",
        "env_required": ("FISH_API_KEY",),
        "licence": "lab-owned",
        "model": "fish-s2-pro",
        "source_url": "https://fish.audio",
        "cost_hint": "~$0.015/min",
        "notes": "Fish S2 Pro hero voice API; fallback when local Kokoro is missing.",
    },
    {
        "id": "pexels",
        "job": "stock_image",
        "kind": "api",
        "env_required": ("PEXELS_API_KEY",),
        "licence": "pexels",
        "model": "pexels",
        "source_url": "https://www.pexels.com",
        "cost_hint": "free (200 req/h)",
        "notes": "Stock photos; the same key reaches Pexels video, the first "
                 "stock_video candidate.",
    },
    {
        "id": "pixabay",
        "job": "stock_image",
        "kind": "api",
        "env_required": ("PIXABAY_API_KEY",),
        "licence": "pixabay",
        "model": "pixabay",
        "source_url": "https://pixabay.com",
        "cost_hint": "free",
        "notes": "Stock photos, second choice after Pexels; same key reaches "
                 "Pixabay video.",
    },
    {
        "id": "postiz",
        "job": "publish",
        "kind": "api",
        "env_required": ("POSTIZ_API_KEY",),
        "licence": "lab-owned",
        "model": "postiz",
        "source_url": "https://postiz.lab.internal",
        "cost_hint": "free (self-hosted)",
        "notes": "Self-hosted Postiz public API (PUBLISH_PROVIDER=postiz); channels need "
                 "the owner's platform developer apps.",
    },
    {
        "id": "buffer",
        "job": "publish",
        "kind": "api",
        "env_required": ("BUFFER_TOKEN",),
        "licence": "lab-owned",
        "model": "buffer",
        "source_url": "https://buffer.com",
        "cost_hint": "free tier",
        "notes": "Buffer GraphQL publish; PUBLISH_DRY_RUN=1 exercises the pipeline "
                 "without posting, so it is not a provider.",
    },
)

#: Provider ids in table order.
PROVIDER_IDS: tuple[str, ...] = tuple(record["id"] for record in _PROVIDERS)

_BY_ID: dict[str, dict[str, Any]] = {record["id"]: record for record in _PROVIDERS}


class NoProvider(Exception):
    """No usable provider for a job (or an unknown provider id): fail closed.

    The message lists env variable *names* only -- never a value. ``job`` is the
    requested job (``None`` for a provider-id lookup), and ``env_required`` holds
    the env names that would enable the job, in preference order.
    """

    def __init__(
        self,
        job: str | None,
        env_required: tuple[str, ...] = (),
        *,
        provider_id: str | None = None,
    ) -> None:
        self.job = job
        self.env_required = tuple(env_required)
        self.provider_id = provider_id
        if provider_id is not None:
            known = ", ".join(PROVIDER_IDS)
            if provider_id:
                message = f"unknown provider {provider_id!r}; known providers: {known}"
            else:
                message = f"provider id is required; known providers: {known}"
        elif self.env_required:
            message = (
                f"no provider configured for job {job!r}; set one of: "
                f"{', '.join(self.env_required)}"
            )
        else:  # defensive: every job below has candidates, so this is unreachable today
            message = f"no provider registered for job {job!r}"
        super().__init__(message)


# ------------------------------------------------------------------ env inspection
def _present(name: str) -> bool:
    """True when env var ``name`` is set to a non-blank value.

    The value is tested for truthiness and immediately dropped: it is never
    returned, formatted, logged or attached to an exception.
    """
    value = os.environ.get(name)
    return bool(value and value.strip())


def _configured(env_required: tuple[str, ...]) -> bool:
    """All required variables present and non-empty (empty counts as absent)."""
    return all(_present(name) for name in env_required)


def _describe_entry(record: dict[str, Any]) -> dict[str, Any]:
    """Fresh describe() row; env_required is a list copy so callers cannot mutate it."""
    env_required = list(record["env_required"])
    return {
        "id": record["id"],
        "job": record["job"],
        "kind": record["kind"],
        "env_required": env_required,
        "configured": all(_present(name) for name in env_required),
        "licence": record["licence"],
        "cost_hint": record["cost_hint"],
        "notes": record["notes"],
    }


def _record_for(provider_id: Any) -> dict[str, Any]:
    """Look up a registry record, or fail closed with a names-only message."""
    key = str(provider_id or "").strip()
    record = _BY_ID.get(key)
    if record is None:
        raise NoProvider(None, (), provider_id=key)
    return record


def _unique_env_names(entries: list[dict[str, Any]]) -> tuple[str, ...]:
    """Env names needed by a job's candidates, first-seen order, deduplicated."""
    seen: dict[str, None] = {}
    for entry in entries:
        for name in entry["env_required"]:
            seen.setdefault(name, None)
    return tuple(seen)


# --------------------------------------------------------------------- public API
def describe() -> list[dict[str, Any]]:
    """The full provider table, evaluated against the current environment.

    Each row is ``{id, job, kind, env_required, configured, licence, cost_hint,
    notes}``. Only variable names and a boolean are derived from the environment;
    no value ever leaves this module. Deterministic order, fresh rows per call.
    """
    return [_describe_entry(record) for record in _PROVIDERS]


def pick(job: str) -> dict[str, Any]:
    """The most preferred configured provider for ``job`` (a describe() row).

    Raises :class:`NoProvider` when none of the job's candidates is configured;
    the exception lists the env names that would enable it. Raises ``ValueError``
    for a job name that is not in :data:`JOBS` -- that is a caller bug, not an
    outage.
    """
    candidates = PREFERENCE.get(job)
    if candidates is None:
        raise ValueError(
            f"unknown job {job!r}; valid jobs: {', '.join(JOBS)}"
        )
    entries = [_describe_entry(_BY_ID[provider_id]) for provider_id in candidates]
    for entry in entries:
        if entry["configured"]:
            return entry
    raise NoProvider(job, _unique_env_names(entries))


def require(provider_id: str) -> dict[str, Any]:
    """The describe() row for one provider id, or :class:`NoProvider`."""
    return _describe_entry(_record_for(provider_id))


def provenance_for(provider_id: str) -> dict[str, Any]:
    """Provenance metadata for media produced by ``provider_id``.

    Returns ``{model, licence, source_url, provider}``, ready to use with
    ``provenance.record_asset`` (the caller still supplies the prompt hash and,
    for stock media, the concrete asset URL once fetched). Local providers have
    ``source_url=None``; API providers expose their service page as the origin.
    """
    record = _record_for(provider_id)
    return {
        "model": record["model"],
        "licence": record["licence"],
        "source_url": record["source_url"],
        "provider": record["id"],
    }


__all__ = [
    "JOBS",
    "PROVIDER_IDS",
    "PREFERENCE",
    "LICENCE_IDS",
    "NoProvider",
    "describe",
    "pick",
    "require",
    "provenance_for",
]

