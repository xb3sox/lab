"""Unit tests for subtitles.py -- stdlib ``unittest`` only, fully hermetic.

Run from the app directory with::

    python -m unittest test_subtitles -v

What is faked
-------------
* **HTTP** -- ``urllib.request.urlopen`` is replaced, so the whisper.cpp multipart request is
  inspected (URL, method, boundary, fields, filename, audio content type, timeout) and the
  response body is a fixture. No network, no whisper container.
* **MEDIA** -- every test gets a fresh temporary directory via ``MEDIA_DIR``; audio fixtures and
  SRT outputs are written there only. No ffmpeg, no psycopg (this module has no DB code).

Covers: env/default/disable semantics and ``describe``; the multipart contract (fields,
filename, audio content type, language hint, timeout); SRT cleaning (CRLF, leading space,
HTML tags, bidi controls, missing blank lines, malformed/junk lines, reversed and empty cues,
overlaps, long-cue split by word count, two-line wrapping, cue/char caps); HTTP failure
classification; atomic SRT writes; and the ffmpeg filter fragment (quoting and ``:`` escaping,
traversal/apostrophe refusal).
"""

from __future__ import annotations

import io
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import subtitles  # noqa: E402

CID = "7d3f9a4e-2b1c-4d6e-9f80-a1b2c3d4e5f6"

VALID_SRT = (
    "1\n"
    "00:00:00,000 --> 00:00:02,000\n"
    " The quick brown fox\n"
    "\n"
    "2\n"
    "00:00:02,000 --> 00:00:04,500\n"
    "jumps over the lazy dog.\n"
)

MALFORMED_SRT = (
    "\ufeff\n"
    "1\n"
    "00:00:00,000 --> 00:00:01,000\n"
    "<b>Hello</b> \u202eWorld\u202c\n"
    "\n"
    "junk line before the next timing\n"
    "2\n"
    "00:00:01,000 --> 00:00:00,500\n"
    "backwards in time\n"
    "\n"
    "3\n"
    "00:00:02,000 --> 00:00:03,000\n"
    "\n"
    "4\n"
    "00:00:03,000 --> 00:00:04,000\n"
    "<i>Fine</i>\n"
)

MISSING_BLANK_LINE_SRT = (
    "1\n"
    "00:00:00,000 --> 00:00:01,000\n"
    "First cue\n"
    "2\n"
    "00:00:01,000 --> 00:00:02,000\n"
    "Second cue\n"
)

OVERLAP_SRT = (
    "1\n"
    "00:00:00,000 --> 00:00:03,000\n"
    "overlap first\n"
    "\n"
    "2\n"
    "00:00:02,000 --> 00:00:04,000\n"
    "overlap second\n"
)

LONG_CUE_SRT = (
    "1\n"
    "00:00:00,000 --> 00:00:09,000\n"
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty twenty-one twenty-two twenty-three "
    "twenty-four twenty-five twenty-six twenty-seven twenty-eight twenty-nine thirty\n"
)

WRAP_SRT = (
    "1\n"
    "00:00:00,000 --> 00:00:02,000\n"
    "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima\n"
)


def make_wav(seconds: float = 2.0, rate: int = 24000) -> bytes:
    """A real PCM WAV (the fake ASR never decodes it, but it keeps fixtures honest)."""
    import wave

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x01\x00" * int(rate * seconds))
    return buffer.getvalue()


class FakeResponse:
    """Stand-in for the urlopen context manager (only what subtitles.py reads)."""

    def __init__(self, data: bytes = b"", status: int = 200):
        self._payload = data
        self.status = status

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            data, self._payload = self._payload, b""
            return data
        data, self._payload = self._payload[:size], self._payload[size:]
        return data

    def getcode(self) -> int:
        return self.status

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc_info) -> bool:
        return False


class FakeHTTP:
    """Replacement for urllib.request.urlopen: records the request, returns a fixture body."""

    def __init__(self, data: bytes = b"", status: int = 200):
        self.data = data
        self.status = status
        self.error: BaseException | None = None
        self.calls: list[dict] = []

    def __call__(self, request, timeout=None):
        self.calls.append({"request": request, "timeout": timeout})
        if self.error is not None:
            raise self.error
        return FakeResponse(self.data, self.status)


