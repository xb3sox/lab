"""Recipes, run provenance and QC: catalog pinned to the committed files, $0 gate, reproducibility."""
from __future__ import annotations

import json
import pathlib
import subprocess
import types

import pytest

import provenance
import qc
import recipes

WORKFLOWS = pathlib.Path(__file__).resolve().parents[2] / "compose" / "heavy" / "workflows"
COMFY = sorted(r for r, v in recipes.RECIPES.items() if v.get("provider", "comfy") == "comfy")


# ----------------------------------------------------------------- committed copies
@pytest.mark.parametrize("rid", COMFY)
def test_committed_workflow_matches_the_template(rid):
    committed = json.loads((WORKFLOWS / recipes.RECIPES[rid]["workflow"]).read_text())
    assert committed == recipes.template(rid)


def test_committed_catalog_matches_the_registry():
    assert json.loads((WORKFLOWS / "recipes.json").read_text()) == recipes.catalog()


def test_model_hashes_match_the_committed_manifest():
    manifest = {}
    for line in (WORKFLOWS / "models.sha256").read_text().splitlines():
        if line.strip():
            digest, path = line.split(maxsplit=1)
            manifest[pathlib.PurePosixPath(path.lstrip("*")).name] = digest
    for name, digest in recipes.MODEL_SHA256.items():
        assert manifest.get(name) == digest


# --------------------------------------------------------------------------- gate
def test_every_shipped_comfy_recipe_is_runnable():
    for rid in COMFY:
        recipes.require_runnable(rid)


@pytest.mark.parametrize("patch,needle", [
    ({"cost": 1}, "paid"),
    ({"licence": "flux-dev-nc"}, "allowlist"),
    ({"vram_mb": 12000}, "VRAM"),
])
def test_paid_unlicensed_or_oversized_recipes_are_refused(monkeypatch, patch, needle):
    monkeypatch.setitem(recipes.RECIPES, "bad", {**recipes.RECIPES["photo-sdxl"], **patch})
    with pytest.raises(recipes.RecipeError, match=needle):
        recipes.require_runnable("bad")


def test_unknown_recipe_is_refused():
    with pytest.raises(recipes.RecipeError, match="unknown"):
        recipes.get("nope")


# ------------------------------------------------------------------ build + hash
def test_build_fills_every_placeholder():
    for rid in COMFY:
        wf, out = recipes.build(rid, prompt="a red car", seed=42, prefix="cf_1_x", ref="cf_ref_1.png")
        assert out in wf
        assert "{" not in json.dumps(wf).replace('{"', "").replace("{}", "")


def test_prompt_braces_are_not_reinterpreted():
    wf, _ = recipes.build("photo-sdxl", prompt="{seed}", seed=7, prefix="p")
    assert wf["2"]["inputs"]["text"] == "{seed}"
    assert wf["5"]["inputs"]["seed"] == 7


def test_same_seed_same_hash_different_seed_different_hash():
    a, _ = recipes.build("photo-sdxl", prompt="x", seed=42, prefix="cf_1_a")
    b, _ = recipes.build("photo-sdxl", prompt="x", seed=42, prefix="cf_1_b")
    c, _ = recipes.build("photo-sdxl", prompt="x", seed=43, prefix="cf_1_a")
    assert recipes.workflow_sha256(a) == recipes.workflow_sha256(b)  # prefix is per-run noise
    assert recipes.workflow_sha256(a) != recipes.workflow_sha256(c)


def test_zimage_keeps_its_step_floor():
    wf, _ = recipes.build("photo-zimage", prompt="x", seed=1, prefix="p", steps=3)
    assert wf["8"]["inputs"]["steps"] == 8


