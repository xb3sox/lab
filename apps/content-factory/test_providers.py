"""Unit tests for providers.py.

Stdlib ``unittest`` only -- no pytest, no network, no Postgres, no psycopg.
Run from the app directory with::

    python -m unittest test_providers -v

The suite installs an empty fake environment (``os.environ`` cleared for the
duration of each test) and then sets known values by hand, so every assertion is
hermetic and sees exactly the env the test declares. A synthetic sentinel value is
used for every credential: the safety assertions prove that value never appears in
``describe()``, in an entry's ``repr``, or in a ``NoProvider`` message. The licence
vocabulary is cross-checked against ``provenance.LICENCES``; psycopg 3 is not
installed on the plain host Python, so a tiny stub is registered before
``provenance`` (and its ``db`` import) is loaded -- same pattern as
``test_provenance.py``.

Covers: the JOBS/PREFERENCE contract, provider completeness and ordering, the
per-provider env requirements, configured flips (including partial and blank
credentials), pick() preference order and fail-closed behaviour, NoProvider
messages carrying names but never values, provenance/licence mapping, and that
this module imports neither the database nor a network client.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import types
import unittest
from unittest import mock


def _stub_psycopg_if_missing() -> None:
    """Register a psycopg stub only when the real driver is unavailable."""
    try:
        import psycopg  # noqa: F401
        import psycopg.rows  # noqa: F401
    except ModuleNotFoundError:
        psycopg_stub = types.ModuleType("psycopg")
        rows_stub = types.ModuleType("psycopg.rows")
        rows_stub.dict_row = lambda cursor: dict  # exported name only, never used
        psycopg_stub.rows = rows_stub
        psycopg_stub.connect = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("test_providers: a real connection must never be opened")
        )
        sys.modules.setdefault("psycopg", psycopg_stub)
        sys.modules.setdefault("psycopg.rows", rows_stub)


_stub_psycopg_if_missing()

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import provenance  # noqa: E402  (after the psycopg stub; licence vocabulary only)
import providers  # noqa: E402

#: One value used for every credential. If it ever leaks into output, we find out.
SENTINEL = "sentinel-SECRET-6f0a1c2d-must-never-appear"

#: Env names per provider, exactly as the plan specifies them.
EXPECTED_ENV: dict[str, list[str]] = {
    "kokoro": ["TTS_URL"],
    "ace_step": ["COMFY_URL"],
    "comfyui": ["COMFY_URL"],
    "wan_modal": ["MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"],
    "kaggle": ["KAGGLE_USERNAME", "KAGGLE_KEY"],
    "fal_video": ["FAL_KEY"],
    "kling_kie": ["KIE_API_KEY"],
    "replicate_video": ["REPLICATE_API_TOKEN"],
    "seedance_wavespeed": ["WAVESPEED_API_KEY"],
    "hedra_lipsync": ["HEDRA_API_KEY"],
    "fish_tts": ["FISH_API_KEY"],
    "pexels": ["PEXELS_API_KEY"],
    "pixabay": ["PIXABAY_API_KEY"],
    "buffer": ["BUFFER_TOKEN"],
}

#: Table order from the task specification.
EXPECTED_ORDER = tuple(EXPECTED_ENV)

EXPECTED_JOB = {
    "kokoro": "tts",
    "ace_step": "music",
    "comfyui": "image",
    "wan_modal": "video",
    "kaggle": "video",
    "fal_video": "video",
    "kling_kie": "video",
    "replicate_video": "video",
    "seedance_wavespeed": "video",
    "hedra_lipsync": "lipsync",
    "fish_tts": "tts",
    "pexels": "stock_image",
    "pixabay": "stock_image",
    "buffer": "publish",
}

LOCAL_IDS = ("kokoro", "ace_step", "comfyui")

ALL_ENV_NAMES = frozenset(
    name for names in EXPECTED_ENV.values() for name in names
)

FAKE = {name: SENTINEL for name in ALL_ENV_NAMES}

ROW_KEYS = {
    "id",
    "job",
    "kind",
    "env_required",
    "configured",
    "licence",
    "cost_hint",
    "notes",
}


class ProvidersTest(unittest.TestCase):
    """Every test runs against a controlled environment and no network/DB."""

    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, {}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    # -- helpers ---------------------------------------------------------------
    def _set_full_env(self) -> None:
        os.environ.update(FAKE)

    def _rows(self) -> dict[str, dict]:
        return {row["id"]: row for row in providers.describe()}

    # -- contract --------------------------------------------------------------
    def test_jobs_match_spec(self) -> None:
        self.assertEqual(
            providers.JOBS,
            ("tts", "music", "image", "video", "lipsync", "stock_image", "stock_video",
             "publish"),
        )

    def test_provider_ids_and_order(self) -> None:
        self.assertEqual(providers.PROVIDER_IDS, EXPECTED_ORDER)
        self.assertEqual([row["id"] for row in providers.describe()], list(EXPECTED_ORDER))

    def test_preference_matches_plan(self) -> None:
        self.assertEqual(
            providers.PREFERENCE,
            {
                "tts": ("kokoro", "fish_tts"),
                "music": ("ace_step",),
                "image": ("comfyui",),
                "video": ("wan_modal", "kaggle", "fal_video", "kling_kie",
                          "replicate_video", "seedance_wavespeed"),
                "lipsync": ("hedra_lipsync",),
                "stock_image": ("pexels", "pixabay"),
                "stock_video": ("pexels", "pixabay"),
                "publish": ("buffer",),
            },
        )

    def test_preference_covers_every_job_and_known_provider(self) -> None:
        self.assertEqual(set(providers.PREFERENCE), set(providers.JOBS))
        for job, ids in providers.PREFERENCE.items():
            with self.subTest(job=job):
                self.assertTrue(ids, f"job {job} has no candidate providers")
                for provider_id in ids:
                    self.assertIn(provider_id, providers.PROVIDER_IDS)

    # -- describe --------------------------------------------------------------
    def test_describe_row_shape(self) -> None:
        for row in providers.describe():
            with self.subTest(provider=row.get("id")):
                self.assertEqual(set(row), ROW_KEYS)
                self.assertIsInstance(row["configured"], bool)

    def test_describe_kinds(self) -> None:
        rows = self._rows()
        for provider_id in LOCAL_IDS:
            self.assertEqual(rows[provider_id]["kind"], "local", provider_id)
        for provider_id in EXPECTED_ORDER:
            if provider_id not in LOCAL_IDS:
                self.assertEqual(rows[provider_id]["kind"], "api", provider_id)

    def test_describe_primary_jobs(self) -> None:
        for provider_id, job in EXPECTED_JOB.items():
            self.assertEqual(self._rows()[provider_id]["job"], job, provider_id)

    def test_env_required_names_match_spec(self) -> None:
        for provider_id, names in EXPECTED_ENV.items():
            with self.subTest(provider=provider_id):
                self.assertEqual(self._rows()[provider_id]["env_required"], names)
                self.assertIsInstance(self._rows()[provider_id]["env_required"], list)

    def test_no_env_means_unconfigured(self) -> None:
        self.assertTrue(
            all(not row["configured"] for row in providers.describe()),
            "with an empty environment nothing may claim to be configured",
        )

    def test_configured_is_per_provider(self) -> None:
        for provider_id, names in EXPECTED_ENV.items():
            with self.subTest(provider=provider_id):
                os.environ.clear()
                for name in names:
                    os.environ[name] = SENTINEL
                configured = [row["id"] for row in providers.describe() if row["configured"]]
                # Expected set is derived from the env that is actually present, so providers
                # legitimately sharing a variable (ace_step and comfyui both use COMFY_URL) are
                # both expected rather than silently filtered.
                present = set(os.environ)
                expected = [
                    pid for pid, env_names in EXPECTED_ENV.items()
                    if set(env_names) <= present
                ]
                self.assertEqual(configured, expected)

    def test_configured_flips_both_ways(self) -> None:
        self.assertFalse(providers.require("pexels")["configured"])
        os.environ["PEXELS_API_KEY"] = SENTINEL
        self.assertTrue(providers.require("pexels")["configured"])
        del os.environ["PEXELS_API_KEY"]
        self.assertFalse(providers.require("pexels")["configured"])

    def test_configured_requires_every_variable(self) -> None:
        for provider_id in ("wan_modal", "kaggle"):
            for name in EXPECTED_ENV[provider_id]:
                with self.subTest(provider=provider_id, only=name):
                    os.environ.clear()
                    os.environ[name] = SENTINEL
                    self.assertFalse(
                        providers.require(provider_id)["configured"],
                        f"{provider_id} must stay unconfigured with only {name} set",
                    )

    def test_blank_and_whitespace_are_not_configured(self) -> None:
        # The compose file sets BUFFER_TOKEN to an empty string by default: that must
        # never read as "configured".
        for value in ("", "   ", "\t"):
            with self.subTest(value=repr(value)):
                os.environ["BUFFER_TOKEN"] = value
                self.assertFalse(providers.require("buffer")["configured"])
        os.environ["TTS_URL"] = "  "
        self.assertFalse(providers.require("kokoro")["configured"])

    def test_all_configured_with_full_env(self) -> None:
        self._set_full_env()
        self.assertTrue(all(row["configured"] for row in providers.describe()))

    # -- secret hygiene --------------------------------------------------------
    def test_describe_never_contains_secret_values(self) -> None:
        self._set_full_env()
        rows = providers.describe()
        rendered = json.dumps(rows, ensure_ascii=False) + repr(rows) + "".join(
            str(row) for row in rows
        )
        self.assertNotIn(SENTINEL, rendered)

    def test_describe_values_are_static(self) -> None:
        self._set_full_env()
        for row in providers.describe():
            with self.subTest(provider=row["id"]):
                for key in ("id", "job", "kind", "licence", "cost_hint", "notes"):
                    self.assertIsInstance(row[key], str)
                    self.assertNotIn(SENTINEL, row[key])
                for name in row["env_required"]:
                    self.assertIn(name, ALL_ENV_NAMES)
                    self.assertNotIn(SENTINEL, name)

    def test_describe_is_deterministic(self) -> None:
        self._set_full_env()
        self.assertEqual(
            json.dumps(providers.describe(), sort_keys=True),
            json.dumps(providers.describe(), sort_keys=True),
        )

    def test_describe_returns_fresh_rows(self) -> None:
        first = providers.describe()
        first[0]["env_required"].append("LEAKED")
        first[0]["notes"] = "mutated"
        second = providers.describe()
        self.assertEqual(second[0]["env_required"], ["TTS_URL"])
        self.assertNotEqual(second[0]["notes"], "mutated")
        self.assertNotIn("LEAKED", json.dumps(second))

    # -- pick: preference order ------------------------------------------------
    def test_pick_tts_local_first(self) -> None:
        os.environ["TTS_URL"] = SENTINEL
        os.environ["FISH_API_KEY"] = SENTINEL
        self.assertEqual(providers.pick("tts")["id"], "kokoro")

    def test_pick_tts_fish_fallback(self) -> None:
        os.environ["FISH_API_KEY"] = SENTINEL
        self.assertEqual(providers.pick("tts")["id"], "fish_tts")

    def test_pick_music_and_image_local(self) -> None:
        os.environ["MUSIC_URL"] = SENTINEL
        os.environ["COMFY_URL"] = SENTINEL
        self.assertEqual(providers.pick("music")["id"], "ace_step")
        self.assertEqual(providers.pick("image")["id"], "comfyui")

    def test_pick_video_preference_order(self) -> None:
        self._set_full_env()
        self.assertEqual(providers.pick("video")["id"], "wan_modal")
        del os.environ["MODAL_TOKEN_ID"]
        self.assertEqual(providers.pick("video")["id"], "kaggle")
        del os.environ["KAGGLE_USERNAME"]
        self.assertEqual(providers.pick("video")["id"], "fal_video")
        del os.environ["FAL_KEY"]
        self.assertEqual(providers.pick("video")["id"], "kling_kie")
        del os.environ["KIE_API_KEY"]
        self.assertEqual(providers.pick("video")["id"], "replicate_video")
        del os.environ["REPLICATE_API_TOKEN"]
        self.assertEqual(providers.pick("video")["id"], "seedance_wavespeed")

    def test_pick_video_cheaper_api_beats_expensive(self) -> None:
        os.environ["KIE_API_KEY"] = SENTINEL
        os.environ["WAVESPEED_API_KEY"] = SENTINEL
        entry = providers.pick("video")
        self.assertEqual(entry["id"], "kling_kie")
        self.assertEqual(entry["cost_hint"], "$0.0755/s (720p std, no audio)")

    def test_pick_stock_image_pexels_first(self) -> None:
        os.environ["PEXELS_API_KEY"] = SENTINEL
        os.environ["PIXABAY_API_KEY"] = SENTINEL
        self.assertEqual(providers.pick("stock_image")["id"], "pexels")

    def test_pick_stock_image_pixabay_fallback(self) -> None:
        os.environ["PIXABAY_API_KEY"] = SENTINEL
        entry = providers.pick("stock_image")
        self.assertEqual(entry["id"], "pixabay")
        self.assertEqual(entry["licence"], "pixabay")

    def test_pick_stock_video_uses_stock_keys(self) -> None:
        # Pexels/Pixabay keys also reach their video endpoints, so the same
        # pexels-before-pixabay order applies; images remain their primary job.
        os.environ["PEXELS_API_KEY"] = SENTINEL
        os.environ["PIXABAY_API_KEY"] = SENTINEL
        self.assertEqual(providers.pick("stock_video")["id"], "pexels")
        del os.environ["PEXELS_API_KEY"]
        self.assertEqual(providers.pick("stock_video")["id"], "pixabay")

    def test_pick_publish_requires_buffer_token(self) -> None:
        os.environ["BUFFER_TOKEN"] = SENTINEL
        self.assertEqual(providers.pick("publish")["id"], "buffer")

    # -- lipsync (Hedra, provisional) -----------------------------------------
    def test_hedra_lipsync_entry_contract(self) -> None:
        entry = providers.require("hedra_lipsync")
        self.assertEqual(entry["job"], "lipsync")
        self.assertEqual(entry["kind"], "api")
        self.assertEqual(entry["env_required"], ["HEDRA_API_KEY"])
        self.assertEqual(entry["licence"], "lab-owned")
        self.assertEqual(entry["cost_hint"], "~$0.05-0.15/s of output")
        self.assertFalse(entry["configured"])

    def test_hedra_lipsync_notes_are_provisional(self) -> None:
        # No HEDRA_API_KEY exists in this lab: the registry must say so, not imply a
        # verified integration.
        notes = providers.require("hedra_lipsync")["notes"]
        self.assertIn("PROVISIONAL", notes)
        self.assertIn("HEDRA_API_KEY", notes)
        self.assertIn("lipsync.py", notes)

    def test_pick_lipsync_fails_closed_naming_the_key(self) -> None:
        with self.assertRaises(providers.NoProvider) as caught:
            providers.pick("lipsync")
        error = caught.exception
        self.assertEqual(error.job, "lipsync")
        self.assertEqual(error.env_required, ("HEDRA_API_KEY",))
        self.assertIn("HEDRA_API_KEY", str(error))

    def test_pick_lipsync_configured_by_the_key_alone(self) -> None:
        os.environ["HEDRA_API_KEY"] = SENTINEL
        entry = providers.pick("lipsync")
        self.assertEqual(entry["id"], "hedra_lipsync")
        self.assertTrue(entry["configured"])
        # HEDRA_API_URL is optional: its absence must not make the lane unconfigured.
        self.assertNotIn("HEDRA_API_URL", entry["env_required"])

    def test_provenance_for_hedra_lipsync(self) -> None:
        meta = providers.provenance_for("hedra_lipsync")
        self.assertEqual(meta["model"], "character-3")
        self.assertEqual(meta["licence"], "lab-owned")
        self.assertEqual(meta["source_url"], "https://www.hedra.com")
        self.assertEqual(meta["provider"], "hedra_lipsync")

    def test_pick_publish_dry_run_is_not_a_provider(self) -> None:
        os.environ["PUBLISH_DRY_RUN"] = "1"
        with self.assertRaises(providers.NoProvider) as caught:
            providers.pick("publish")
        self.assertIn("BUFFER_TOKEN", str(caught.exception))

    def test_pick_every_job_fails_closed_without_env(self) -> None:
        for job in providers.JOBS:
            with self.subTest(job=job):
                with self.assertRaises(providers.NoProvider) as caught:
                    providers.pick(job)
                self.assertEqual(caught.exception.job, job)
                self.assertTrue(caught.exception.env_required)
                self.assertIn(caught.exception.env_required[0], str(caught.exception))

    def test_pick_returns_configured_entry_for_its_job(self) -> None:
        self._set_full_env()
        for job in providers.JOBS:
            with self.subTest(job=job):
                entry = providers.pick(job)
                self.assertIn(entry["id"], providers.PREFERENCE[job])
                self.assertTrue(entry["configured"])
                self.assertEqual(set(entry), ROW_KEYS)
                if job != "stock_video":  # stock_video shares the images' keys
                    self.assertEqual(entry["job"], job)

    # -- pick: fail-closed messages -------------------------------------------
    def test_no_provider_message_lists_env_names(self) -> None:
        with self.assertRaises(providers.NoProvider) as caught:
            providers.pick("video")
        error = caught.exception
        self.assertEqual(
            error.env_required,
            (
                "MODAL_TOKEN_ID",
                "MODAL_TOKEN_SECRET",
                "KAGGLE_USERNAME",
                "KAGGLE_KEY",
                "FAL_KEY",
                "KIE_API_KEY",
                "REPLICATE_API_TOKEN",
                "WAVESPEED_API_KEY",
            ),
        )
        message = str(error)
        positions = []
        for name in error.env_required:
            self.assertIn(name, message)
            positions.append(message.index(name))
        self.assertEqual(positions, sorted(positions), "names must keep preference order")
        self.assertIn("video", message)

    def test_no_provider_message_never_contains_values(self) -> None:
        # Credentials exist in the environment, but publish is still unconfigured.
        self._set_full_env()
        os.environ["BUFFER_TOKEN"] = ""
        with self.assertRaises(providers.NoProvider) as caught:
            providers.pick("publish")
        message = str(caught.exception)
        self.assertIn("BUFFER_TOKEN", message)
        self.assertNotIn(SENTINEL, message)
        self.assertNotIn(SENTINEL, repr(caught.exception))

    def test_no_provider_carries_names_only(self) -> None:
        with self.assertRaises(providers.NoProvider) as caught:
            providers.pick("tts")
        error = caught.exception
        self.assertEqual(error.job, "tts")
        self.assertEqual(error.env_required, ("TTS_URL", "FISH_API_KEY"))
        for name in error.env_required:
            self.assertIn(name, ALL_ENV_NAMES)
            self.assertNotIn(SENTINEL, name)

    def test_pick_unknown_job_is_value_error(self) -> None:
        with self.assertRaises(ValueError) as caught:
            providers.pick("videoo")
        self.assertNotIsInstance(caught.exception, providers.NoProvider)
        message = str(caught.exception)
        self.assertIn("videoo", message)
        self.assertIn("tts", message)
        self.assertIn("publish", message)

    # -- require ---------------------------------------------------------------
    def test_require_returns_describe_row(self) -> None:
        entry = providers.require("pexels")
        self.assertEqual(entry, self._rows()["pexels"])
        self.assertEqual(set(entry), ROW_KEYS)
        os.environ["PEXELS_API_KEY"] = SENTINEL
        self.assertTrue(providers.require("pexels")["configured"])

    def test_require_unknown_provider_fails_closed(self) -> None:
        self._set_full_env()
        with self.assertRaises(providers.NoProvider) as caught:
            providers.require("nope")
        error = caught.exception
        self.assertIsNone(error.job)
        self.assertEqual(error.provider_id, "nope")
        message = str(error)
        for provider_id in providers.PROVIDER_IDS:
            self.assertIn(provider_id, message)
        self.assertNotIn(SENTINEL, message)

    def test_require_blank_id_fails_closed(self) -> None:
        with self.assertRaises(providers.NoProvider) as caught:
            providers.require("   ")
        self.assertIn("required", str(caught.exception))

    # -- provenance mapping ----------------------------------------------------
    def test_provenance_for_shape(self) -> None:
        self._set_full_env()
        for provider_id in providers.PROVIDER_IDS:
            with self.subTest(provider=provider_id):
                meta = providers.provenance_for(provider_id)
                self.assertEqual(set(meta), {"model", "licence", "source_url", "provider"})
                self.assertEqual(meta["provider"], provider_id)
                self.assertTrue(meta["model"])
                self.assertIn(meta["licence"], provenance.LICENCES)

    def test_provenance_for_pexels_licence(self) -> None:
        meta = providers.provenance_for("pexels")
        self.assertEqual(meta["licence"], "pexels")
        self.assertEqual(meta["provider"], "pexels")
        self.assertEqual(meta["source_url"], "https://www.pexels.com")

    def test_provenance_for_pixabay_licence(self) -> None:
        self.assertEqual(providers.provenance_for("pixabay")["licence"], "pixabay")

    def test_provenance_for_local_is_lab_owned(self) -> None:
        for provider_id in LOCAL_IDS:
            with self.subTest(provider=provider_id):
                meta = providers.provenance_for(provider_id)
                self.assertEqual(meta["licence"], "lab-owned")
                self.assertIsNone(meta["source_url"])

    def test_provenance_for_generated_api_is_lab_owned(self) -> None:
        for provider_id in (
            "wan_modal",
            "kaggle",
            "kling_kie",
            "seedance_wavespeed",
            "fish_tts",
        ):
            with self.subTest(provider=provider_id):
                self.assertEqual(providers.provenance_for(provider_id)["licence"], "lab-owned")

    def test_provenance_for_source_url_is_http_or_none(self) -> None:
        for provider_id in providers.PROVIDER_IDS:
            source_url = providers.provenance_for(provider_id)["source_url"]
            with self.subTest(provider=provider_id):
                if provider_id in LOCAL_IDS:
                    self.assertIsNone(source_url)
                else:
                    self.assertIsInstance(source_url, str)
                    self.assertTrue(source_url.startswith("https://"), source_url)

    def test_all_licences_are_in_provenance_vocabulary(self) -> None:
        self.assertEqual(set(providers.LICENCE_IDS), set(provenance.LICENCES))
        for row in providers.describe():
            self.assertIn(row["licence"], provenance.LICENCES, row["id"])
        for provider_id in providers.PROVIDER_IDS:
            self.assertIn(
                providers.provenance_for(provider_id)["licence"],
                provenance.LICENCES,
                provider_id,
            )

    def test_provenance_for_unknown_provider_fails_closed(self) -> None:
        with self.assertRaises(providers.NoProvider):
            providers.provenance_for("no_such_provider")

    # -- dependency hygiene ----------------------------------------------------
    def test_module_imports_no_db_psycopg_or_network(self) -> None:
        source = pathlib.Path(providers.__file__).read_text(encoding="utf-8")
        for token in (
            "import psycopg",
            "import db",
            "from db",
            "import provenance",
            "from provenance",
            "import httpx",
            "import requests",
            "import urllib",
            "import socket",
        ):
            self.assertNotIn(token, source, f"providers.py must not contain {token!r}")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
