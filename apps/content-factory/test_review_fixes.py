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


if __name__ == "__main__":
    unittest.main()
