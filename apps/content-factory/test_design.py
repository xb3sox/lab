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
        self.assertNotIn("<script>", doc)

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
        self.assertIn("overflow-wrap:anywhere", doc)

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
