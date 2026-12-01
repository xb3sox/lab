import json
import unittest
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
            "GET", "/api/public/v1/integrations", headers={"Authorization": "fixture-key"}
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
