import unittest
import pathlib
import tempfile

import httpx

import design


class BuildHtml(unittest.TestCase):
    def test_path_containment_rejects_sibling_with_shared_prefix(self):
        with tempfile.TemporaryDirectory() as parent:
            root = pathlib.Path(parent) / "media"
            sibling = pathlib.Path(parent) / "media-private"
            root.mkdir()
            sibling.mkdir()
            target = sibling / "secret.png"
            target.write_bytes(b"x")
            self.assertFalse(design.is_within(target, root))
            self.assertTrue(design.is_within(root / "image.png", root))

    def test_escapes_text_and_marks_accent(self):
        doc = design.build_html("bold", headline="Hi *<b>you</b>*", body="<script>x</script>")
        self.assertIn("<em>&lt;b&gt;you&lt;/b&gt;</em>", doc)
        self.assertIn("&lt;script&gt;x", doc)
        self.assertEqual(doc.count("<script>"), 1)   # only the fit script, never user text

    def test_fonts_are_embedded_not_fetched(self):
        doc = design.build_html("bold", headline="x")
        self.assertIn("data:font/ttf;base64,", doc)
        self.assertNotIn("googleapis", doc)

    def test_deterministic(self):
        a = design.build_html("bold", "story", headline="x", stats=[["1", "a"]])
        self.assertEqual(design.html_sha256(a), design.html_sha256(design.build_html("bold", "story", headline="x", stats=[["1", "a"]])))
        self.assertIn("width:1080px;height:1920px", a)

    def test_short_headline_keeps_base_size(self):
        self.assertIn("<h1 style='font-size:148px'>", design.build_html("bold", headline="x" * 20))
        self.assertIn("<h1 style='font-size:132px'>",
                      design.build_html("photo", headline="x" * 20, photo=b"\xff\xd8\xff"))
        self.assertIn("<h1 style='font-size:148px'>", design.build_html("bold", headline="*" + "x" * 19 + "*"))

    def test_110_char_headline_gets_smaller_font(self):
        headline = "x" * 110
        doc = design.build_html("bold", "feed", headline=headline)
        self.assertIn("<h1 style='font-size:77px'>", doc)
        self.assertNotIn("<h1 style='font-size:148px'>", doc)

    def test_long_headline_has_floor(self):
        doc = design.build_html("photo", "square", headline="x" * 300, photo=b"\xff\xd8\xff")
        self.assertIn("<h1 style='font-size:64px'>", doc)

    def test_long_body_shrinks_and_wraps_long_words(self):
        doc = design.build_html("bold", headline="x", body="y" * 200)
        self.assertIn("<p style='font-size:", doc)
        self.assertNotIn("<p style='font-size:36px'>", doc)
        self.assertIn("overflow-wrap:break-word", doc)   # words break only when they cannot fit
        self.assertNotIn("overflow-wrap:anywhere", doc)

    def test_fit_output_is_deterministic(self):
        kw = dict(headline="word " * 22, body="z" * 250)
        a = design.build_html("bold", "square", **kw)
        self.assertEqual(design.html_sha256(a), design.html_sha256(design.build_html("bold", "square", **kw)))

    def test_rejects_bad_input(self):
        for kw in ({"template": "nope"}, {"size": "huge"}, {"accent": "red;}body{x"}, {"template": "photo"}):
            args = {"template": "bold", "size": "feed", **kw}
            with self.assertRaises(design.DesignError):
                design.build_html(args.pop("template"), args.pop("size"), headline="x", **args)

    def test_logo_only_accepts_png_data_uri(self):
        ok = design.build_html("bold", headline="x", logo="data:image/png;base64,AAAA")
        self.assertIn("class='logo'", ok)
        bad = design.build_html("bold", headline="x", logo="javascript:alert(1)")
        self.assertNotIn("class='logo'", bad)

    def test_render_requires_png(self):
        ok = httpx.Client(base_url="http://b", transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"\x89PNGx")))
        self.assertTrue(design.render_png(ok, "<p>", "feed").startswith(b"\x89PNG"))
        bad = httpx.Client(base_url="http://b", transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"<html>")))
        with self.assertRaises(design.DesignError):
            design.render_png(bad, "<p>", "feed")


