"""Unit tests for creator_ui.py's sound lane -- stdlib ``unittest`` only, fully hermetic.

Run from the app directory with::

    python -m unittest test_creator_ui -v

What is faked (and why)
-----------------------
``creator_ui`` imports two things this host does not have, so both are stubbed *before* the
module is imported:

* **psycopg** -- same stub shape as ``test_approval.py`` / ``test_stock.py``, plus the error
  classes ``_read()`` catches (``Error``, ``OperationalError``, ``InterfaceError``);
* **fastapi** / **fastapi.responses** -- a router that records ``(path, function)`` pairs and
  response objects that keep their body/url, so a page function can be called directly. No
  ASGI app, no HTTP, no server.

Then ``creator_ui.query`` is monkeypatched with an in-memory fake that dispatches on SQL shape
and *asserts* on anything unexpected, and ``creator_ui.sfx`` / ``creator_ui.beat`` are replaced
by tiny fakes -- so a page render never touches Openverse, librosa or MEDIA.

``main.py``'s ``POST /creator/sfx/import-form`` is not covered here: importing ``main`` needs
env vars, fastapi, httpx and a live DB. It is proven live instead (see ``docs/OPERATIONS.md``);
this file covers the presentation layer, which is where the escaping and the id-only contract
live.

Covers: the page composes both sections; a cold page performs no network call and no decode;
hostile API data is escaped and never becomes markup or a ``javascript:`` URL; the import form
carries **only** ``{"id": …}``; typed adapter failures become banners instead of 500s; an absent
``sfx``/``beat`` module degrades to "not installed"; the beat result renderer shows metrics,
caps the list at 32 and flags truncation; ``?msg=`` is a closed vocabulary; ``_media_file_url``
refuses traversal for the audio element.
"""

from __future__ import annotations

import sys
import types
import unittest
from unittest import mock


# --------------------------------------------------------------------------- stubs
# These are *completion* stubs, not one-shot ones: under `unittest discover` an earlier test
# module may already have registered a partial psycopg/fastapi stub, so every needed name is
# filled in if it is missing. Both are idempotent, and both only affect modules imported after.
def _ensure_psycopg() -> None:
    """Make `import psycopg` work and guarantee the error classes creator_ui._read() catches."""
    try:
        import psycopg  # noqa: F401
        import psycopg.rows  # noqa: F401
    except ModuleNotFoundError:
        rows_stub = types.ModuleType("psycopg.rows")
        rows_stub.dict_row = lambda cursor: dict  # exported name only, never used
        psycopg_stub = types.ModuleType("psycopg")
        psycopg_stub.rows = rows_stub
        psycopg_stub.connect = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("test_creator_ui: a real connection must never be opened")
        )
        sys.modules.setdefault("psycopg", psycopg_stub)
        sys.modules.setdefault("psycopg.rows", rows_stub)

    module = sys.modules["psycopg"]
    for name in ("Error", "OperationalError", "InterfaceError"):
        if not hasattr(module, name):
            parent = getattr(module, "Error", None) or Exception
            setattr(module, name, type(name, (parent,), {}))


def _ensure_fastapi() -> None:
    """Install the router/response surface creator_ui imports, replacing a thinner stub."""
    module = sys.modules.get("fastapi")
    if module is None:
        try:
            import fastapi as module  # noqa: PLC0415 - only when the package exists
        except ModuleNotFoundError:
            module = types.ModuleType("fastapi")
            sys.modules["fastapi"] = module

    class APIRouter:
        def __init__(self, *args, **kwargs):
            self.routes: list[tuple[str, object]] = []

        def _route(self, path: str):
            def decorator(function):
                self.routes.append((path, function))
                return function

            return decorator

        def get(self, path: str, **kwargs):
            return self._route(path)

        def post(self, path: str, **kwargs):
            return self._route(path)

    class Request:  # only ever used as a type annotation by the module
        pass

    class HTMLResponse:
        def __init__(self, content="", status_code=200, **kwargs):
            self.body = content
            self.status_code = status_code

    class JSONResponse(HTMLResponse):
        pass

    class RedirectResponse:
        def __init__(self, url="", status_code=307, **kwargs):
            self.url = str(url)
            self.status_code = status_code

    module.APIRouter = APIRouter
    module.Request = Request
    responses = types.ModuleType("fastapi.responses")
    responses.HTMLResponse = HTMLResponse
    responses.JSONResponse = JSONResponse
    responses.RedirectResponse = RedirectResponse
    sys.modules["fastapi.responses"] = responses
    module.responses = responses