def test_build_matches_the_legacy_sdxl_graph():
    wf, out = recipes.build("photo-sdxl", prompt="p", seed=5, prefix="pre", width=512, height=640,
                            steps=6, cfg=1.5, sampler="dpmpp_sde", scheduler="sgm_uniform")
    assert out == "7"
    assert wf["1"]["inputs"]["ckpt_name"] == "RealVisXL_V5.0_Lightning_fp16.safetensors"
    assert wf["4"]["inputs"] == {"width": 512, "height": 640, "batch_size": 1}
    assert wf["5"]["inputs"]["steps"] == 6 and wf["5"]["inputs"]["seed"] == 5
    assert wf["7"]["inputs"]["filename_prefix"] == "pre"


def test_env_overrides_the_model_file(monkeypatch):
    monkeypatch.setenv("COMFY_CKPT", "other.safetensors")
    assert recipes.primary_model("photo-sdxl") == "other.safetensors"
    assert recipes.model_sha256("photo-sdxl") is None


# ------------------------------------------------------------------- record_run
class _Cur:
    def __init__(self, row=(1,), rowcount=1):
        self.calls, self._row, self.rowcount = [], row, rowcount

    def execute(self, sql, params):
        self.calls.append((sql, params))

    def fetchone(self):
        return self._row


def test_record_run_binds_every_value():
    cur = _Cur()
    out = provenance.record_run(cur, 3, recipe="photo-sdxl@1", seed=42, workflow_sha256="a" * 64,
                                model_sha256="b" * 64, qc={"ok": True})
    sql, params = cur.calls[0]
    assert "update asset" in sql and "%s::jsonb" in sql
    assert params == ("photo-sdxl@1", 42, "a" * 64, "b" * 64, '{"ok": true}', 3)
    assert out["seed"] == 42


@pytest.mark.parametrize("kw", [
    {"recipe": " "}, {"seed": -1}, {"seed": True}, {"workflow_sha256": "short"},
])
def test_record_run_rejects_bad_values(kw):
    args = {"recipe": "r@1", "seed": 1, "workflow_sha256": "a" * 64, **kw}
    with pytest.raises(ValueError):
        provenance.record_run(_Cur(), 1, **args)


def test_record_run_missing_row():
    with pytest.raises(ValueError, match="not found"):
        provenance.record_run(_Cur(row=None, rowcount=0), 9, recipe="r@1", seed=1,
                              workflow_sha256="a" * 64)


# ---------------------------------------------------------------------------- QC
def _fake_run(outputs):
    def run(argv, **_kw):
        tool = "ffprobe" if "ffprobe" in argv[0] else "ffmpeg"
        key = tool if tool == "ffprobe" else next((k for k in outputs if k in " ".join(argv)), "ffmpeg")
        out, err = outputs.get(key, ("", ""))
        return types.SimpleNamespace(returncode=0, stdout=out, stderr=err)
    return run


def _probe(w=768, h=768, duration=None, audio=False):
    streams = [{"codec_type": "video", "width": w, "height": h}]
    if audio:
        streams.append({"codec_type": "audio"})
    fmt = {"duration": str(duration)} if duration is not None else {}
    return json.dumps({"streams": streams, "format": fmt})


def test_image_ok(monkeypatch):
    monkeypatch.setattr(qc, "_run", _fake_run({
        "ffprobe": (_probe(), ""),
        "signalstats": ("lavfi.signalstats.YAVG=110.2\nlavfi.signalstats.YMIN=3\nlavfi.signalstats.YMAX=250\n", ""),
    }))
    res = qc.check_image("x.png", width=768, height=768)
    assert res["ok"] and res["checks"]["size"] == [768, 768]


def test_image_black_flat_and_wrong_size_are_flagged(monkeypatch):
    monkeypatch.setattr(qc, "_run", _fake_run({
        "ffprobe": (_probe(512, 512), ""),
        "signalstats": ("lavfi.signalstats.YAVG=2\nlavfi.signalstats.YMIN=0\nlavfi.signalstats.YMAX=5\n", ""),
    }))
    res = qc.check_image("x.png", width=768, height=768)
    assert not res["ok"] and len(res["issues"]) == 3


