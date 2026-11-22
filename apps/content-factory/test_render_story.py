"""Story render style: default argv unchanged, story argv shape, payload, and a real ffmpeg run."""
from __future__ import annotations

import json
import pathlib
import shutil
import subprocess

import pytest

import render

P = pathlib.Path


def test_default_style_is_the_historical_argv():
    imgs = [P("a.png"), P("b.png")]
    assert render.build_ffmpeg_argv(imgs, P("v.wav"), P("o.mp4"), 6.0) == \
        render.build_ffmpeg_argv(imgs, P("v.wav"), P("o.mp4"), 6.0, style="slideshow")


def test_unknown_style_is_refused():
    with pytest.raises(ValueError, match="style"):
        render.build_ffmpeg_argv([P("a.png")], P("v.wav"), P("o.mp4"), 3.0, style="glitter")


def _graph(argv):
    return argv[argv.index("-filter_complex") + 1]


def test_story_argv_moves_crossfades_and_ducks():
    argv = render.build_ffmpeg_argv([P("a.png"), P("b.png"), P("c.png")], P("v.wav"), P("o.mp4"),
                                    9.0, music_path=P("m.flac"), style="story")
    g = _graph(argv)
    assert g.count("zoompan=") == 3
    assert "xfade=transition=smoothleft" in g and "xfade=transition=fadewhite" in g
    assert "sidechaincompress" in g and "loudnorm=I=-14" in g
    assert argv[argv.index("-map") + 1] == "[outv]"
    # inputs: 3 images, then voice, then bed (labels stay computed from the image count)
    assert [a for a in argv if a.endswith((".png", ".wav", ".flac"))] == ["a.png", "b.png", "c.png", "v.wav", "m.flac"]


def test_story_slides_are_lengthened_to_cover_the_crossfades():
    argv = render.build_ffmpeg_argv([P("a.png"), P("b.png")], P("v.wav"), P("o.mp4"), 10.0, style="story")
    per = float(argv[argv.index("-t") + 1])
    assert per == pytest.approx((10.0 + render.STORY_XFADE) / 2)


def test_story_without_bed_normalises_the_voice_only():
    g = _graph(render.build_ffmpeg_argv([P("a.png")], P("v.wav"), P("o.mp4"), 3.0, style="story"))
    assert "xfade" not in g and "sidechaincompress" not in g and "[1:a]loudnorm" in g


def test_story_keeps_subtitles_on_the_video_chain():
    g = _graph(render.build_ffmpeg_argv([P("a.png")], P("v.wav"), P("o.mp4"), 3.0, style="story",
                                        subtitles_filter="subtitles='x.srt'"))
    assert "vignette=PI/5,fade=t=in:d=0.3,subtitles='x.srt'[outv]" in g


@pytest.mark.parametrize("body,meta,want", [
    ({}, {}, "slideshow"),
    ({"style": "story"}, {}, "story"),
    ({}, {"style": "story"}, "story"),
    ({"style": "nope"}, {}, "slideshow"),
])
def test_style_resolution(body, meta, want):
    assert render._style_requested(body, meta) == want


def test_enqueue_carries_style_only_when_given(monkeypatch):
    seen = []
    monkeypatch.setattr(render.jobs, "enqueue", lambda kind, payload: seen.append(payload) or "j1")
    cid = "00000000-0000-0000-0000-000000000001"
    render.enqueue_render(cid)
    render.enqueue_render(cid, style="story")
    assert "style" not in seen[0] and seen[1]["style"] == "story"
    with pytest.raises(ValueError):
        render.enqueue_render(cid, style="bogus")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_story_argv_renders_with_real_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.setattr(render, "_ffmpeg_bin", lambda: "ffmpeg")
    imgs = []
    for i, src in enumerate(("testsrc2", "smptebars", "rgbtestsrc")):
        p = tmp_path / f"{i}.png"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"{src}=s=768x960",
                        "-frames:v", "1", str(p)], check=True)
        imgs.append(p)
    voice, bed, out = tmp_path / "v.wav", tmp_path / "m.wav", tmp_path / "o.mp4"
    for p, f in ((voice, "440"), (bed, "220")):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=f={f}:d=4", str(p)],
                       check=True)
    argv = render.build_ffmpeg_argv(imgs, voice, out, 4.0, music_path=bed, style="story")
    subprocess.run(argv, check=True, timeout=180)
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of",
                                      "json", str(out)], capture_output=True, text=True).stdout)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (render.WIDTH, render.HEIGHT)
    assert abs(float(info["format"]["duration"]) - 4.0) < 0.3