class SubtitlesTESTBase(unittest.TestCase):
    """Fresh MEDIA dir, deterministic env and a fake urlopen for every test."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.media = pathlib.Path(self.tmp.name)

        env = mock.patch.dict(os.environ, {"MEDIA_DIR": str(self.media)}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("MEDIA", None)
        os.environ.pop(subtitles.WHISPER_URL_ENV, None)

        self.http = FakeHTTP(VALID_SRT.encode("utf-8"))
        http_patch = mock.patch("urllib.request.urlopen", self.http)
        http_patch.start()
        self.addCleanup(http_patch.stop)

    # -- helpers ---------------------------------------------------------
    def audio_path(self, name: str = "voice.wav", data: bytes | None = None) -> pathlib.Path:
        path = self.media / "renders" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(make_wav(2.0) if data is None else data)
        return path

    def transcribe(self, srt_text: str, **kwargs):
        self.http.data = srt_text.encode("utf-8")
        return subtitles.transcribe(self.audio_path(), **kwargs)

    def request_body(self) -> bytes:
        return bytes(self.http.calls[0]["request"].data)

    def request_header(self, name: str) -> str | None:
        return self.http.calls[0]["request"].get_header(name)


# --------------------------------------------------------------------------- env / describe
class EnvTests(SubtitlesTESTBase):
    def test_default_url_when_env_is_unset(self):
        self.assertEqual(subtitles.whisper_url(), "http://whisper-asr:9000")
        self.assertEqual(subtitles.DEFAULT_WHISPER_URL, "http://whisper-asr:9000")
        self.assertTrue(subtitles.available())

    def test_env_override_strips_a_trailing_slash(self):
        with mock.patch.dict(os.environ, {"WHISPER_URL": "http://asr.test:9000/"}, clear=False):
            self.assertEqual(subtitles.whisper_url(), "http://asr.test:9000")

    def test_blank_env_disables_the_lane_with_the_env_name_only(self):
        with mock.patch.dict(os.environ, {"WHISPER_URL": "   "}, clear=False):
            with self.assertRaises(subtitles.SubtitlesUnavailable) as raised:
                subtitles.whisper_url()
            self.assertEqual(raised.exception.env_names, ("WHISPER_URL",))
            self.assertIn("WHISPER_URL", str(raised.exception))
            self.assertFalse(subtitles.available())

    def test_invalid_url_fails_closed(self):
        with mock.patch.dict(os.environ, {"WHISPER_URL": "whisper-asr:9000"}, clear=False):
            with self.assertRaises(subtitles.SubtitlesRequestError):
                subtitles.whisper_url()
            self.assertFalse(subtitles.available())

    def test_url_with_credentials_is_rejected_and_the_secret_never_leaks(self):
        secret = "s3cr3t-token-value"
        with mock.patch.dict(
            os.environ, {"WHISPER_URL": f"http://user:{secret}@whisper-asr:9000"}, clear=False
        ):
            with self.assertRaises(subtitles.SubtitlesRequestError) as raised:
                subtitles.whisper_url()
            self.assertNotIn(secret, str(raised.exception))
            self.assertIn("value not shown", str(raised.exception))

    def test_describe_is_configured_by_default(self):
        info = subtitles.describe()

        self.assertTrue(info["configured"])
        self.assertEqual(info["provider"], "whisper_cpp")
        self.assertEqual(info["endpoint"], "http://whisper-asr:9000/v1/audio/transcriptions")
        self.assertEqual(info["env_required"], ["WHISPER_URL"])
        self.assertEqual(info["max_cues"], subtitles.MAX_CUES)
        self.assertIn("FontName=DejaVu Sans", info["force_style"])
        self.assertIn("whisper.cpp", info["notes"])

    def test_describe_disabled_has_no_endpoint(self):
        with mock.patch.dict(os.environ, {"WHISPER_URL": ""}, clear=False):
            info = subtitles.describe()

        self.assertFalse(info["configured"])
        self.assertIsNone(info["endpoint"])
        self.assertEqual(info["default_url"], subtitles.DEFAULT_WHISPER_URL)


# --------------------------------------------------------------------------- multipart / HTTP
class MultipartRequestTests(SubtitlesTESTBase):
    def test_request_contract_and_parsed_result(self):
        audio = self.audio_path()

        result = subtitles.transcribe(audio)

        self.assertEqual(len(self.http.calls), 1)
        call = self.http.calls[0]
        request = call["request"]
        self.assertEqual(call["timeout"], subtitles.ASR_TIMEOUT)
        self.assertEqual(call["timeout"], 300)
        self.assertEqual(
            request.full_url, "http://whisper-asr:9000/v1/audio/transcriptions"
        )
        self.assertEqual(request.get_method(), "POST")
        content_type = self.request_header("Content-type") or ""
        self.assertTrue(content_type.startswith("multipart/form-data; boundary="))
        boundary = content_type.split("boundary=", 1)[1]
        body = self.request_body()
        self.assertIn(b'name="response_format"', body)
        self.assertIn(b"\r\n\r\nsrt\r\n", body)
        self.assertIn(b'name="file"; filename="voice.wav"', body)
        self.assertIn(b"Content-Type: audio/wav", body)
        self.assertIn(make_wav(2.0), body)  # the real audio bytes travel in the body
        self.assertTrue(body.endswith(f"--{boundary}--\r\n".encode()))
        self.assertNotIn(b'name="language"', body)

        self.assertEqual(result["segments"], 2)
        self.assertEqual(result["chars"], 43)
        self.assertIsNone(result["language"])
        self.assertTrue(result["srt"].startswith("1\n00:00:00,000 --> 00:00:02,000\n"))
        self.assertIn("The quick brown fox", result["srt"])

    def test_language_hint_is_normalised_and_sent(self):
        self.transcribe(VALID_SRT, language="EN")

        body = self.request_body()
        self.assertIn(b'name="language"', body)
        self.assertIn(b"\r\n\r\nen\r\n", body)

    def test_custom_timeout_is_passed_to_urlopen(self):
        subtitles.transcribe(self.audio_path(), timeout=12.5)

        self.assertEqual(self.http.calls[0]["timeout"], 12.5)

    def test_invalid_language_is_refused_before_any_request(self):
        for bad in ("<script>", "english language", "e", 1234):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    subtitles.transcribe(self.audio_path(), language=bad)
        self.assertEqual(self.http.calls, [])

    def test_invalid_timeout_is_refused_before_any_request(self):
        for bad in (0, -1, "soon", True):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    subtitles.transcribe(self.audio_path(), timeout=bad)
        self.assertEqual(self.http.calls, [])

    def test_missing_audio_file_is_a_typed_request_error(self):
        with self.assertRaises(subtitles.SubtitlesRequestError):
            subtitles.transcribe(self.media / "nope.wav")
        self.assertEqual(self.http.calls, [])

    def test_empty_audio_file_is_a_typed_request_error(self):
        with self.assertRaises(subtitles.SubtitlesRequestError):
            subtitles.transcribe(self.audio_path(data=b""))
        self.assertEqual(self.http.calls, [])

    def test_oversized_audio_file_is_refused_before_reading_it(self):
        path = self.audio_path(data=b"\x00" * 32)
        with mock.patch.object(subtitles, "MAX_AUDIO_BYTES", 16):
            with self.assertRaises(subtitles.SubtitlesRequestError) as raised:
                subtitles.transcribe(path)
        self.assertIn("cap", str(raised.exception))
        self.assertEqual(self.http.calls, [])

    def test_digit_filename_is_sanitised(self):
        path = self.audio_path(name="odd name!.wav")

        subtitles.transcribe(path)

        self.assertIn(b'filename="odd_name_.wav"', self.request_body())


# --------------------------------------------------------------------------- HTTP failures
class HttpFailureTests(SubtitlesTESTBase):
    def test_http_500_is_a_request_error(self):
        import urllib.error

        self.http.error = urllib.error.HTTPError(
            "http://whisper-asr:9000/v1/audio/transcriptions", 500, "boom", {}, io.BytesIO(b"")
        )
        with self.assertRaises(subtitles.SubtitlesRequestError) as raised:
            subtitles.transcribe(self.audio_path())
        self.assertIn("HTTP 500", str(raised.exception))

    def test_unreachable_service_is_a_request_error(self):
        import urllib.error

        self.http.error = urllib.error.URLError(ConnectionRefusedError("refused"))
        with self.assertRaises(subtitles.SubtitlesRequestError) as raised:
            subtitles.transcribe(self.audio_path())
        self.assertIn("unreachable", str(raised.exception))

    def test_timeout_is_a_request_error(self):
        self.http.error = TimeoutError("timed out")
        with self.assertRaises(subtitles.SubtitlesRequestError) as raised:
            subtitles.transcribe(self.audio_path())
        self.assertIn("timed out", str(raised.exception))

    def test_non_2xx_status_is_a_request_error(self):
        self.http.status = 503
        with self.assertRaises(subtitles.SubtitlesRequestError) as raised:
            subtitles.transcribe(self.audio_path())
        self.assertIn("HTTP 503", str(raised.exception))

    def test_non_utf8_body_is_decoded_not_crashing(self):
        self.http.data = b"\xff\xfe\x00garbage"

        result = subtitles.transcribe(self.audio_path())

        self.assertEqual(result["segments"], 0)
        self.assertEqual(result["srt"], "")


# --------------------------------------------------------------------------- SRT cleaning
class CleanSrtTests(SubtitlesTESTBase):
    def test_canonical_srt_is_renumbered_and_plain(self):
        result = self.transcribe(VALID_SRT)

        self.assertEqual(
            result["srt"],
            "1\n00:00:00,000 --> 00:00:02,000\n"
            "The quick brown fox\n"
            "\n"
            "2\n00:00:02,000 --> 00:00:04,500\n"
            "jumps over the lazy dog.\n"
            "\n",
        )
        self.assertEqual(result["segments"], 2)

    def test_crlf_input_is_normalised(self):
        crlf = VALID_SRT.replace("\n", "\r\n")

        result = self.transcribe(crlf)

        self.assertNotIn("\r", result["srt"])
        self.assertIn("The quick brown fox", result["srt"])
        self.assertEqual(result["segments"], 2)

    def test_malformed_input_is_repaired(self):
        result = self.transcribe(MALFORMED_SRT)

        self.assertEqual(result["segments"], 2)
        self.assertIn("Hello World", result["srt"])
        self.assertIn("Fine", result["srt"])
        self.assertNotIn("<b>", result["srt"])
        self.assertNotIn("<i>", result["srt"])
        self.assertNotIn("\u202e", result["srt"])
        self.assertNotIn("\ufeff", result["srt"])
        self.assertNotIn("backwards in time", result["srt"])  # reversed timestamp dropped
        # Reversed cue dropped, empty cue dropped -> exactly two cues, renumbered from 1.
        self.assertTrue(result["srt"].startswith("1\n"))
        self.assertNotIn("\n3\n", result["srt"])

    def test_missing_blank_line_between_cues_is_tolerated(self):
        result = self.transcribe(MISSING_BLANK_LINE_SRT)

        self.assertEqual(result["segments"], 2)
        self.assertIn("First cue", result["srt"])
        self.assertIn("Second cue", result["srt"])
        self.assertNotIn("First cue 2", result["srt"])

    def test_overlapping_cues_are_clamped_monotonically(self):
        result = self.transcribe(OVERLAP_SRT)

        self.assertEqual(result["segments"], 2)
        first_end = result["srt"].split("\n")[1]
        second_block = result["srt"].split("\n\n")[1]
        self.assertIn("00:00:03,000 --> 00:00:04,000", second_block)  # start clamped to 3 s
        self.assertIn("-->", first_end)

    def test_zero_and_negative_duration_cues_are_dropped(self):
        result = subtitles.clean_srt(
            "1\n00:00:01,000 --> 00:00:01,000\nsame\n\n"
            "2\n00:00:02,000 --> 00:00:01,000\nbackwards\n\n"
            "3\n00:00:03,000 --> 00:00:04,000\nkept\n"
        )

        self.assertEqual(result["segments"], 1)
        self.assertIn("kept", result["srt"])
        self.assertNotIn("same", result["srt"])
        self.assertNotIn("backwards", result["srt"])

    def test_empty_response_cleans_to_an_empty_transcript(self):
        result = self.transcribe("   \r\n\r\n")

        self.assertEqual(result["srt"], "")
        self.assertEqual(result["segments"], 0)
        self.assertEqual(result["chars"], 0)

    def test_long_cue_is_split_proportionally_to_word_count(self):
        result = self.transcribe(LONG_CUE_SRT)

        self.assertGreater(result["segments"], 1)
        blocks = [block for block in result["srt"].strip().split("\n\n") if block]
        self.assertEqual(len(blocks), result["segments"])
        first_line = blocks[0].split("\n")[1]
        self.assertTrue(first_line.startswith("00:00:00,000 --> "))
        last_line = blocks[-1].split("\n")[1]
        self.assertTrue(last_line.endswith("00:00:09,000"))
        # Every cue keeps <= MAX_CUE_CHARS of text across at most two lines.
        starts: list[float] = []
        ends: list[float] = []
        for block in blocks:
            lines = block.split("\n")
            text_lines = lines[2:]
            self.assertLessEqual(len(text_lines), subtitles.MAX_LINES)
            self.assertLessEqual(sum(len(line) for line in text_lines),
                                 subtitles.MAX_CUE_CHARS)
            times = lines[1].split(" --> ")
            starts.append(subtitles._parse_timestamp(times[0]))
            ends.append(subtitles._parse_timestamp(times[1]))
        for earlier, later in zip(ends, starts[1:]):
            self.assertGreaterEqual(later, earlier)  # monotonic, no backwards cue

    def test_wrapping_respects_line_and_line_count_budget(self):
        result = self.transcribe(WRAP_SRT)

        text_lines = result["srt"].strip().split("\n")[2:]
        self.assertEqual(len(text_lines), 2)
        self.assertTrue(all(len(line) <= subtitles.MAX_LINE_CHARS for line in text_lines))
        self.assertEqual(" ".join(text_lines), " ".join(WRAP_SRT.split("\n")[2].split()))

    def test_cue_cap(self):
        cues = "".join(
            f"{index}\n"
            f"00:{index // 30:02d}:{(index * 2) % 60:02d},000 --> "
            f"00:{((index * 2 + 1) // 60):02d}:{((index * 2 + 1) % 60):02d},500\n"
            f"cue number {index}\n\n"
            for index in range(1, 251)
        )

        result = subtitles.clean_srt(cues)

        self.assertEqual(result["segments"], subtitles.MAX_CUES)
        self.assertLess(len(result["srt"].split("\n\n")), 251)

    def test_text_char_cap(self):
        cues = "".join(
            f"{index}\n"
            f"00:{index // 30:02d}:{(index * 2) % 60:02d},000 --> "
            f"00:{((index * 2 + 1) // 60):02d}:{((index * 2 + 1) % 60):02d},500\n"
            f"{('word ' * 8).strip()}\n\n"
            for index in range(1, 201)
        )

        result = subtitles.clean_srt(cues)

        self.assertLessEqual(result["chars"], subtitles.MAX_TEXT_CHARS)
        self.assertLess(result["segments"], subtitles.MAX_CUES)

    def test_clean_srt_is_deterministic(self):
        first = subtitles.clean_srt(LONG_CUE_SRT)
        second = subtitles.clean_srt(LONG_CUE_SRT)

        self.assertEqual(first, second)

    def test_transcribe_fills_the_language_hint(self):
        result = self.transcribe(VALID_SRT, language="ar")

        self.assertEqual(result["language"], "ar")


# --------------------------------------------------------------------------- write_srt
class WriteSrtTests(SubtitlesTESTBase):
    def test_writes_into_renders_atomically(self):
        path = subtitles.write_srt(CID, VALID_SRT)

        self.assertEqual(path, (self.media / "renders" / f"{CID}.srt").resolve())
        self.assertTrue(path.is_file())
        self.assertEqual(path.read_text(encoding="utf-8"), VALID_SRT)
        self.assertFalse((self.media / "renders" / f"{CID}.srt.part").exists())

    def test_creates_the_renders_directory(self):
        self.assertFalse((self.media / "renders").exists())

        path = subtitles.write_srt(CID, "1\n00:00:00,000 --> 00:00:01,000\nhi\n")

        self.assertTrue(path.parent.is_dir())

    def test_malformed_ids_are_refused(self):
        for bad in ("", "nope", "../etc/passwd", None, 1234):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    subtitles.write_srt(bad, VALID_SRT)

    def test_non_string_body_is_refused(self):
        with self.assertRaises(ValueError):
            subtitles.write_srt(CID, b"1\n00:00:00,000 --> 00:00:01,000\nhi\n")

    def test_oversized_body_is_refused(self):
        with mock.patch.object(subtitles, "MAX_SRT_BYTES", 8):
            with self.assertRaises(ValueError):
                subtitles.write_srt(CID, "x" * 100)


# --------------------------------------------------------------------------- filter fragment
class SubtitleFilterTests(SubtitlesTESTBase):
    def expected_style(self) -> str:
        return subtitles.FORCE_STYLE

    def test_absolute_path_fragment_shape(self):
        fragment = subtitles.subtitles_filter("/media/renders/clip.srt")

        self.assertEqual(
            fragment,
            "subtitles='/media/renders/clip.srt':"
            f"force_style='{self.expected_style()}'",
        )
        self.assertIn("FontName=DejaVu Sans", fragment)
        self.assertIn(f"FontSize={subtitles.FONT_SIZE}", fragment)
        self.assertIn(f"MarginV={subtitles.MARGIN_V}", fragment)
        self.assertIn("Alignment=2", fragment)

    def test_relative_name_is_resolved_under_media(self):
        expected = (self.media / "renders" / "clip.srt").as_posix().replace(":", "\\:")

        fragment = subtitles.subtitles_filter("renders/clip.srt")

        self.assertEqual(fragment, f"subtitles='{expected}':force_style='{self.expected_style()}'")

    def test_colon_in_a_path_is_escaped_for_the_option_parser(self):
        fragment = subtitles.subtitles_filter("/media/renders/a:b.srt")

        self.assertIn("subtitles='/media/renders/a\\:b.srt'", fragment)

    def test_backslashes_are_normalised_to_forward_slashes(self):
        fragment = subtitles.subtitles_filter("/media/renders\\clip.srt")

        self.assertIn("subtitles='/media/renders/clip.srt'", fragment)
        self.assertNotIn("\\\\", fragment.split("force_style")[0])

    def test_apostrophe_and_control_characters_are_refused(self):
        for bad in ("/media/renders/a'b.srt", "/media/renders/a\nb.srt",
                    "/media/renders/a\x00b.srt"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    subtitles.subtitles_filter(bad)

    def test_empty_or_non_string_is_refused(self):
        for bad in ("", "   ", None, 42):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    subtitles.subtitles_filter(bad)

    def test_traversal_is_refused(self):
        with self.assertRaises(ValueError):
            subtitles.subtitles_filter("../outside.srt")

    def test_fragment_is_filter_complex_safe(self):
        fragment = subtitles.subtitles_filter("/media/renders/clip.srt")

        # One filter, no stray graph separators: it can be appended with ",<fragment>[outv]".
        self.assertTrue(fragment.startswith("subtitles="))
        self.assertNotIn(";", fragment)
        self.assertEqual(fragment.count("'"), 4)


if __name__ == "__main__":
    unittest.main()