if __name__ == "__main__":
    unittest.main()


class DesignV2(unittest.TestCase):
    """Safe zones, layout families, measured contrast, fit check, carousel PDF."""

    def test_safe_padding_per_size(self):
        self.assertIn("padding:140px 88px 140px 88px", design.build_html("bold", "feed", headline="x"))
        self.assertIn("padding:270px 150px 820px 110px", design.build_html("bold", "reel", headline="x"))

    def test_layout_families_and_rotation(self):
        for t in ("bold", "minimal"):
            design.build_html(t, headline="x")
        for t in ("photo", "split"):
            design.build_html(t, headline="x", photo=b"\xff\xd8\xff")
            with self.assertRaises(design.DesignError):
                design.build_html(t, headline="x")
        self.assertEqual(design.pick_layout("post-1", True), design.pick_layout("post-1", True))
        self.assertIn(design.pick_layout("post-1", True), design.PHOTO_TEMPLATES)
        self.assertIn(design.pick_layout("post-1", False), ("bold", "minimal"))
        seen = {design.pick_layout(f"p{i}", False) for i in range(20)}
        self.assertEqual(seen, {"bold", "minimal"})

    def test_scrim_value_is_clamped_into_css(self):
        doc = design.build_html("photo", headline="x", photo=b"\xff\xd8\xff", scrim=2)
        self.assertIn("--s:0.97", doc)

    def test_contrast_math(self):
        self.assertGreater(design.contrast(design.TEXT_V, 0.0), 15)
        self.assertLess(design.contrast(design.TEXT_V, 0.9), 1.5)

    def test_counter_and_swipe(self):
        doc = design.build_html("bold", headline="x", counter="1/7", swipe=True)
        self.assertIn("<div class='count'>1/7</div>", doc)
        self.assertIn("class='swipe'", doc)

    def test_check_layout_reads_fit_result(self):
        class R:
            status_code = 200
            text = '<html><body style="x" data-hpx="96" data-bpx="32" data-fit="overflow"><p></p></body></html>'

        class C:
            def post(self, *a, **k):
                return R()
        self.assertEqual(design.check_layout(C(), "<p>", "feed"), {"fit": "overflow", "head_px": 96.0, "body_px": 32.0})

        class Broken:
            def post(self, *a, **k):
                raise OSError("down")
        self.assertEqual(design.check_layout(Broken(), "<p>", "feed"), {"fit": "unknown"})

    def test_pdf_requires_pdf_bytes(self):
        class R:
            def __init__(self, ok):
                self.status_code, self.content = 200, (b"%PDF-1.7" if ok else b"nope")

        class C:
            def __init__(self, ok):
                self.ok, self.calls = ok, []

            def post(self, path, json):
                self.calls.append((path, json))
                return R(self.ok)
        c = C(True)
        self.assertTrue(design.pdf_from_pngs(c, [b"\x89PNGa", b"\x89PNGb"], "feed").startswith(b"%PDF"))
        self.assertEqual(c.calls[0][0], "/pdf")
        self.assertEqual(c.calls[0][1]["html"].count("<img "), 2)
        with self.assertRaises(design.DesignError):
            design.pdf_from_pngs(C(False), [b"\x89PNG"], "feed")


class Palette(unittest.TestCase):
    def test_dark_accent_is_lightened_for_text_and_gets_white_button_text(self):
        p = design.palette("#1a3cff")
        self.assertEqual(p["on_a"], "#ffffff")
        self.assertGreaterEqual(design._ratio(design._rgb(p["at"]), design.DARK_BG), 4.5)

    def test_light_accent_keeps_itself_and_dark_button_text(self):
        p = design.palette("#d9ff3f")
        self.assertEqual((p["at"], p["on_a"]), ("#d9ff3f", "#0d0f0e"))

    def test_tokens_and_progress_in_html(self):
        doc = design.build_html("bold", headline="x", accent="#1a3cff", progress=0.5)
        self.assertIn("--on-a:#ffffff", doc)
        self.assertIn("class='prog' style='width:50.0%'", doc)
