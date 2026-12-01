import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import postiz


class ChannelDiscoveryTests(unittest.TestCase):
    @patch.dict("os.environ", {"POSTIZ_API_KEY": "fixture-key"})
    @patch("postiz.http.client.HTTPConnection")
    def test_lists_only_enabled_channels_and_drops_extra_fields(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        enabled = {"id": "a", "identifier": "linkedin", "name": "Example", "disabled": False}
        response.read.return_value = json.dumps([
            {**enabled, "token": "private-fixture"}, {**enabled, "disabled": True}
        ]).encode()
        self.assertEqual(postiz.list_channels(), [{"id": "a", "service": "linkedin", "name": "Example"}])
        connect.assert_called_once_with("postiz", 5000, timeout=5)
        connect.return_value.request.assert_called_once_with(
            "GET", "/api/public/v1/integrations", body=None, headers={"Authorization": "fixture-key"}
        )
        connect.return_value.close.assert_called_once()

    @patch.dict("os.environ", {"POSTIZ_API_KEY": "fixture-key"})
    @patch("postiz.http.client.HTTPConnection")
    def test_rejects_redirect_without_reading_response(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 302
        with self.assertRaisesRegex(postiz.PostizError, "unavailable"):
            postiz.list_channels()
        response.read.assert_not_called()
        connect.return_value.request.assert_called_once()


class PublishTests(unittest.TestCase):
    @patch.dict("os.environ", {"POSTIZ_API_KEY": "fixture-key"})
    @patch("postiz.http.client.HTTPConnection")
    def test_submits_one_post_to_one_account(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 201
        response.read.return_value = b'[{"postId":"created1","integration":"account1"}]'
        self.assertEqual(postiz.create_post("account1", "linkedin", "Hello", []), "created1")
        args, kwargs = connect.return_value.request.call_args
        self.assertEqual(args, ("POST", "/api/public/v1/posts"))
        body = json.loads(kwargs["body"])
        self.assertEqual(body["type"], "now")
        self.assertEqual(body["posts"], [{
            "integration": {"id": "account1"},
            "settings": {"__type": "linkedin"},
            "value": [{"content": "Hello", "image": []}],
        }])
        connect.return_value.request.assert_called_once()

    @patch.dict("os.environ", {"POSTIZ_API_KEY": "fixture-key"})
    @patch("postiz.http.client.HTTPConnection")
    def test_uncertain_submission_is_never_reissued(self, connect):
        connect.return_value.getresponse.side_effect = TimeoutError("private fixture")
        with self.assertRaisesRegex(postiz.PostizSubmissionUnknown, "Check Postiz"):
            postiz.create_post("account1", "linkedin", "Hello", [])
        connect.return_value.request.assert_called_once()

    @patch.dict("os.environ", {"POSTIZ_API_KEY": "fixture-key"})
    @patch("postiz.http.client.HTTPConnection")
    def test_wrong_integration_in_response_is_unknown(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 201
        response.read.return_value = b'[{"postId":"created1","integration":"other-account"}]'
        with self.assertRaises(postiz.PostizSubmissionUnknown):
            postiz.create_post("account1", "linkedin", "Hello", [])


class StatusTests(unittest.TestCase):
    @patch("postiz._request")
    def test_only_the_requested_post_can_confirm_delivery(self, request):
        accepted = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
        request.return_value = {"posts": [
            {"id": "other", "state": "PUBLISHED"}, {"id": "ours", "state": "QUEUE"},
        ]}
        self.assertEqual(postiz.get_status("ours", accepted), "processing")
        self.assertEqual(postiz.get_status("other", accepted), "published")
        with self.assertRaises(postiz.PostizError):
            postiz.get_status("missing", accepted)
        request.assert_called_with(
            "GET", "posts?startDate=2026-12-01T11%3A00%3A00%2B00%3A00&endDate=2026-12-01T13%3A00%3A00%2B00%3A00"
        )


class MediaTests(unittest.TestCase):
    @patch.dict("os.environ", {"POSTIZ_API_KEY": "fixture-key"})
    def test_upload_streams_multipart_to_the_private_service(self):
        import httpx

        def receive(request):
            self.assertEqual(str(request.url), "http://postiz:5000/api/public/v1/upload")
            self.assertEqual(request.headers["Authorization"], "fixture-key")
            self.assertIn(b'filename="image.png"', request.read())
            self.assertIn(b"approved attachment", request.content)
            return httpx.Response(201, json={"id": "media1", "path": "/uploads/image.png", "status": "ready"})

        with TemporaryDirectory() as folder:
            image = Path(folder) / "image.png"
            image.write_bytes(b"approved attachment")
            client = httpx.Client(transport=httpx.MockTransport(receive))
            with patch("httpx.Client", return_value=client):
                self.assertEqual(postiz.upload_media(image), {"id": "media1", "path": "/uploads/image.png"})