_ensure_psycopg()
_ensure_fastapi()

import pathlib  # noqa: E402

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import creator_ui  # noqa: E402

WORKSPACE = {"name": "Lab", "currency": "USD", "timezone": "Asia/Riyadh"}
UID = "6b072076-066b-45b6-9695-367a6260c96d"


# --------------------------------------------------------------------------- fakes
class FakeRequest:
    """The only Request surface these pages touch: ``query_params``."""

    def __init__(self, **params):
        self.query_params = {key: str(value) for key, value in params.items()}


class FakeDB:
    """Dispatch on SQL shape; anything else is a test bug, not a page bug."""

    def __init__(self, *, workspace=WORKSPACE, content_rows=None, audio_rows=None,
                 failing=()):
        self.workspace = workspace
        self.content_rows = [] if content_rows is None else content_rows
        self.audio_rows = [] if audio_rows is None else audio_rows
        self.failing = set(failing)
        self.calls: list[str] = []

    def query(self, ws, sql, params=()):
        text = " ".join(str(sql).split()).lower()
        self.calls.append(text)
        for marker in self.failing:
            if marker in text:
                raise RuntimeError("fake database unavailable")
        if text.startswith("select name, currency, timezone from workspace"):
            return [dict(self.workspace)]
        if text.startswith("select id, title, status from content_version"):
            return list(self.content_rows)
        if "from asset" in text and "~*" in text:
            return list(self.audio_rows)
        raise AssertionError(f"FakeDB: unexpected SQL: {text[:120]}")


class FakeSfx:
    """Stand-in for sfx.py: records calls, returns rows or raises on demand."""

    def __init__(self, *, results=None, error=None, describe_error=None):
        self.results = [] if results is None else results
        self.error = error
        self.describe_error = describe_error
        self.search_calls: list[tuple] = []

    def describe(self):
        if self.describe_error is not None:
            raise self.describe_error
        return {
            "configured": True,
            "auth": "anonymous",
            "licences": {"cc0": "cc0", "pdm": "cc0", "by": "cc-by"},
            "download_domains": ["freesound.org", "jamendo.com", "wikimedia.org"],
        }

    def search(self, query, per_page=10):
        self.search_calls.append((query, per_page))
        if self.error is not None:
            raise self.error
        return list(self.results)


class FakeBeat:
    """Stand-in for beat.py: the same two verbs, no decode."""

    def __init__(self, *, grid_result=None, analyze_result=None, error=None):
        self.grid_result = grid_result or {
            "bpm": 120.0, "interval": 0.5, "seconds": 30.0, "offset": 0.0,
            "beats_per_bar": 4, "beat_count": 60,
            "beats": [round(0.5 * i, 4) for i in range(60)],
            "bars": 15, "bar_starts": [round(2.0 * i, 4) for i in range(15)],
            "truncated": False,
        }
        self.analyze_result = analyze_result or {
            "file": "take.wav", "bpm": 143.5547, "beat_count": 3,
            "beats": [0.0, 1.5, 3.0], "duration": 9.9381, "sample_rate": 22050,
            "truncated": False,
        }
        self.error = error
        self.grid_calls: list[tuple] = []
        self.analyze_calls: list[str] = []

    def grid(self, bpm, seconds, offset=0.0):
        self.grid_calls.append((bpm, seconds, offset))
        if self.error is not None:
            raise self.error
        return dict(self.grid_result)

    def analyze(self, name, max_beats=2048):
        self.analyze_calls.append(name)
        if self.error is not None:
            raise self.error
        return dict(self.analyze_result)


def sound_route():
    """The page function creator_ui registered for /creator/sound."""
    for path, function in creator_ui.router.routes:
        if path == "/creator/sound":
            return function
    raise AssertionError("creator_ui did not register /creator/sound")


