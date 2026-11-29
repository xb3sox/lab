"""R2 public media: SigV4 request shape, all-or-nothing URLs, and the off switch."""
import datetime as dt
import pathlib
import tempfile
import unittest
from unittest import mock

import publicmedia

ENV = {"R2_ACCOUNT_ID": "acct", "R2_ACCESS_KEY_ID": "AKID", "R2_SECRET_ACCESS_KEY": "secret",
       "R2_BUCKET": "social", "R2_PUBLIC_BASE": "https://pub-x.r2.dev/"}


class SignedPut(unittest.TestCase):
    def test_request_shape_and_determinism(self):
        now = dt.datetime(2026, 11, 29, 12, 0, tzinfo=dt.timezone.utc)
        kw = dict(account="acct", access_key="AKID", secret="secret", bucket="social",
                  key="abc/a b.png", body=b"png", content_type="image/png", now=now)
        url, headers = publicmedia.signed_put(**kw)
        self.assertEqual(url, "https://acct.r2.cloudflarestorage.com/social/abc/a%20b.png")
        auth = headers["authorization"]
        self.assertTrue(auth.startswith("AWS4-HMAC-SHA256 Credential=AKID/20261129/auto/s3/aws4_request"))
        self.assertIn("SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date", auth)
        self.assertNotIn("secret", auth)
        self.assertEqual(publicmedia.signed_put(**kw)[1]["authorization"], auth)

    def test_off_until_every_variable_is_set(self):
        with mock.patch.dict("os.environ", {**ENV, "R2_BUCKET": ""}, clear=False):
            self.assertFalse(publicmedia.enabled())
            with self.assertRaises(publicmedia.PublicMediaError):
                publicmedia.upload(pathlib.Path("x.png"))
        with mock.patch.dict("os.environ", ENV, clear=False):
            self.assertTrue(publicmedia.enabled())

    def test_upload_returns_public_content_addressed_url(self):
        class R:
            status_code = 200

        class C:
            def __init__(self):
                self.calls = []

            def put(self, url, content, headers):
                self.calls.append((url, headers))
                return R()
        with tempfile.TemporaryDirectory() as d, mock.patch.dict("os.environ", ENV, clear=False):
            f = pathlib.Path(d) / "cf_1.png"
            f.write_bytes(b"\x89PNG data")
            c = C()
            url = publicmedia.upload(f, client=c)
            self.assertTrue(url.startswith("https://pub-x.r2.dev/"))
            self.assertTrue(url.endswith("/cf_1.png"))
            self.assertEqual(url, publicmedia.upload(f, client=c))   # same bytes -> same key
            self.assertEqual(c.calls[0][1]["content-type"], "image/png")

    def test_http_error_is_a_safe_error(self):
        class R:
            status_code = 403

        class C:
            def put(self, *a, **k):
                return R()
        with tempfile.TemporaryDirectory() as d, mock.patch.dict("os.environ", ENV, clear=False):
            f = pathlib.Path(d) / "a.png"
            f.write_bytes(b"x")
            with self.assertRaisesRegex(publicmedia.PublicMediaError, "HTTP 403"):
                publicmedia.upload(f, client=C())


class Switch(unittest.TestCase):
    def test_needs_the_owner_switch_and_all_vars(self):
        with mock.patch.dict("os.environ", {**ENV, "PUBLISH_MEDIA_VIA": "telegram"}, clear=False):
            self.assertFalse(publicmedia.switched_on())
        with mock.patch.dict("os.environ", {**ENV, "PUBLISH_MEDIA_VIA": "r2"}, clear=False):
            self.assertTrue(publicmedia.switched_on())
        with mock.patch.dict("os.environ", {**ENV, "PUBLISH_MEDIA_VIA": "r2", "R2_BUCKET": ""}, clear=False):
            self.assertFalse(publicmedia.switched_on())

    def test_supported_and_key_of(self):
        self.assertTrue(publicmedia.supported(pathlib.Path("a.PNG")))
        self.assertTrue(publicmedia.supported(pathlib.Path("r.mp4")))
        self.assertFalse(publicmedia.supported(pathlib.Path("bed.flac")))
        with mock.patch.dict("os.environ", ENV, clear=False):
            self.assertEqual(publicmedia.key_of("https://pub-x.r2.dev/abc/a%20b.png"), "abc/a b.png")
            self.assertEqual(publicmedia.key_of("https://other/x.png"), "")

    def test_delete_is_signed(self):
        now = dt.datetime(2026, 11, 29, tzinfo=dt.timezone.utc)
        url, headers = publicmedia.signed_request("DELETE", account="acct", access_key="AKID", secret="s",
                                                  bucket="social", key="k/a.png", now=now)
        self.assertEqual(url, "https://acct.r2.cloudflarestorage.com/social/k/a.png")
        self.assertIn("Signature=", headers["authorization"])
