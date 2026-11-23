"""PostizPublisher: fail closed, integration match, request body, readback. No network."""
import json
import os
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone

sys.modules.setdefault("psycopg", types.ModuleType("psycopg"))
try:
    import publisher
except Exception:  # pragma: no cover - mirror test_publisher's hermetic import if needed
    raise

TOKEN = "pz-test-key-123"


class Fake(publisher.PostizPublisher):
    def __init__(self, responses, **kw):
        super().__init__(token=kw.pop("token", TOKEN), endpoint="http://postiz.test/api/public/v1")
        self.responses, self.calls = list(responses), []

    def _request(self, method, path, *, body=None, content_type="application/json", write=False):
        self._require_token()
        self.calls.append({"method": method, "path": path,
                           "body": json.loads(body) if body and content_type == "application/json" else body,
                           "write": write})
        out = self.responses.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


INTEGRATIONS = [{"id": "i-li", "identifier": "linkedin", "disabled": False},
                {"id": "i-x", "identifier": "x", "disabled": False},
                {"id": "i-off", "identifier": "youtube", "disabled": True}]


class PostizTests(unittest.TestCase):
    def test_fail_closed_without_key(self):
        with self.assertRaises(publisher.PublishError) as c:
            publisher.PostizPublisher(token="").create_post({"text": "hi", "channel": "x"})
        self.assertFalse(c.exception.retryable)
        self.assertIn("POSTIZ_API_KEY", str(c.exception))

    def test_create_schedules_on_matched_integration(self):
        due = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
        a = Fake([INTEGRATIONS, [{"postId": "p-1", "integration": "i-x"}]])
        out = a.create_post({"text": "hello", "channel": "twitter", "due_at": due, "meta": {}})
        self.assertEqual(out, {"provider_id": "p-1", "url": None, "state": "processing"})
        body = a.calls[1]["body"]
        self.assertTrue(a.calls[1]["write"])
        self.assertEqual(body["type"], "schedule")
        self.assertEqual(body["posts"][0]["integration"]["id"], "i-x")
        self.assertEqual(body["posts"][0]["settings"]["__type"], "x")
        self.assertEqual(body["posts"][0]["value"][0]["content"], "hello")

    def test_past_due_posts_now(self):
        a = Fake([INTEGRATIONS, [{"postId": "p-2"}]])
        a.create_post({"text": "t", "channel": "linkedin"})
        self.assertEqual(a.calls[1]["body"]["type"], "now")

    def test_disabled_or_missing_channel_is_terminal(self):
        a = Fake([INTEGRATIONS])
        with self.assertRaises(publisher.PublishError) as c:
            a.create_post({"text": "t", "channel": "youtube"})
        self.assertFalse(c.exception.retryable)
        self.assertEqual(len(a.calls), 1)  # no write attempted

    def test_settings_override_from_meta(self):
        a = Fake([INTEGRATIONS, [{"postId": "p"}]])
        a.create_post({"text": "t", "channel": "x",
                       "meta": {"postiz_settings": {"who_can_reply_post": "following"}}})
        self.assertEqual(a.calls[1]["body"]["posts"][0]["settings"]["who_can_reply_post"], "following")

    def test_missing_id_is_unknown(self):
        a = Fake([INTEGRATIONS, [{}]])
        with self.assertRaises(publisher.PublishError) as c:
            a.create_post({"text": "t", "channel": "x"})
        self.assertTrue(c.exception.unknown)

    def test_readback_maps_states(self):
        for state, want in {"PUBLISHED": "published", "QUEUE": "processing",
                            "ERROR": "failed", "weird": "unknown"}.items():
            a = Fake([{"posts": [{"id": "p-1", "state": state}]}])
            self.assertEqual(a.get_status("p-1"), want)
        self.assertEqual(Fake([{"posts": []}]).get_status("p-9"), "unknown")

    def test_upload_refuses_paths_outside_media(self):
        os.environ["MEDIA_DIR"] = os.path.dirname(__file__)
        try:
            with self.assertRaises(publisher.PublishError):
                Fake([])._upload("../../etc/passwd")
        finally:
            os.environ.pop("MEDIA_DIR", None)

    def test_selection(self):
        os.environ.pop(publisher.DRY_RUN_ENV, None)
        os.environ[publisher.PROVIDER_ENV] = "postiz"
        try:
            self.assertIsInstance(publisher.get_publisher(), publisher.PostizPublisher)
        finally:
            os.environ.pop(publisher.PROVIDER_ENV, None)
        self.assertIsInstance(publisher.get_publisher(), publisher.BufferPublisher)

    def test_scrub_hides_postiz_key(self):
        os.environ["POSTIZ_API_KEY"] = TOKEN
        try:
            self.assertNotIn(TOKEN, str(publisher.PublishError(f"bad {TOKEN}")))
        finally:
            os.environ.pop("POSTIZ_API_KEY", None)


if __name__ == "__main__":
    unittest.main()