def test_unreadable_image(monkeypatch):
    monkeypatch.setattr(qc, "_run", lambda argv, **kw: types.SimpleNamespace(returncode=1, stdout="", stderr=""))
    assert qc.check_image("x.png")["issues"] == ["unreadable image"]


def test_video_black_freeze_and_loudness(monkeypatch):
    monkeypatch.setattr(qc, "_run", _fake_run({
        "ffprobe": (_probe(1080, 1920, duration=10, audio=True), ""),
        "blackdetect": ("", "black_start:0 black_end:3 black_duration:3\n"
                            "lavfi.freezedetect.freeze_duration: 6\n"),
        "ebur128": ("", "  I:         -30.5 LUFS\n"),
    }))
    res = qc.check_video("x.mp4")
    assert res["checks"]["black_share"] == 0.3 and res["checks"]["freeze_share"] == 0.6
    assert res["checks"]["lufs"] == -30.5 and len(res["issues"]) == 3


def test_safe_turns_missing_ffmpeg_into_a_flag(monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("ffprobe")
    monkeypatch.setattr(qc, "_run", boom)
    res = qc.safe(qc.check_image, "x.png")
    assert not res["ok"] and "qc unavailable" in res["issues"][0]


def test_safe_turns_timeout_into_a_flag(monkeypatch):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired("ffmpeg", 1)
    monkeypatch.setattr(qc, "_run", slow)
    assert not qc.safe(qc.check_video, "x.mp4")["ok"]


# ------------------------------------------------------------------ ref recipes
@pytest.mark.parametrize("rid", ["character-sdxl", "motion-ltxv"])
def test_ref_recipes_refuse_without_a_reference(rid):
    with pytest.raises(recipes.RecipeError, match="reference"):
        recipes.build(rid, prompt="x", seed=1, prefix="p")


def test_character_routes_the_model_through_ip_adapter():
    wf, _ = recipes.build("character-sdxl", prompt="x", seed=1, prefix="p", ref="cf_ref_9.png")
    assert wf["5"]["inputs"]["model"] == ["11", 0]
    assert wf["10"]["inputs"]["image"] == "cf_ref_9.png"
    assert wf["11"]["inputs"]["weight"] == 0.5 and wf["11"]["inputs"]["model"] == ["12", 0]


def test_ltxv_length_is_8n_plus_1_and_dims_multiple_of_32():
    wf, out = recipes.build("motion-ltxv", prompt="x", seed=1, prefix="p", ref="r.png")
    i = wf["7"]["inputs"]
    assert (i["length"] - 1) % 8 == 0 and i["width"] % 32 == 0 and i["height"] % 32 == 0
    assert wf[out]["class_type"] == "SaveWEBM"


def test_hash_ignores_the_webm_prefix_too():
    a, _ = recipes.build("motion-ltxv", prompt="x", seed=1, prefix="a", ref="r.png")
    b, _ = recipes.build("motion-ltxv", prompt="x", seed=1, prefix="b", ref="r.png")
    assert recipes.workflow_sha256(a) == recipes.workflow_sha256(b)


# ------------------------------------------------------------------ cloud lanes
@pytest.mark.parametrize("rid,env", [("photo-flux-cf", "CLOUDFLARE_AI_TOKEN"), ("motion-ltxv13b-hf", "allowlist")])
def test_cloud_recipes_fail_closed_without_a_token(monkeypatch, rid, env):
    for n in ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_AI_TOKEN", "HF_TOKEN"):
        monkeypatch.delenv(n, raising=False)
    with pytest.raises(recipes.RecipeError, match=env):
        recipes.require_runnable(rid)


def test_unreviewed_ltxv_licence_is_refused_even_with_a_token(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "decoy")
    with pytest.raises(recipes.RecipeError, match="allowlist"):
        recipes.require_runnable("motion-ltxv13b-hf")


def test_flux_cf_runnable_once_configured(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setenv("CLOUDFLARE_AI_TOKEN", "decoy")
    assert recipes.require_runnable("photo-flux-cf")["provider"] == "cloudflare"