# --------------------------------------------------------------------------- base case
class _Base(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB(
            audio_rows=[
                {"id": 7, "prompt": "rain bed", "file": "music_ab12.flac",
                 "licence": "lab-owned", "model": "ace-step", "created_at": None},
            ],
        )
        self.sfx = FakeSfx()
        self.beat = FakeBeat()
        self.patchers = [
            mock.patch.object(creator_ui, "query", self.db.query),
            mock.patch.object(creator_ui, "sfx", self.sfx),
            mock.patch.object(creator_ui, "beat", self.beat),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def render(self, **params) -> str:
        response = sound_route()(FakeRequest(**params))
        self.assertEqual(response.status_code, 200)
        return response.body


# =========================================================================== cold page
class ColdPageTests(_Base):
    def test_both_sections_render_and_no_work_is_done(self):
        body = self.render()
        self.assertIn("Sound effects &amp; music beds", body)
        self.assertIn("Beat grid", body)
        self.assertIn('href="/creator/sound"', body)          # nav entry, aria-current set
        self.assertEqual(self.sfx.search_calls, [])           # no network
        self.assertEqual(self.beat.grid_calls, [])            # no grid
        self.assertEqual(self.beat.analyze_calls, [])         # no decode
        self.assertIn("results are fetched live", body)
        self.assertIn("Nothing is stored", body)

    def test_audio_assets_are_offered_to_the_beat_form(self):
        body = self.render()
        self.assertIn('<datalist id="beat-files">', body)
        self.assertIn('value="music_ab12.flac"', body)
        self.assertIn("rain bed", body)

    def test_dead_database_still_renders_200(self):
        self.db.failing = {"from workspace"}
        body = self.render()
        self.assertIn("not connected", body.lower())
        self.assertIn("Beat grid", body)


# =========================================================================== sfx section
class SfxPageTests(_Base):
    def hostile_result(self) -> dict:
        return {
            "provider": "a/b",
            "id": UID,
            "title": '<script>alert(1)</script>',
            "creator": "InspectorJ",
            "licence": "cc-by",
            "licence_url": "https://creativecommons.org/licenses/by/4.0/",
            "url": "https://cdn.freesound.org/previews/401/x.mp3",
            "preview_url": "https://cdn.freesound.org/previews/401/x.mp3",
            "filetype": "mp3",
            "duration_ms": 129426,
            "attribution": "credit",
            "source_page": "javascript:alert(1)",
        }

    def test_search_renders_cards_with_escaped_api_data(self):
        self.sfx.results = [self.hostile_result()]
        body = self.render(q="rain", per_page="2")

        self.assertEqual(self.sfx.search_calls, [("rain", 2)])
        self.assertNotIn("<script>", body)
        self.assertIn("&lt;script&gt;", body)
        self.assertNotIn("javascript:", body)                  # rejected, not linked
        self.assertIn("cc-by", body)                           # licence badge
        self.assertIn("2:09", body)                            # 129426 ms -> m:ss
        self.assertIn('action="/creator/sfx/import-form"', body)
        self.assertIn('<audio controls preload="none"', body)
        self.assertIn('href="/creator/stock"', body)           # nav intact

    def test_import_form_carries_only_the_id(self):
        self.sfx.results = [self.hostile_result()]
        body = self.render(q="rain")
        marker = 'name="result" value="'
        payload_html = body.split(marker, 1)[1].split('"', 1)[0]
        payload = creator_ui.html.unescape(payload_html)
        self.assertEqual(creator_ui.json.loads(payload), {"id": UID})

    def test_per_page_is_bounded(self):
        self.sfx.results = []
        self.render(q="rain", per_page="999")
        self.assertEqual(self.sfx.search_calls[-1], ("rain", 20))
        self.render(q="rain", per_page="-3")
        self.assertEqual(self.sfx.search_calls[-1], ("rain", 10))  # unparseable -> default

    def test_empty_results_state(self):
        body = self.render(q="nothing-matches")
        self.assertIn("No results", body)

    def test_adapter_error_becomes_a_banner_not_a_500(self):
        self.sfx.error = RuntimeError("openverse search failed with HTTP 429")
        body = self.render(q="rain")
        self.assertIn("HTTP 429", body)
        self.assertIn('class="alert alert-destructive"', body)
        self.assertNotIn("Traceback", body)

    def test_missing_module_degrades(self):
        with mock.patch.object(creator_ui, "sfx", None):
            body = self.render(q="rain")
        self.assertIn("sfx module not installed", body)

    def test_status_line_reports_auth_and_licences(self):
        body = self.render()
        self.assertIn("Openverse: anonymous", body)
        self.assertIn("records cc-by, cc0", body)
        self.assertIn("3 allowed CDN host(s)", body)


# =========================================================================== beat section
class BeatPageTests(_Base):
    def test_grid_path_uses_the_query_values(self):
        body = self.render(bpm="120", seconds="30")
        self.assertEqual(self.beat.grid_calls, [("120", "30", 0.0)])
        self.assertIn("interval (s)", body)
        self.assertIn("15", body)                              # bars
        self.assertIn('<ol class="beatlist">', body)
        self.assertEqual(self.beat.analyze_calls, [])

    def test_file_wins_over_bpm(self):
        body = self.render(file="take.wav", bpm="120", seconds="30")
        self.assertEqual(self.beat.analyze_calls, ["take.wav"])
        self.assertEqual(self.beat.grid_calls, [])
        self.assertIn("143.5547", body)
        self.assertIn("22050", body)

    def test_analyze_error_is_a_banner(self):
        self.beat.error = RuntimeError("beat: nope.wav is not a file under MEDIA")
        body = self.render(file="nope.wav")
        self.assertIn("is not a file under MEDIA", body)
        self.assertIn('class="alert alert-destructive"', body)

    def test_missing_module_degrades(self):
        with mock.patch.object(creator_ui, "beat", None):
            body = self.render(bpm="120", seconds="30")
        self.assertIn("beat module not installed", body)

    def test_offset_is_passed_through(self):
        self.render(bpm="100", seconds="10", offset="1.5")
        self.assertEqual(self.beat.grid_calls, [("100", "10", "1.5")])


# =========================================================================== renderers
class RendererTests(unittest.TestCase):
    def test_duration_formatting(self):
        self.assertEqual(creator_ui._sound_seconds(10004), "10s")
        self.assertEqual(creator_ui._sound_seconds(129426), "2:09")
        self.assertEqual(creator_ui._sound_seconds(60000), "1:00")
        for bad in (None, "", -1, 0, True, "10000", 1.5):
            with self.subTest(value=bad):
                self.assertEqual(creator_ui._sound_seconds(bad), "")

    def test_int_param_bounds(self):
        self.assertEqual(creator_ui._int_param("5", 10, 1, 20), 5)
        self.assertEqual(creator_ui._int_param("999", 10, 1, 20), 20)
        self.assertEqual(creator_ui._int_param("0", 10, 1, 20), 1)
        for bad in (None, "", "abc", "-1", "1.5"):
            with self.subTest(raw=bad):
                self.assertEqual(creator_ui._int_param(bad, 7, 1, 20), 7)

    def test_media_file_url_refuses_traversal(self):
        self.assertEqual(creator_ui._media_file_url("clip.mp3"), "/media/clip.mp3")
        for bad in ("../clip.mp3", "a/b.mp3", "a\\b.mp3", "x y.mp3", "", None):
            with self.subTest(value=bad):
                self.assertIsNone(creator_ui._media_file_url(bad))

    def test_beat_result_caps_the_list_and_flags_truncation(self):
        html = creator_ui._beat_result_html({
            "bpm": 300.0, "beat_count": 2048, "interval": 0.2, "bars": 512,
            "bar_starts": [round(0.2 * i, 4) for i in range(2048)], "truncated": True,
        })
        self.assertEqual(html.count("<li>"), 32)
        self.assertIn("Showing the first 32 of 2,048", html)
        self.assertIn("2048-beat cap", html)

    def test_beat_result_never_invents_values(self):
        html = creator_ui._beat_result_html({"bpm": None, "beat_count": 0})
        self.assertIn("bpm", html)
        self.assertNotIn("interval (s)", html)

    def test_flash_vocabulary_is_closed(self):
        self.assertIn("Sound imported", creator_ui._flash(FakeRequest(msg="sfx")))
        self.assertIn("Action failed", creator_ui._flash(
            FakeRequest(msg="error", detail="boom")))
        self.assertIn("boom", creator_ui._flash(FakeRequest(msg="error", detail="boom")))
        self.assertIn("&lt;script&gt;", creator_ui._flash(
            FakeRequest(msg="error", detail="<script>x</script>")))
        self.assertEqual(creator_ui._flash(FakeRequest(msg="<script>")), "")
        self.assertEqual(creator_ui._flash(FakeRequest(msg="not-a-key")), "")


if __name__ == "__main__":
    unittest.main()

