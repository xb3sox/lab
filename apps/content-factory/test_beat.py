"""Unit tests for beat.py -- stdlib ``unittest`` only, fully hermetic.

Run from the app directory with::

    python -m unittest test_sfx test_beat -v

What is faked
-------------
* **librosa** -- never imported for real. The unavailable case injects ``None`` into
  ``sys.modules`` (which makes ``import librosa`` raise ``ImportError``) and the success case
  injects a stub module exposing exactly the three calls ``analyze`` makes (``load``,
  ``beat.beat_track``, ``frames_to_time``). No decode, no native dependency, no audio file is
  ever opened for reading.
* **MEDIA** -- every test gets a fresh temporary directory through ``MEDIA_DIR``; the files
  created there are empty placeholders (the stub never reads their bytes).

Covers: the dependency-free ``grid`` arithmetic (interval, offset, bar starts, caps), BPM
measurement from beat times, every path-safety refusal (absolute, traversal, non-audio suffix,
missing/empty/oversized file), the lazy-import contract (``BeatUnavailable`` names the package
and the rebuild command), tempo/frame normalisation for both scalar and array returns,
undecodable and out-of-range tempo failures, the ``max_beats`` cap and the ``describe()``
surface.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import beat  # noqa: E402


# --------------------------------------------------------------------------- helpers
class FakeScalar:
    """A numpy-ish 0-d value: ``_tempo_value`` calls ``.item()`` on it."""

    def __init__(self, value):
        self._value = value

    def item(self):
        return self._value


class FakeLibrosa(types.ModuleType):
    """Exactly the surface ``analyze`` uses."""

    def __init__(self, *, tempo=128.0, frames=(0.0, 21.5, 43.0), samples=None,
                 rate_out=22050, load_error: BaseException | None = None,
                 tempo_error: BaseException | None = None,
                 frames_error: BaseException | None = None,
                 tempo_as_array: bool = False):
        super().__init__("librosa")
        self.tempo = tempo
        self.frames = list(frames)
        self.samples = samples if samples is not None else [0.0] * rate_out
        self.rate_out = rate_out
        self.load_error = load_error
        self.tempo_error = tempo_error
        self.frames_error = frames_error
        self.tempo_as_array = tempo_as_array
        self.calls: list[tuple] = []
        self.beat = types.SimpleNamespace(beat_track=self._beat_track)

    def load(self, path, sr=None, mono=True, duration=None, **kwargs):
        # ``**kwargs`` on purpose: a pinned ``res_type`` (e.g. kaiser_fast) needs resampy,
        # which librosa does not install -- the 44.1 kHz files in this lab would fail to decode.
        self.calls.append(("load", path, sr, mono, duration, dict(kwargs)))
        if self.load_error is not None:
            raise self.load_error
        return self.samples, self.rate_out

    def _beat_track(self, y=None, sr=None):
        self.calls.append(("beat_track", sr))
        if self.tempo_error is not None:
            raise self.tempo_error
        tempo = [self.tempo] if self.tempo_as_array else FakeScalar(self.tempo)
        return tempo, list(self.frames)

    def frames_to_time(self, frames, sr=None):
        self.calls.append(("frames_to_time", sr, len(list(frames))))
        if self.frames_error is not None:
            raise self.frames_error
        return list(frames)


# --------------------------------------------------------------------------- base case
class _Base(unittest.TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp(prefix="beat-test-")
        self.addCleanup(shutil.rmtree, self.media, True)
        patcher = mock.patch.dict(os.environ, {"MEDIA_DIR": self.media, "MEDIA": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def add_file(self, name: str, content: bytes = b"audio") -> pathlib.Path:
        path = pathlib.Path(self.media) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def with_librosa(self, stub: FakeLibrosa) -> FakeLibrosa:
        patcher = mock.patch.dict(sys.modules, {"librosa": stub})
        patcher.start()
        self.addCleanup(patcher.stop)
        return stub

    def without_librosa(self) -> None:
        patcher = mock.patch.dict(sys.modules, {"librosa": None})
        patcher.start()
        self.addCleanup(patcher.stop)


# =========================================================================== constants
class ConstantsTests(unittest.TestCase):
    def test_caps_and_ranges(self):
        self.assertEqual(beat.MAX_FILE_BYTES, 200 * 1024 * 1024)
        self.assertEqual(beat.LIBRARY, "librosa")
        self.assertEqual(beat.MIN_BPM, 30.0)
        self.assertEqual(beat.MAX_BPM, 300.0)
        self.assertLess(beat.MIN_BPM, beat.MAX_BPM)
        self.assertIn(".flac", beat.AUDIO_SUFFIXES)
        self.assertIn(".wav", beat.AUDIO_SUFFIXES)
        self.assertNotIn(".mp4", beat.AUDIO_SUFFIXES)  # video is not decoded here

    def test_error_hierarchy(self):
        self.assertTrue(issubclass(beat.BeatUnavailable, beat.BeatError))
        self.assertTrue(issubclass(beat.BeatRequestError, beat.BeatError))
        self.assertTrue(issubclass(beat.BeatValueError, beat.BeatError))
        self.assertTrue(issubclass(beat.BeatValueError, ValueError))

    def test_unavailable_names_the_package_and_the_fix(self):
        error = beat.BeatUnavailable()
        self.assertEqual(error.library, "librosa")
        self.assertIn("librosa", str(error))
        self.assertIn("rebuild", str(error))


# =========================================================================== grid
class GridTests(_Base):
    def test_120_bpm_for_60_seconds(self):
        result = beat.grid(120, 60)
        self.assertEqual(result["bpm"], 120.0)
        self.assertEqual(result["interval"], 0.5)
        self.assertEqual(result["beat_count"], 120)
        self.assertEqual(result["beats"][0], 0.0)
        self.assertEqual(result["beats"][1], 0.5)
        self.assertEqual(result["beats"][-1], 59.5)
        self.assertEqual(result["bars"], 30)
        self.assertEqual(result["bar_starts"][:3], [0.0, 2.0, 4.0])

    def test_offset_shifts_the_grid_and_nothing_starts_early(self):
        result = beat.grid(100, 3, offset=0.25)
        self.assertEqual(result["beats"][0], 0.25)
        self.assertEqual(result["interval"], 0.6)
        for value in result["beats"]:
            self.assertGreaterEqual(value, 0.25)
            self.assertLess(value, 3.0)

    def test_zero_duration_is_empty(self):
        result = beat.grid(120, 0)
        self.assertEqual(result["beat_count"], 0)
        self.assertEqual(result["beats"], [])
        self.assertEqual(result["bars"], 0)

    def test_beats_per_bar(self):
        self.assertEqual(beat.grid(120, 4, beats_per_bar=3)["bar_starts"], [0.0, 1.5, 3.0])

    def test_output_is_capped(self):
        result = beat.grid(300, 900)
        self.assertEqual(result["beat_count"], beat.MAX_BEATS)
        self.assertTrue(result["beats"])

    def test_invalid_arguments_are_typed(self):
        cases = (
            {"bpm": 0}, {"bpm": 29}, {"bpm": 301}, {"bpm": "abc"}, {"bpm": float("nan")},
            {"bpm": True},
        )
        for override in cases:
            arguments = {"bpm": 120, "seconds": 10}
            arguments.update(override)
            with self.subTest(arguments=arguments):
                with self.assertRaises(beat.BeatValueError):
                    beat.grid(**arguments)

    def test_invalid_seconds_and_bars(self):
        for arguments in (
            {"bpm": 120, "seconds": -1},
            {"bpm": 120, "seconds": beat.MAX_SECONDS + 1},
            {"bpm": 120, "seconds": 10, "beats_per_bar": 0},
            {"bpm": 120, "seconds": 10, "beats_per_bar": 17},
            {"bpm": 120, "seconds": 10, "beats_per_bar": "4"},
            {"bpm": 120, "seconds": 10, "offset": -0.5},
        ):
            with self.subTest(arguments=arguments):
                with self.assertRaises(beat.BeatValueError):
                    beat.grid(**arguments)

    def test_grid_needs_no_dependency(self):
        self.without_librosa()
        self.assertEqual(beat.grid(120, 10)["beat_count"], 20)


# =========================================================================== bpm measurement
class BpmFromBeatsTests(unittest.TestCase):
    def test_half_second_beats_are_120(self):
        self.assertEqual(beat.bpm_from_beats([0.0, 0.5, 1.0, 1.5]), 120.0)

    def test_median_ignores_one_dropped_beat(self):
        self.assertEqual(beat.bpm_from_beats([0.0, 0.5, 1.0, 3.0, 3.5]), 120.0)

    def test_too_few_or_flat_beats_are_typed_errors(self):
        for beats in ([], [0.0], [0.5, 0.5], "nope"):
            with self.subTest(beats=beats):
                with self.assertRaises(beat.BeatValueError):
                    beat.bpm_from_beats(beats)


# =========================================================================== path safety
class PathSafetyTests(_Base):
    def test_absolute_and_traversal_names_are_refused(self):
        for name in (
            "/etc/passwd.wav",
            "C:\\Windows\\win.wav",
            "../outside.wav",
            "a/../../b.wav",
            "renders/../../x.wav",
            "",
            "   ",
            None,
            5,
        ):
            with self.subTest(name=name):
                with self.assertRaises(beat.BeatValueError):
                    beat.analyze(name)

    def test_non_audio_suffix_is_refused(self):
        for name in ("clip.mp4", "notes.txt", "noextension"):
            with self.subTest(name=name):
                with self.assertRaises(beat.BeatValueError):
                    beat.analyze(name)

    def test_nested_audio_name_under_media_is_allowed(self):
        self.add_file("renders/take.wav")
        self.with_librosa(FakeLibrosa())
        self.assertEqual(beat.analyze("renders/take.wav")["file"], "take.wav")


# =========================================================================== analyze
class AnalyzeTests(_Base):
    def test_missing_file_is_a_typed_request_error(self):
        with self.assertRaises(beat.BeatRequestError):
            beat.analyze("absent.wav")

    def test_empty_file_is_refused(self):
        self.add_file("empty.wav", b"")
        with self.assertRaises(beat.BeatRequestError):
            beat.analyze("empty.wav")

    def test_oversized_file_is_refused(self):
        self.add_file("big.wav", b"x" * 64)
        patcher = mock.patch.object(beat, "MAX_FILE_BYTES", 32)
        patcher.start()
        self.addCleanup(patcher.stop)
        with self.assertRaises(beat.BeatRequestError) as ctx:
            beat.analyze("big.wav")
        self.assertIn("cap", str(ctx.exception))

    def test_missing_librosa_is_beat_unavailable_not_a_crash(self):
        self.add_file("take.wav")
        self.without_librosa()
        with self.assertRaises(beat.BeatUnavailable) as ctx:
            beat.analyze("take.wav")
        self.assertIn("librosa", str(ctx.exception))

    def test_detects_tempo_and_beat_times(self):
        self.add_file("take.wav")
        stub = self.with_librosa(FakeLibrosa(tempo=128.0, frames=(0.0, 21.5, 43.0)))
        result = beat.analyze("take.wav")

        self.assertEqual(result["file"], "take.wav")
        self.assertEqual(result["bpm"], 128.0)
        self.assertEqual(result["beats"], [0.0, 21.5, 43.0])
        self.assertEqual(result["beat_count"], 3)
        self.assertEqual(result["duration"], 1.0)
        self.assertEqual(result["sample_rate"], 22050)
        self.assertFalse(result["truncated"])
        self.assertEqual(stub.calls[0][0], "load")
        self.assertEqual(stub.calls[0][2], 22050)  # decode rate
        self.assertTrue(stub.calls[0][3])  # mono

    def test_array_shaped_tempo_is_accepted(self):
        self.add_file("take.wav")
        self.with_librosa(FakeLibrosa(tempo=97.5, tempo_as_array=True))
        self.assertEqual(beat.analyze("take.wav")["bpm"], 97.5)

    def test_max_beats_caps_and_flags_truncation(self):
        self.add_file("take.wav")
        self.with_librosa(FakeLibrosa(frames=(0.0, 1.0, 2.0, 3.0, 4.0)))
        result = beat.analyze("take.wav", max_beats=2)
        self.assertEqual(result["beats"], [0.0, 1.0])
        self.assertTrue(result["truncated"])

    def test_out_of_range_tempo_is_a_request_error(self):
        for tempo in (10.0, 400.0, 0.0):
            with self.subTest(tempo=tempo):
                self.add_file("take.wav")
                self.with_librosa(FakeLibrosa(tempo=tempo))
                with self.assertRaises(beat.BeatRequestError):
                    beat.analyze("take.wav")

    def test_undecodable_file_is_a_request_error(self):
        self.add_file("take.wav")
        self.with_librosa(FakeLibrosa(load_error=RuntimeError("no decoder")))
        with self.assertRaises(beat.BeatRequestError) as ctx:
            beat.analyze("take.wav")
        self.assertIn("decoded", str(ctx.exception))

    def test_frame_conversion_failure_is_a_request_error(self):
        self.add_file("take.wav")
        self.with_librosa(FakeLibrosa(frames_error=RuntimeError("boom")))
        with self.assertRaises(beat.BeatRequestError):
            beat.analyze("take.wav")


# =========================================================================== env / status
class EnvStatusTests(_Base):
    def test_sample_rate_override(self):
        for raw, expected in (("16000", 16000), ("44100", 44100), ("96000", 22050), ("0", 22050),
                              ("x", 22050)):
            with self.subTest(raw=raw):
                with mock.patch.dict(os.environ, {beat.SAMPLE_RATE_ENV: raw}):
                    self.assertEqual(beat.sample_rate(), expected)

    def test_media_dir_precedence(self):
        with mock.patch.dict(os.environ, {"MEDIA_DIR": self.media, "MEDIA": "/elsewhere"}):
            self.assertEqual(str(beat.media_dir()), str(pathlib.Path(self.media)))

    def test_describe_surface(self):
        snapshot = beat.describe()
        self.assertEqual(snapshot["analyze_requires"], "librosa")
        self.assertTrue(snapshot["grid_dependency_free"])
        self.assertEqual(snapshot["bpm_range"], [30.0, 300.0])
        self.assertNotIn("MEDIA_DIR=", str(snapshot))

    def test_availability_follows_the_installed_package(self):
        """``available()`` must reflect the import, not merely be a copy of itself."""
        with mock.patch.object(beat.importlib.util, "find_spec", return_value=None):
            self.assertFalse(beat.available())
        with mock.patch.object(beat.importlib.util, "find_spec", return_value=object()):
            self.assertTrue(beat.available())

    def test_analyze_without_librosa_never_guesses(self):
        self.add_file("take.wav")
        self.without_librosa()
        with self.assertRaises(beat.BeatUnavailable):
            beat.analyze("take.wav")


# =========================================================================== portability
class PortabilityTests(_Base):
    def test_load_does_not_pin_a_resampy_filter(self):
        """``res_type='kaiser_fast'`` would need resampy, which librosa does not install."""
        self.add_file("take.wav")
        stub = self.with_librosa(FakeLibrosa())
        beat.analyze("take.wav")
        load_call = [call for call in stub.calls if call[0] == "load"][0]
        self.assertEqual(load_call[5], {})  # no kwargs: default soxr_hq
        self.assertNotIn("res_type", load_call[5])

    def test_drive_relative_name_is_refused(self):
        self.add_file("take.wav")
        self.with_librosa(FakeLibrosa())
        with self.assertRaises(beat.BeatValueError):
            beat.analyze("C:take.wav")
        with self.assertRaises(beat.BeatValueError):
            beat.analyze("C:\\media\\take.wav")

    def test_missing_file_is_beat_not_found(self):
        self.with_librosa(FakeLibrosa())
        with self.assertRaises(beat.BeatNotFound):
            beat.analyze("absent.wav")


# =========================================================================== grid cap
class GridCapTests(unittest.TestCase):
    def test_cap_sets_truncated(self):
        capped = beat.grid(300, 900)
        self.assertEqual(capped["beat_count"], beat.MAX_BEATS)
        self.assertTrue(capped["truncated"])

    def test_normal_grid_is_not_truncated(self):
        result = beat.grid(120, 60)
        self.assertFalse(result["truncated"])


# =========================================================================== decode lock
class AnalyzeLockTests(_Base):
    """The dashboard can ask for any MEDIA file; one decode at a time per process."""

    def test_concurrent_analyze_calls_do_not_overlap(self):
        self.add_file("a.wav")
        self.add_file("b.wav")
        state = {"active": 0, "peak": 0}
        guard = threading.Lock()

        class SlowLoad(FakeLibrosa):
            def load(self, path, sr=None, mono=True, duration=None, **kwargs):
                with guard:
                    state["active"] += 1
                    state["peak"] = max(state["peak"], state["active"])
                try:
                    time.sleep(0.05)  # a "cold decode"
                    return super().load(path, sr=sr, mono=mono, duration=duration, **kwargs)
                finally:
                    with guard:
                        state["active"] -= 1

        self.with_librosa(SlowLoad())
        threads = [
            threading.Thread(target=beat.analyze, args=(name,), daemon=True)
            for name in ("a.wav", "b.wav")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        self.assertEqual(state["peak"], 1)  # never two decodes at once
        self.assertEqual(state["active"], 0)

    def test_grid_never_takes_the_decode_lock(self):
        held = beat.ANALYZE_LOCK.acquire(blocking=False)
        self.assertTrue(held, "the lock should have been free")
        try:
            self.assertEqual(beat.grid(120, 10)["beat_count"], 20)  # pure math, no lock
        finally:
            beat.ANALYZE_LOCK.release()


if __name__ == "__main__":
    unittest.main()
