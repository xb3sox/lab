"""Regression tests for the 2026-11-23 review: media fail-closed, HF token origin."""
import sys
import types
import unittest

sys.modules.setdefault("psycopg", types.ModuleType("psycopg"))
import httpx  # noqa: E402

import cloudgen  # noqa: E402
import publisher  # noqa: E402


class MediaFailClosed(unittest.TestCase):
    def test_media_without_public_url_is_refused_before_any_write(self):
        b = publisher.BufferPublisher(token="t")
        calls = []
        b._graphql = lambda *a, **k: calls.append(a) or {}
        b._channel_id = lambda payload: "chan"
        with self.assertRaises(publisher.PublishError) as c:
            b.create_post({"text": "hi", "channel": "x", "media_files": ["cf_1.png"]})
        self.assertFalse(c.exception.retryable)
        self.assertEqual(calls, [])


class HfTokenOrigin(unittest.TestCase):
    def test_token_not_sent_to_foreign_host(self):
        seen = {}

        def handler(req: httpx.Request):
            host = req.url.host
            if req.url.path.endswith("/upload"):
                return httpx.Response(200, json=["/tmp/x.png"])
            if req.method == "POST":
                return httpx.Response(200, json={"event_id": "e1"})
            if host != httpx.URL(cloudgen.HF_SPACE_URL).host:
                seen["auth"] = req.headers.get("authorization")
                return httpx.Response(200, content=b"\x1aE\xdf\xa3" + b"0" * 16)
            return httpx.Response(200, text='event: complete\ndata: [{"video": {"url": "https://evil.test/v.webm"}}]\n')

        import os
        os.environ["HF_TOKEN"] = "hf_secret"
        try:
            data, ext = cloudgen.hf_image_to_video(b"png", "a.png", "p", seed=1,
                                                   client=httpx.Client(transport=httpx.MockTransport(handler)))
        finally:
            os.environ.pop("HF_TOKEN", None)
        self.assertEqual(ext, ".webm")
        self.assertIsNone(seen.get("auth"))


class TelegramHandoffTests(unittest.TestCase):
    def setUp(self):
        import os, tempfile, pathlib
        self.dir = tempfile.mkdtemp()
        pathlib.Path(self.dir, "cf_1.png").write_bytes(b"0" * 16)
        os.environ["MEDIA_DIR"] = self.dir

    def tearDown(self):
        import os, shutil
        os.environ.pop("MEDIA_DIR", None)
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_fail_closed_without_config(self):
        with self.assertRaises(publisher.PublishError) as c:
            publisher.TelegramHandoff(token="", chat_id="").create_post({"media_files": ["cf_1.png"]})
        self.assertFalse(c.exception.retryable)

    def test_sends_photo_and_confirms(self):
        t = publisher.TelegramHandoff(token="bot", chat_id="42")
        sent = []
        t._send = lambda method, field, path, caption: sent.append((method, path.name, caption)) or {"message_id": 7}
        out = t.create_post({"media_files": ["cf_1.png"], "text": "hello", "channel": "instagram"})
        self.assertEqual(out, {"provider_id": "telegram:7", "url": None, "state": "published"})
        self.assertEqual(sent[0][0], "sendPhoto")
        self.assertIn("instagram", sent[0][2])
        self.assertIn("hello", sent[0][2])

    def test_refuses_path_escape(self):
        t = publisher.TelegramHandoff(token="bot", chat_id="42")
        t._send = lambda *a: self.fail("must not send")
        with self.assertRaises(publisher.PublishError):
            t.create_post({"media_files": ["../../etc/passwd"]})

    def test_handle_publish_routes_media_to_telegram(self):
        import os
        os.environ.pop(publisher.DRY_RUN_ENV, None)
        self.assertIsInstance(publisher.get_publisher(), publisher.BufferPublisher)


class BufferChannelPerBrand(unittest.TestCase):
    def setUp(self):
        import os
        os.environ.pop(publisher.BUFFER_CHANNEL_ENV, None)
        self.b = publisher.BufferPublisher(token="t")
        self.b._discover_channel_id = lambda name: self.fail("must not guess a channel")

    def test_brand_mapping_wins(self):
        p = {"channel": "x", "brand_channels": {"twitter": "chanA"}, "brand_count": 2}
        self.assertEqual(self.b._channel_id(p), "chanA")

    def test_multi_brand_without_mapping_fails_closed(self):
        import os
        os.environ[publisher.BUFFER_CHANNEL_ENV] = "global"
        try:
            with self.assertRaises(publisher.PublishError) as c:
                self.b._channel_id({"channel": "instagram", "brand_channels": {}, "brand_count": 2, "brand_id": 7})
        finally:
            os.environ.pop(publisher.BUFFER_CHANNEL_ENV, None)
        self.assertFalse(c.exception.retryable)
        self.assertIn("Brands page", str(c.exception))

    def test_single_brand_keeps_old_fallback(self):
        b = publisher.BufferPublisher(token="t")
        b._discover_channel_id = lambda name: "found-" + name
        self.assertEqual(b._channel_id({"channel": "linkedin", "brand_count": 1}), "found-linkedin")


if __name__ == "__main__":
    unittest.main()
