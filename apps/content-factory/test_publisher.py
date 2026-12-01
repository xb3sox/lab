"""Hermetic unit tests for publisher.py (stdlib ``unittest``, no Postgres, no network).

Run from the app directory::

    python -m unittest test_publisher -v

The host python does not have psycopg installed (the app installs it in the container), and these
tests never connect anyway, so a tiny ``psycopg`` stub is registered in ``sys.modules`` before
``db`` is imported. ``db.query`` / ``db.execute`` / ``db.tx`` - and the module-local bindings
publisher created with ``from db import ...`` - are replaced with a scripted fake. The
``urllib.request.urlopen`` used by BufferPublisher is replaced with a guard/fake in every test.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import sys
import types
import unittest
from unittest.mock import call, patch
import urllib.error
import urllib.request
from contextlib import contextmanager
from unittest import mock

# --- hermetic import: db.py imports psycopg, which is not installed on the host python -------
try:  # pragma: no cover - depends on the interpreter, not on the test logic
    import psycopg  # noqa: F401
    from psycopg import rows as _psycopg_rows  # noqa: F401
except ImportError:  # pragma: no cover
    psycopg = types.ModuleType("psycopg")
    psycopg.Connection = object
    psycopg.Cursor = object
    _psycopg_rows = types.ModuleType("psycopg.rows")
    _psycopg_rows.dict_row = object
    psycopg.rows = _psycopg_rows
    sys.modules["psycopg"] = psycopg
    sys.modules["psycopg.rows"] = _psycopg_rows

import db  # noqa: E402  (must come after the psycopg stub)
import jobs  # noqa: E402
import publisher  # noqa: E402

WS = db.WS
PUB_ID = "11111111-1111-4111-8111-111111111111"
CVID = "22222222-2222-4222-8222-222222222222"
APPROVAL_ID = "33333333-3333-4333-8333-333333333333"
TOKEN = "test-token-do-not-log-0123456789"

_UNSET = object()


# --------------------------------------------------------------------------------------------
# Fake DB
# --------------------------------------------------------------------------------------------


class FakeCursor:
    def __init__(self, fake: "FakeDB"):
        self._fake = fake
        self._row = None

    def execute(self, sql, params=()):
        self._fake.tx_statements.append((self._fake.tx_ws, sql, tuple(params)))
        self._row = self._fake.tx_row

    def fetchone(self):
        return self._row


class FakeDB:
    """Scripted stand-in for the three db helpers.

    ``rows`` is consumed by query() in call order; ``tx_row`` is what the single tx cursor's
    fetchone() returns (use ``None`` to simulate another worker winning the claim);
    ``counts`` is consumed by execute().
    """

    def __init__(self, rows=None, tx_row=_UNSET, counts=None):
        self.rows = list(rows or [])
        # What the atomic claim's RETURNING fetchone() yields; None simulates another worker
        # having won the claim.
        self.tx_row = {"id": PUB_ID, "state": "dispatching"} if tx_row is _UNSET else tx_row
        self.counts = list(counts or [])
        self.queries = []      # (ws, sql, params)
        self.executes = []     # (ws, sql, params)
        self.tx_statements = []  # (ws, sql, params) run through tx()
        self.tx_workspaces = []

    def query(self, ws, sql, params=()):
        self.queries.append((ws, sql, tuple(params)))
        return self.rows.pop(0) if self.rows else []

    def execute(self, ws, sql, params=()):
        self.executes.append((ws, sql, tuple(params)))
        return self.counts.pop(0) if self.counts else 1

    @contextmanager
    def tx(self, ws):
        self.tx_workspaces.append(ws)
        self.tx_ws = ws
        yield FakeCursor(self)

    # assertions helpers ---------------------------------------------------------------
    def all_statements(self):
        return self.queries + self.executes + self.tx_statements


class FakePublisher:
    def __init__(self, result=None, error=None, status="processing"):
        self.result = result if result is not None else {
            "provider_id": "provider-1",
            "url": "https://buffer.test/p/1",
            "state": "processing",
        }
        self.error = error
        self.status = status
        self.payloads = []
        self.status_calls = []

    def create_post(self, payload):
        self.payloads.append(payload)
        if self.error is not None:
            raise self.error
        return self.result

    def get_status(self, provider_id):
        self.status_calls.append(provider_id)
        return self.status


def publication_row(**overrides):
    row = {
        "id": PUB_ID,
        "content_version_id": CVID,
        "approval_id": None,
        "channel": "buffer-channel-1",
        "state": "scheduled",
        "due_at": None,
        "provider_id": None,
        "external_url": None,
        "attempts": 0,
        "last_error": None,
        "title": "Post title",
        "script": "Post script body",
        "asset_ids": [7, 9],
        "meta": {},
    }
    row.update(overrides)
    row.setdefault("content_channel", row["channel"])
    row.setdefault("snapshot_sha256", publisher.approval.snapshot_sha256(
        publisher.approval._content_from_row(dict(row, due_at=None))))
    return row


@contextmanager
def env(**values):
    """Temporarily set (or remove, with None) environment variables."""
    saved = {key: os.environ.get(key) for key in values}
    try:
        for key, value in values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class PublisherTestCase(unittest.TestCase):
    """Installs the fake DB and the no-network guard for every test."""

    def setUp(self):
        self.fake_db = FakeDB()
        self._restore_db = install_fake_db(self.fake_db)
        self.addCleanup(self._restore_db)

        self._original_urlopen = urllib.request.urlopen
        self.network_calls = []

        def no_network(request, timeout=None, **kwargs):
            self.network_calls.append(request)
            raise AssertionError("network access attempted in a unit test")

        urllib.request.urlopen = no_network
        self.addCleanup(setattr, urllib.request, "urlopen", self._original_urlopen)

        # Guarantee no ambient credentials / dry-run flag leak into a test.
        saved = {key: os.environ.get(key) for key in (
            publisher.DRY_RUN_ENV, publisher.BUFFER_TOKEN_ENV, publisher.BUFFER_ENDPOINT_ENV,
            publisher.BUFFER_CHANNEL_ENV, publisher.HTTP_TIMEOUT_ENV,
        )}
        for key in saved:
            os.environ.pop(key, None)

        def restore_env():
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

        self.addCleanup(restore_env)

        # A default channel id keeps most tests off the account/channel discovery path;
        # the resolution-order test overrides it explicitly.
        os.environ[publisher.BUFFER_CHANNEL_ENV] = "test-chan"
        self.addCleanup(lambda: os.environ.pop(publisher.BUFFER_CHANNEL_ENV, None))

    def use_adapter(self, adapter):
        original = publisher.get_publisher
        publisher.get_publisher = lambda: adapter
        self.addCleanup(setattr, publisher, "get_publisher", original)

    def install_urlopen(self, response=None, error=None):
        calls = []

        class FakeResponse:
            def __init__(self, body):
                if isinstance(body, bytes):
                    self._body = body
                else:
                    self._body = json.dumps(body).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

            def read(self):
                return self._body

        def fake_urlopen(request, timeout=None, **kwargs):
            calls.append({
                "url": getattr(request, "full_url", ""),
                "body": getattr(request, "data", b""),
                "authorization": request.get_header("Authorization"),
                "timeout": timeout,
            })
            if error is not None:
                raise error
            return FakeResponse(response if response is not None else {"data": {}})

        self.network_calls.clear()
        urllib.request.urlopen = fake_urlopen
        return calls

    def assertNoNetwork(self):
        self.assertEqual(self.network_calls, [], "a unit test attempted network access")

    def assertWorkspaceScoped(self, statements):
        self.assertTrue(statements, "expected at least one statement")
        for ws, sql, params in statements:
            self.assertEqual(ws, WS)
            self.assertIn("workspace_id", sql.lower())
            self.assertIn(WS, params)


def install_fake_db(fake):
    """Patch db.* and publisher's module-local bindings; return a restore callable."""
    originals = []
    for name in ("query", "execute", "tx"):
        originals.append((db, name, getattr(db, name)))
        originals.append((publisher, name, getattr(publisher, name)))
        setattr(db, name, getattr(fake, name))
        setattr(publisher, name, getattr(fake, name))

    def restore():
        for module, name, value in originals:
            setattr(module, name, value)

    return restore


# --------------------------------------------------------------------------------------------
# PublishError
# --------------------------------------------------------------------------------------------


class TestPublishError(unittest.TestCase):
    def test_defaults_are_terminal_and_known(self):
        error = publisher.PublishError("boom")
        self.assertIsInstance(error, Exception)
        self.assertFalse(error.retryable)
        self.assertFalse(error.unknown)
        self.assertEqual(str(error), "boom")

    def test_flags_are_stored(self):
        error = publisher.PublishError("x", retryable=True)
        self.assertTrue(error.retryable)
        self.assertFalse(error.unknown)
        unknown = publisher.PublishError("y", unknown=True)
        self.assertFalse(unknown.retryable)
        self.assertTrue(unknown.unknown)

    def test_message_is_scrubbed_and_single_line(self):
        with env(**{publisher.BUFFER_TOKEN_ENV: TOKEN}):
            error = publisher.PublishError(f"failed with {TOKEN}\nsecond line")
        self.assertNotIn(TOKEN, str(error))
        self.assertIn("***", str(error))
        self.assertNotIn("\n", str(error))

    def test_repr_never_contains_the_message(self):
        error = publisher.PublishError("secret payload text")
        self.assertNotIn("secret payload text", repr(error))


# --------------------------------------------------------------------------------------------
# Adapter selection
# --------------------------------------------------------------------------------------------


class TestAdapterSelection(unittest.TestCase):
    def test_default_is_buffer(self):
        self.assertIsInstance(publisher.get_publisher(), publisher.BufferPublisher)
        self.assertFalse(publisher.dry_run_enabled())

    def test_dry_run_flag_selects_dry_run(self):
        for value in ("1", "true", "TRUE", "yes", "on", " 1 "):
            with self.subTest(value=value), env(**{publisher.DRY_RUN_ENV: value}):
                self.assertTrue(publisher.dry_run_enabled())
                self.assertIsInstance(publisher.get_publisher(), publisher.DryRunPublisher)

    def test_disabled_values_select_buffer(self):
        for value in ("", "0", "false", "no", "off"):
            with self.subTest(value=value), env(**{publisher.DRY_RUN_ENV: value}):
                self.assertFalse(publisher.dry_run_enabled())
                self.assertIsInstance(publisher.get_publisher(), publisher.BufferPublisher)


# --------------------------------------------------------------------------------------------
# DryRunPublisher
# --------------------------------------------------------------------------------------------


class TestDryRunPublisher(PublisherTestCase):
    def test_create_post_stays_processing_with_dryrun_id(self):
        adapter = publisher.DryRunPublisher()
        result = adapter.create_post({"text": "anything"})
        self.assertEqual(result["state"], "processing")
        self.assertIsNone(result["url"])
        self.assertTrue(result["provider_id"].startswith("dryrun:"))
        suffix = result["provider_id"].split(":", 1)[1]
        self.assertEqual(len(suffix), 36)
        self.assertNotEqual(adapter.create_post({})["provider_id"], result["provider_id"])

    def test_status_never_claims_published(self):
        adapter = publisher.DryRunPublisher()
        for _ in range(5):
            self.assertEqual(adapter.get_status("dryrun:whatever"), "processing")

    def test_satisfies_the_publisher_protocol(self):
        self.assertIsInstance(publisher.DryRunPublisher(), publisher.Publisher)
        self.assertIsInstance(publisher.BufferPublisher(token="x"), publisher.Publisher)

    def test_does_not_touch_the_database(self):
        publisher.DryRunPublisher().create_post({"text": "x"})
        self.assertEqual(self.fake_db.all_statements(), [])


# --------------------------------------------------------------------------------------------
# BufferPublisher: fail closed without a token
# --------------------------------------------------------------------------------------------


class TestBufferFailClosed(PublisherTestCase):
    def test_create_post_without_token_fails_closed(self):
        adapter = publisher.BufferPublisher()
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "hello", "channel": "chan-1"})
        self.assertFalse(caught.exception.retryable)
        self.assertFalse(caught.exception.unknown)
        self.assertIn("BUFFER_TOKEN", str(caught.exception))
        self.assertNoNetwork()

    def test_blank_token_fails_closed(self):
        adapter = publisher.BufferPublisher(token="   ")
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.get_status("provider-1")
        self.assertFalse(caught.exception.retryable)
        self.assertNoNetwork()

    def test_token_is_read_from_the_environment(self):
        with env(**{publisher.BUFFER_TOKEN_ENV: TOKEN}):
            adapter = publisher.BufferPublisher()
        self.assertEqual(adapter._token, TOKEN)


# --------------------------------------------------------------------------------------------
# BufferPublisher: GraphQL request building (network seam replaced)
# --------------------------------------------------------------------------------------------


class TestBufferGraphQL(PublisherTestCase):
    def make_adapter(self, response, *, error=None):
        adapter = publisher.BufferPublisher(token=TOKEN)
        calls = []

        def fake_graphql(query_text, variables, *, write):
            calls.append({"query": query_text, "variables": variables, "write": write})
            if error is not None:
                raise error
            return response

        adapter._graphql = fake_graphql
        return adapter, calls

    def test_list_channels_only_reads_organization_and_channels(self):
        adapter = publisher.BufferPublisher(token=TOKEN)
        channels = [{"id": "a", "service": "twitter", "displayName": "Acme"}]
        responses = [
            {"data": {"account": {"organizations": [{"id": "org"}]}}},
            {"data": {"channels": channels}},
        ]
        with patch.dict(os.environ, {"BUFFER_ORGANIZATION_ID": ""}), \
                patch.object(adapter, "_graphql", side_effect=responses) as graphql:
            self.assertEqual(adapter.list_channels(), channels)
        self.assertEqual(graphql.call_args_list, [
            call(publisher.ACCOUNT_ORGANIZATIONS_QUERY, None, write=False),
            call(publisher.CHANNELS_QUERY, {"organizationId": "org"}, write=False),
        ])

    def test_queue_limit_has_actionable_message(self):
        adapter, _ = self.make_adapter({"data": {"createPost": {"__typename": "LimitReachedError"}}})
        with self.assertRaisesRegex(publisher.PublishError, "Check the channel's queue and plan limits") as error:
            adapter.create_post({"text": "fixture"})
        self.assertFalse(error.exception.retryable)
        self.assertFalse(error.exception.unknown)

    def test_invalid_channel_list_has_clear_error(self):
        adapter, _ = self.make_adapter({"data": {"channels": ["invalid"]}})
        with patch.dict(os.environ, {"BUFFER_ORGANIZATION_ID": "org"}):
            with self.assertRaisesRegex(publisher.PublishError, "invalid channel list"):
                adapter.list_channels()

    def test_create_post_processing(self):
        response = {"data": {"createPost": {
            "__typename": "PostActionSuccess",
            "post": {"id": "post-1", "status": "scheduled", "externalLink": None},
        }}}
        adapter, calls = self.make_adapter(response)
        result = adapter.create_post({
            "text": "hello world", "channel": "chan-1", "buffer_channel_id": "chan-1",
            "due_at": None,
        })
        self.assertEqual(result, {"provider_id": "post-1", "url": None, "state": "processing"})
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0]["write"])
        post_input = calls[0]["variables"]["input"]
        self.assertEqual(post_input["channelId"], "chan-1")
        self.assertEqual(post_input["text"], "hello world")
        self.assertEqual(post_input["schedulingType"], "automatic")
        self.assertEqual(post_input["mode"], "shareNow")
        self.assertNotIn("dueAt", post_input)
        self.assertNoNetwork()

    def test_create_post_published(self):
        response = {"data": {"createPost": {
            "__typename": "PostActionSuccess",
            "post": {"id": "post-2", "status": "sent", "externalLink": "https://x.test/p/2"},
        }}}
        adapter, _ = self.make_adapter(response)
        result = adapter.create_post({"text": "t", "channel": "c"})
        self.assertEqual(result["state"], "published")
        self.assertEqual(result["url"], "https://x.test/p/2")

    def test_future_due_at_uses_custom_schedule(self):
        response = {"data": {"createPost": {
            "__typename": "PostActionSuccess",
            "post": {"id": "post-3", "status": "scheduled"},
        }}}
        adapter, calls = self.make_adapter(response)
        adapter.create_post({"text": "t", "channel": "c", "due_at": "2999-01-01T00:00:00+00:00"})
        post_input = calls[0]["variables"]["input"]
        self.assertEqual(post_input["mode"], "customScheduled")
        self.assertTrue(post_input["dueAt"].endswith("Z"))

    def test_past_due_at_uses_share_now(self):
        response = {"data": {"createPost": {
            "__typename": "PostActionSuccess",
            "post": {"id": "post-4", "status": "scheduled"},
        }}}
        adapter, calls = self.make_adapter(response)
        adapter.create_post({"text": "t", "channel": "c", "due_at": "2000-01-01T00:00:00Z"})
        self.assertEqual(calls[0]["variables"]["input"]["mode"], "shareNow")

    def test_bad_due_at_is_refused(self):
        adapter, calls = self.make_adapter({"data": {}})
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t", "channel": "c", "due_at": "not-a-date"})
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(calls, [])

    def test_channel_resolution_order(self):
        response = {"data": {"createPost": {
            "__typename": "PostActionSuccess",
            "post": {"id": "post-5", "status": "scheduled"},
        }}}

        # 1. explicit id in the payload wins over everything
        adapter, calls = self.make_adapter(response)
        adapter.create_post({"text": "t", "channel": "row-channel",
                             "buffer_channel_id": "explicit", "meta": {}})
        self.assertEqual(calls[0]["variables"]["input"]["channelId"], "explicit")

        # 2. meta id
        adapter, calls = self.make_adapter(response)
        adapter.create_post({"text": "t", "channel": "row-channel",
                             "meta": {"buffer_channel_id": "from-meta"}})
        self.assertEqual(calls[0]["variables"]["input"]["channelId"], "from-meta")

        # 3. BUFFER_CHANNEL_ID env
        with env(**{publisher.BUFFER_CHANNEL_ENV: "from-env"}):
            adapter, calls = self.make_adapter(response)
            adapter.create_post({"text": "t", "channel": "row-channel", "meta": {}})
        self.assertEqual(calls[0]["variables"]["input"]["channelId"], "from-env")

        # 4. per-platform env override (only when BUFFER_CHANNEL_ID is unset)
        os.environ.pop(publisher.BUFFER_CHANNEL_ENV, None)
        with env(BUFFER_CHANNEL_LINKEDIN="chan-linkedin"):
            adapter, calls = self.make_adapter(response)
            adapter.create_post({"text": "t", "channel": "linkedin", "meta": {}})
        self.assertEqual(calls[0]["variables"]["input"]["channelId"], "chan-linkedin")

        # 5. no override: discover the channel by Buffer service name (x -> twitter)
        with env(BUFFER_ORGANIZATION_ID="org-1"):
            adapter, calls = self.make_adapter(response)

            def discovery(query_text, variables, *, write):
                calls.append({"query": query_text, "variables": variables, "write": write})
                if "organizations" in query_text:
                    return {"data": {"account": {"organizations": [{"id": "org-1"}]}}}
                if "channels(input" in query_text:
                    return {"data": {"channels": [
                        {"id": "chan-tw", "service": "twitter",
                         "displayName": "tw", "isDisconnected": False},
                        {"id": "chan-li", "service": "linkedin",
                         "displayName": "li", "isDisconnected": True},
                    ]}}
                return response

            adapter._graphql = discovery
            adapter.create_post({"text": "t", "channel": "x", "meta": {}})
        self.assertEqual(calls[-1]["variables"]["input"]["channelId"], "chan-tw")

    def test_missing_channel_for_platform_is_non_retryable(self):
        adapter, _ = self.make_adapter({"data": {}})
        os.environ.pop(publisher.BUFFER_CHANNEL_ENV, None)

        def discovery(query_text, variables, *, write):
            if "organizations" in query_text:
                return {"data": {"account": {"organizations": [{"id": "org-1"}]}}}
            return {"data": {"channels": [{"id": "chan-tw", "service": "twitter",
                                           "displayName": "tw", "isDisconnected": False}]}}

        adapter._graphql = discovery
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t", "channel": "linkedin", "meta": {}})
        self.assertFalse(caught.exception.retryable)
        self.assertIn("twitter", str(caught.exception))

    def test_missing_channel_is_non_retryable(self):
        os.environ.pop(publisher.BUFFER_CHANNEL_ENV, None)
        adapter, calls = self.make_adapter({"data": {}})
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t"})
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(calls, [])

    def test_missing_text_is_non_retryable(self):
        adapter, calls = self.make_adapter({"data": {}})
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "  ", "channel": "c"})
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(calls, [])

    def test_mutation_error_is_terminal(self):
        response = {"data": {"createPost": {
            "__typename": "MutationError", "message": "channel not found",
        }}}
        adapter, _ = self.make_adapter(response)
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t", "channel": "c"})
        self.assertFalse(caught.exception.retryable)
        self.assertFalse(caught.exception.unknown)
        self.assertIn("channel not found", str(caught.exception))

    def test_missing_post_is_unknown(self):
        adapter, _ = self.make_adapter({"data": {"createPost": {"__typename": "MutationError"}}})
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t", "channel": "c"})
        self.assertTrue(caught.exception.unknown)

    def test_missing_provider_id_is_unknown(self):
        response = {"data": {"createPost": {
            "__typename": "PostActionSuccess", "post": {"status": "scheduled"},
        }}}
        adapter, _ = self.make_adapter(response)
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t", "channel": "c"})
        self.assertTrue(caught.exception.unknown)

    def test_failed_post_status_is_terminal(self):
        for status in ("error", "draft"):
            with self.subTest(status=status):
                response = {"data": {"createPost": {
                    "__typename": "PostActionSuccess",
                    "post": {"id": "post-6", "status": status},
                }}}
                adapter, _ = self.make_adapter(response)
                with self.assertRaises(publisher.PublishError) as caught:
                    adapter.create_post({"text": "t", "channel": "c"})
                self.assertFalse(caught.exception.retryable)
                self.assertFalse(caught.exception.unknown)

    def test_unrecognised_post_status_is_unknown(self):
        response = {"data": {"createPost": {
            "__typename": "PostActionSuccess",
            "post": {"id": "post-7", "status": "quantum"},
        }}}
        adapter, _ = self.make_adapter(response)
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t", "channel": "c"})
        self.assertTrue(caught.exception.unknown)

    def test_graphql_errors_are_terminal(self):
        # Exercise the real _graphql parser: a GraphQL-level error means "not executed".
        self.install_urlopen(response={"errors": [{"message": "bad field"}]})
        adapter = publisher.BufferPublisher(token=TOKEN)
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t", "channel": "c"})
        self.assertFalse(caught.exception.retryable)
        self.assertFalse(caught.exception.unknown)
        self.assertIn("bad field", str(caught.exception))

    def test_image_urls_become_assets(self):
        response = {"data": {"createPost": {
            "__typename": "PostActionSuccess",
            "post": {"id": "post-8", "status": "scheduled"},
        }}}
        adapter, calls = self.make_adapter(response)
        adapter.create_post({"text": "t", "channel": "c",
                             "image_urls": ["https://img.test/a.png", ""]})
        self.assertEqual(calls[0]["variables"]["input"]["assets"],
                         [{"image": {"url": "https://img.test/a.png"}}])

    def test_token_never_in_graphql_variables_or_errors(self):
        adapter, calls = self.make_adapter({"errors": [{"message": "denied"}]})
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t", "channel": "c"})
        self.assertNotIn(TOKEN, json.dumps(calls[0]["variables"]))
        self.assertNotIn(TOKEN, str(caught.exception))

    def test_get_status_mapping(self):
        cases = {
            "sent": "published",
            "scheduled": "processing",
            "sending": "processing",
            "error": "failed",
            "draft": "failed",
            "needs_approval": "unknown",
            "quantum": "unknown",
        }
        for buffer_status, expected in cases.items():
            with self.subTest(status=buffer_status):
                adapter, calls = self.make_adapter(
                    {"data": {"post": {"id": "post-1", "status": buffer_status}}}
                )
                self.assertEqual(adapter.get_status("post-1"), expected)
                self.assertFalse(calls[0]["write"])

    def test_get_status_missing_post_is_unknown(self):
        adapter, _ = self.make_adapter({"data": {"post": None}})
        self.assertEqual(adapter.get_status("post-1"), "unknown")

    def test_get_status_unknown_transport_is_unknown(self):
        adapter, _ = self.make_adapter(
            None, error=publisher.PublishError("timeout", unknown=True)
        )
        self.assertEqual(adapter.get_status("post-1"), "unknown")

    def test_get_status_retryable_transport_propagates(self):
        adapter, _ = self.make_adapter(
            None, error=publisher.PublishError("offline", retryable=True)
        )
        with self.assertRaises(publisher.PublishError):
            adapter.get_status("post-1")

    def test_get_status_requires_provider_id(self):
        adapter, _ = self.make_adapter({"data": {}})
        with self.assertRaises(publisher.PublishError):
            adapter.get_status("  ")


# --------------------------------------------------------------------------------------------
# BufferPublisher: real _graphql transport, urlopen replaced (still hermetic)
# --------------------------------------------------------------------------------------------


class TestBufferTransport(PublisherTestCase):
    def test_write_401_is_terminal(self):
        error = urllib.error.HTTPError("https://api.buffer.com", 401, "Unauthorized", {}, None)
        calls = self.install_urlopen(error=error)
        adapter = publisher.BufferPublisher(token=TOKEN)
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t", "channel": "c"})
        self.assertFalse(caught.exception.retryable)
        self.assertFalse(caught.exception.unknown)
        self.assertIn("401", str(caught.exception))
        self.assertEqual(len(calls), 1)

    def test_write_500_is_unknown(self):
        error = urllib.error.HTTPError("https://api.buffer.com", 500, "Server Error", {}, None)
        self.install_urlopen(error=error)
        adapter = publisher.BufferPublisher(token=TOKEN)
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t", "channel": "c"})
        self.assertTrue(caught.exception.unknown)
        self.assertFalse(caught.exception.retryable)

    def test_write_429_is_retryable(self):
        error = urllib.error.HTTPError("https://api.buffer.com", 429, "Too Many", {}, None)
        self.install_urlopen(error=error)
        adapter = publisher.BufferPublisher(token=TOKEN)
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t", "channel": "c"})
        self.assertTrue(caught.exception.retryable)
        self.assertFalse(caught.exception.unknown)

    def test_connection_refused_is_retryable(self):
        self.install_urlopen(error=urllib.error.URLError(ConnectionRefusedError("refused")))
        adapter = publisher.BufferPublisher(token=TOKEN)
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t", "channel": "c"})
        self.assertTrue(caught.exception.retryable)
        self.assertFalse(caught.exception.unknown)

    def test_dns_failure_is_retryable(self):
        self.install_urlopen(error=urllib.error.URLError(socket.gaierror("no dns")))
        adapter = publisher.BufferPublisher(token=TOKEN)
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t", "channel": "c"})
        self.assertTrue(caught.exception.retryable)

    def test_write_timeout_is_unknown(self):
        self.install_urlopen(error=TimeoutError("timed out"))
        adapter = publisher.BufferPublisher(token=TOKEN)
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t", "channel": "c"})
        self.assertTrue(caught.exception.unknown)

    def test_read_500_is_retryable(self):
        error = urllib.error.HTTPError("https://api.buffer.com", 500, "Server Error", {}, None)
        self.install_urlopen(error=error)
        adapter = publisher.BufferPublisher(token=TOKEN)
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.get_status("post-1")
        self.assertTrue(caught.exception.retryable)

    def test_write_non_json_is_unknown(self):
        self.install_urlopen(response=b"<html>gateway</html>")
        adapter = publisher.BufferPublisher(token=TOKEN)
        with self.assertRaises(publisher.PublishError) as caught:
            adapter.create_post({"text": "t", "channel": "c"})
        self.assertTrue(caught.exception.unknown)

    def test_read_non_json_is_unknown_status(self):
        self.install_urlopen(response=b"<html>gateway</html>")
        adapter = publisher.BufferPublisher(token=TOKEN)
        self.assertEqual(adapter.get_status("post-1"), "unknown")

    def test_request_shape_and_token_placement(self):
        calls = self.install_urlopen(response={"data": {"post": {"id": "post-1", "status": "sent"}}})
        with env(**{publisher.BUFFER_TOKEN_ENV: TOKEN}):
            adapter = publisher.BufferPublisher()
            self.assertEqual(adapter.get_status("post-1"), "published")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["url"], "https://api.buffer.com")
        self.assertEqual(calls[0]["authorization"], f"Bearer {TOKEN}")
        self.assertNotIn(TOKEN.encode(), calls[0]["body"])
        self.assertEqual(calls[0]["timeout"], publisher.HTTP_TIMEOUT_S)

    def test_endpoint_override(self):
        calls = self.install_urlopen(response={"data": {"post": {"id": "post-1", "status": "sent"}}})
        with env(**{publisher.BUFFER_ENDPOINT_ENV: "https://proxy.test/graphql"}):
            adapter = publisher.BufferPublisher(token=TOKEN)
            adapter.get_status("post-1")
        self.assertEqual(calls[0]["url"], "https://proxy.test/graphql")


# --------------------------------------------------------------------------------------------
# handle_publish state machine
# --------------------------------------------------------------------------------------------


class TestHandlePublish(PublisherTestCase):
    def setUp(self):
        super().setUp()
        self.valid_approval = self.enterContext(patch.object(publisher.approval, "is_valid", return_value=True))

    def load_row(self, row):
        self.fake_db.rows = [[row]]

    def test_queued_post_with_expired_approval_never_reaches_adapter(self):
        row = publication_row(approval_id=PUB_ID)
        self.load_row(row)
        self.valid_approval.return_value = False
        adapter = FakePublisher()
        self.use_adapter(adapter)
        with self.assertRaisesRegex(publisher.PublishError, "Review it again") as caught:
            publisher.handle_publish({"publication_id": PUB_ID})
        self.valid_approval.assert_called_once_with(PUB_ID, expected_snapshot=row["snapshot_sha256"])
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(adapter.payloads, [])
        self.assertNoNetwork()

    def test_ordinary_send_rejects_stale_loaded_payload_even_when_current_approval_is_valid(self):
        row = publication_row()
        row["script"] = "An earlier unapproved version loaded by the worker."
        self.load_row(row)
        with patch.object(publisher, "get_publisher") as get_publisher:
            with self.assertRaisesRegex(publisher.PublishError, "approval is no longer valid"):
                publisher.handle_publish({"publication_id": PUB_ID})
        self.valid_approval.assert_called_once()
        get_publisher.assert_not_called()

    def test_selftest_publication_rejects_live_adapter_after_mode_change(self):
        self.load_row(publication_row(meta={publisher.SELFTEST_DRY_RUN_ONLY: True}))
        with mock.patch.object(publisher, "_adapter_payload") as prepare, \
                self.assertRaises(publisher.PublishError) as caught:
            publisher.handle_publish({"publication_id": PUB_ID})
        prepare.assert_not_called()
        self.assertFalse(caught.exception.retryable)
        self.assertIn("require the dry-run adapter", str(caught.exception))
        self.assertNoNetwork()

    def test_payload_validation(self):
        for payload in (None, {}, {"publication_id": "  "}, {"publication_id": []}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                publisher.handle_publish(payload)
        self.assertEqual(self.fake_db.queries, [])

    def test_missing_publication_raises_terminal(self):
        self.fake_db.rows = [[]]
        adapter = FakePublisher()
        self.use_adapter(adapter)
        with self.assertRaises(publisher.PublishError) as caught:
            publisher.handle_publish({"publication_id": PUB_ID})
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(self.fake_db.tx_workspaces, [])
        self.assertEqual(adapter.payloads, [])
        self.assertNoNetwork()

    def test_happy_path_processing(self):
        self.load_row(publication_row())
        adapter = FakePublisher(result={"provider_id": "provider-1", "url": None,
                                        "state": "processing"})
        self.use_adapter(adapter)
        result = publisher.handle_publish({"publication_id": PUB_ID})

        self.assertEqual(result, {"publication_id": PUB_ID, "state": "processing",
                                  "provider_id": "provider-1"})
        self.assertWorkspaceScoped(self.fake_db.queries)
        self.assertWorkspaceScoped(self.fake_db.tx_statements)
        self.assertIn(PUB_ID, self.fake_db.queries[0][2])
        self.assertEqual(self.fake_db.tx_workspaces, [WS])
        self.assertIn("dispatching", self.fake_db.tx_statements[0][1])
        self.assertIn("state = 'failed' AND last_error LIKE", self.fake_db.tx_statements[0][1])

        self.assertEqual(len(self.fake_db.executes), 1)
        ws, sql, params = self.fake_db.executes[0]
        self.assertIn("UPDATE publication", sql)
        self.assertEqual(ws, WS)
        self.assertEqual(params[0], "processing")
        self.assertEqual(params[1], "provider-1")
        self.assertIsNone(params[2])
        self.assertIs(params[3], False)
        self.assertEqual(params[4], WS)
        self.assertEqual(params[5], PUB_ID)

        self.assertEqual(len(adapter.payloads), 1)
        sent = adapter.payloads[0]
        self.assertEqual(sent["publication_id"], PUB_ID)
        self.assertEqual(sent["content_version_id"], CVID)
        self.assertEqual(sent["channel"], "buffer-channel-1")
        self.assertEqual(sent["title"], "Post title")
        self.assertEqual(sent["script"], "Post script body")
        self.assertEqual(sent["text"], "Post script body")
        self.assertEqual(sent["asset_ids"], [7, 9])
        self.assertIsNone(sent["due_at"])
        self.assertNotIn("token", sent)
        self.assertNotIn(TOKEN, json.dumps(sent))
        self.assertNoNetwork()

    def test_happy_path_published_becomes_confirmed(self):
        self.load_row(publication_row())
        adapter = FakePublisher(result={
            "provider_id": "provider-9", "url": "https://x.test/p/9", "state": "published",
        })
        self.use_adapter(adapter)
        result = publisher.handle_publish({"publication_id": PUB_ID})
        self.assertEqual(result["state"], "confirmed")
        params = self.fake_db.executes[0][2]
        self.assertEqual(params[0], "confirmed")
        self.assertEqual(params[1], "provider-9")
        self.assertEqual(params[2], "https://x.test/p/9")
        self.assertIs(params[3], True)

    def test_dry_run_adapter_end_to_end_processing(self):
        self.load_row(publication_row())
        with env(**{publisher.DRY_RUN_ENV: "1"}):
            result = publisher.handle_publish({"publication_id": PUB_ID})
        self.assertEqual(result["state"], "processing")
        params = self.fake_db.executes[0][2]
        self.assertTrue(params[1].startswith("dryrun:"))
        self.assertNoNetwork()

    def test_retryable_failure_marks_failed_and_reraises(self):
        self.load_row(publication_row())
        error = publisher.PublishError("rate limited", retryable=True)
        self.use_adapter(FakePublisher(error=error))
        with self.assertRaises(publisher.PublishError) as caught:
            publisher.handle_publish({"publication_id": PUB_ID})
        self.assertIs(caught.exception, error)
        params = self.fake_db.executes[0][2]
        self.assertEqual(params[0], publisher.RETRYABLE_PREFIX + "PublishError: rate limited")
        self.assertEqual(params[1:], (False, WS, PUB_ID))

    def test_owner_retry_rechecks_approval_before_sending(self):
        row = publication_row()
        self.load_row(row)
        adapter = FakePublisher()
        self.use_adapter(adapter)
        with patch.object(publisher.approval, "is_valid", return_value=False) as valid:
            with self.assertRaisesRegex(publisher.PublishError, "approval is no longer valid"):
                publisher.handle_publish({"publication_id": PUB_ID, "owner_retry": True})
        valid.assert_called_once_with("", expected_snapshot=row["snapshot_sha256"])
        self.assertEqual(adapter.payloads, [])
        self.assertNoNetwork()

    def test_owner_retry_after_rate_limit_never_schedules_another_attempt(self):
        row = publication_row(content_channel="buffer-channel-1")
        row["snapshot_sha256"] = publisher.approval.snapshot_sha256(publisher.approval._content_from_row(row))
        self.load_row(row)
        adapter = publisher.BufferPublisher()
        self.use_adapter(adapter)
        with patch.object(publisher.approval, "is_valid", return_value=True), \
                patch.object(adapter, "create_post", side_effect=publisher.PublishError("rate limited", retryable=True)) as send:
            with self.assertRaisesRegex(publisher.PublishError, "rate limited") as caught:
                publisher.handle_publish({"publication_id": PUB_ID, "owner_retry": True})
        send.assert_called_once()
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(self.fake_db.executes[0][2], ("PublishError: rate limited", False, WS, PUB_ID))

    def test_owner_retry_rejects_telegram_fallback_when_media_urls_are_unavailable(self):
        self.load_row(publication_row())
        adapter = publisher.BufferPublisher()
        self.use_adapter(adapter)
        with patch.object(publisher, "_adapter_payload", return_value={"media_files": ["image.png"]}), \
                patch.object(publisher, "dry_run_enabled", return_value=False), \
                patch.object(publisher, "_public_urls", return_value=[]), \
                patch.object(publisher.TelegramHandoff, "create_post") as telegram_send, \
                patch.object(adapter, "create_post") as buffer_send:
            with self.assertRaisesRegex(publisher.PublishError, "Buffer publishing route changed"):
                publisher.handle_publish({"publication_id": PUB_ID, "owner_retry": True})
        telegram_send.assert_not_called()
        buffer_send.assert_not_called()
        self.assertEqual(self.fake_db.executes[0][2][1:], (False, WS, PUB_ID))

    def test_approved_postiz_destination_uses_only_postiz(self):
        self.load_row(publication_row(channel="linkedin", asset_ids=[], postiz_channels={"linkedin": "account1"}))
        buffer = FakePublisher()
        self.use_adapter(buffer)
        account = {"id": "account1", "service": "linkedin-page"}
        with patch.object(publisher.postiz, "list_channels", return_value=[account]), \
                patch.object(publisher.postiz, "create_post", return_value="post1") as send:
            result = publisher.handle_publish({"publication_id": PUB_ID})
        send.assert_called_once_with("account1", "linkedin-page", "Post script body", [])
        self.assertEqual(result["state"], "processing")
        self.assertEqual(result["provider_id"], "postiz:post1")
        self.assertEqual(buffer.payloads, [])

    def test_postiz_dry_run_and_duplicate_claim_cannot_submit(self):
        row = publication_row(channel="linkedin", asset_ids=[], postiz_channels={"linkedin": "account1"})
        self.load_row(row)
        self.use_adapter(publisher.DryRunPublisher())
        with patch.object(publisher.postiz, "list_channels") as discover, \
                patch.object(publisher.postiz, "create_post") as send:
            result = publisher.handle_publish({"publication_id": PUB_ID})
            self.assertTrue(result["provider_id"].startswith("dryrun:"))
            self.load_row(row)
            self.use_adapter(FakePublisher())
            with patch.object(publisher, "_claim", return_value=None):
                self.assertIsNone(publisher.handle_publish({"publication_id": PUB_ID}))
        discover.assert_not_called()
        send.assert_not_called()

    def test_postiz_uses_only_approved_local_media(self):
        self.load_row(publication_row(channel="linkedin", asset_ids=[7], media_files=["approved.png"],
                                      postiz_channels={"linkedin": "account1"}))
        buffer = FakePublisher()
        self.use_adapter(buffer)
        account = {"id": "account1", "service": "linkedin"}
        uploaded = {"id": "media1", "path": "/uploads/approved.png"}
        from pathlib import Path
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as folder, env(MEDIA_DIR=folder):
            path = Path(folder).resolve() / "approved.png"
            path.write_bytes(b"attachment")
            with patch.object(publisher.postiz, "list_channels", return_value=[account]), \
                    patch.object(publisher.postiz, "upload_media", return_value=uploaded) as upload, \
                    patch.object(publisher.postiz, "create_post", return_value="post1") as send:
                result = publisher.handle_publish({"publication_id": PUB_ID})
            upload.assert_called_once_with(path)
        send.assert_called_once_with("account1", "linkedin", "Post script body", [uploaded])
        self.assertEqual(result["state"], "processing")
        self.assertEqual(buffer.payloads, [])

    def test_missing_postiz_attachment_blocks_submission(self):
        self.load_row(publication_row(channel="linkedin", asset_ids=[7], media_files=[],
                                      postiz_channels={"linkedin": "account1"}))
        self.use_adapter(FakePublisher())
        with patch.object(publisher.postiz, "create_post") as send, \
                self.assertRaisesRegex(publisher.PublishError, "approved attachment is unavailable"):
            publisher.handle_publish({"publication_id": PUB_ID})
        send.assert_not_called()

    def test_postiz_timeout_is_unknown_without_buffer_fallback(self):
        self.load_row(publication_row(channel="linkedin", asset_ids=[], postiz_channels={"linkedin": "account1"}))
        buffer = FakePublisher()
        self.use_adapter(buffer)
        account = {"id": "account1", "service": "linkedin"}
        with patch.object(publisher.postiz, "list_channels", return_value=[account]), \
                patch.object(publisher.postiz, "create_post", side_effect=publisher.postiz.PostizSubmissionUnknown("Check Postiz")) as send:
            result = publisher.handle_publish({"publication_id": PUB_ID})
        send.assert_called_once()
        self.assertEqual(result["state"], "unknown")
        self.assertEqual(buffer.payloads, [])

    def test_terminal_failure_marks_failed_and_reraises(self):
        self.load_row(publication_row())
        self.use_adapter(FakePublisher(error=publisher.PublishError("bad key", retryable=False)))
        with self.assertRaises(publisher.PublishError):
            publisher.handle_publish({"publication_id": PUB_ID})
        params = self.fake_db.executes[0][2]
        self.assertFalse(params[0].startswith(publisher.RETRYABLE_PREFIX))
        self.assertIn("bad key", params[0])

    def test_unknown_outcome_is_stored_and_not_reraised(self):
        self.load_row(publication_row())
        self.use_adapter(FakePublisher(error=publisher.PublishError("timeout", unknown=True)))
        result = publisher.handle_publish({"publication_id": PUB_ID})
        self.assertEqual(result["state"], "unknown")
        params = self.fake_db.executes[0][2]
        self.assertIn("state = 'unknown'", self.fake_db.executes[0][1])
        self.assertIn("timeout", params[0])

    def test_unexpected_adapter_exception_is_unknown_and_not_reraised(self):
        self.load_row(publication_row())
        self.use_adapter(FakePublisher(error=RuntimeError("bug in adapter")))
        result = publisher.handle_publish({"publication_id": PUB_ID})
        self.assertEqual(result["state"], "unknown")
        self.assertIn("RuntimeError", self.fake_db.executes[0][2][0])
        self.assertNotIn("bug in adapter", self.fake_db.executes[0][2][0])

    def test_adapter_result_with_unknown_state_is_stored_unknown(self):
        self.load_row(publication_row())
        self.use_adapter(FakePublisher(result={"provider_id": "p", "url": None, "state": "maybe"}))
        result = publisher.handle_publish({"publication_id": PUB_ID})
        self.assertEqual(result["state"], "unknown")

    def test_adapter_result_without_provider_id_is_stored_unknown(self):
        self.load_row(publication_row())
        self.use_adapter(FakePublisher(result={"provider_id": "", "state": "processing"}))
        result = publisher.handle_publish({"publication_id": PUB_ID})
        self.assertEqual(result["state"], "unknown")

    def test_already_confirmed_is_a_noop(self):
        row = publication_row(state="confirmed", provider_id="provider-1")
        self.load_row(row)
        adapter = FakePublisher()
        self.use_adapter(adapter)
        result = publisher.handle_publish({"publication_id": PUB_ID})
        self.assertEqual(result["state"], "confirmed")
        self.assertEqual(adapter.payloads, [])
        self.assertEqual(self.fake_db.tx_workspaces, [])
        self.assertEqual(self.fake_db.executes, [])

    def test_in_flight_is_a_noop(self):
        for state in ("dispatching", "processing"):
            with self.subTest(state=state):
                self.fake_db = FakeDB(rows=[[publication_row(state=state)]])
                self._restore_db()
                self._restore_db = install_fake_db(self.fake_db)
                adapter = FakePublisher()
                self.use_adapter(adapter)
                result = publisher.handle_publish({"publication_id": PUB_ID})
                self.assertEqual(result["state"], state)
                self.assertEqual(adapter.payloads, [])
                self.assertEqual(self.fake_db.tx_workspaces, [])

    def test_unknown_state_refuses_to_retry(self):
        self.load_row(publication_row(state="unknown", last_error="earlier timeout"))
        adapter = FakePublisher()
        self.use_adapter(adapter)
        with self.assertRaises(publisher.PublishError) as caught:
            publisher.handle_publish({"publication_id": PUB_ID})
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(self.fake_db.tx_workspaces, [])
        self.assertEqual(adapter.payloads, [])

    def test_retryable_failed_state_can_be_dispatched_again(self):
        row = publication_row(
            state="failed",
            last_error=publisher.RETRYABLE_PREFIX + "PublishError: rate limited",
        )
        self.load_row(row)
        adapter = FakePublisher()
        self.use_adapter(adapter)
        result = publisher.handle_publish({"publication_id": PUB_ID})
        self.assertEqual(result["state"], "processing")
        self.assertEqual(len(self.fake_db.tx_workspaces), 1)

    def test_terminal_failed_state_is_not_retried(self):
        self.load_row(publication_row(state="failed", last_error="PublishError: bad key"))
        adapter = FakePublisher()
        self.use_adapter(adapter)
        with self.assertRaises(publisher.PublishError):
            publisher.handle_publish({"publication_id": PUB_ID})
        self.assertEqual(self.fake_db.tx_workspaces, [])
        self.assertEqual(adapter.payloads, [])

    def test_junk_state_is_not_publishable(self):
        self.load_row(publication_row(state="archived"))
        adapter = FakePublisher()
        self.use_adapter(adapter)
        with self.assertRaises(publisher.PublishError):
            publisher.handle_publish({"publication_id": PUB_ID})
        self.assertEqual(self.fake_db.tx_workspaces, [])
        self.assertEqual(adapter.payloads, [])

    def test_claim_race_is_skipped(self):
        self.fake_db = FakeDB(rows=[[publication_row()]], tx_row=None)
        self._restore_db()
        self._restore_db = install_fake_db(self.fake_db)
        adapter = FakePublisher()
        self.use_adapter(adapter)
        result = publisher.handle_publish({"publication_id": PUB_ID})
        self.assertIsNone(result)
        self.assertEqual(adapter.payloads, [])
        self.assertEqual(self.fake_db.executes, [])

    def test_error_text_is_scrubbed_and_truncated(self):
        row = publication_row()
        self.load_row(row)
        with env(**{publisher.BUFFER_TOKEN_ENV: TOKEN}):
            self.use_adapter(FakePublisher(error=publisher.PublishError(
                f"rejected {TOKEN} " + "x" * 2000, retryable=True,
            )))
            with self.assertRaises(publisher.PublishError):
                publisher.handle_publish({"publication_id": PUB_ID})
        stored = self.fake_db.executes[0][2][0]
        self.assertNotIn(TOKEN, stored)
        self.assertIn("***", stored)
        self.assertLessEqual(len(stored), len(publisher.RETRYABLE_PREFIX) + publisher.ERROR_CHARS)

    def test_logs_never_contain_token_or_payload(self):
        self.load_row(publication_row(script="TOP-SECRET-SCRIPT"))
        records = []

        class Collector(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        collector = Collector()
        publisher.log.addHandler(collector)
        self.addCleanup(publisher.log.removeHandler, collector)
        with env(**{publisher.BUFFER_TOKEN_ENV: TOKEN}):
            self.use_adapter(FakePublisher(error=publisher.PublishError(
                f"denied {TOKEN}", retryable=True,
            )))
            with self.assertRaises(publisher.PublishError):
                publisher.handle_publish({"publication_id": PUB_ID})

        text = "\n".join(records)
        self.assertIn(PUB_ID, text)           # ids are fine
        self.assertNotIn(TOKEN, text)
        self.assertNotIn("TOP-SECRET-SCRIPT", text)

    def test_datetime_due_at_is_normalised_for_the_adapter(self):
        from datetime import datetime, timezone
        due = datetime(2030, 5, 4, 3, 2, 1, tzinfo=timezone.utc)
        self.load_row(publication_row(due_at=due, meta={"due_at": "2030-05-03T03:02:01+00:00"}))
        adapter = FakePublisher()
        self.use_adapter(adapter)
        publisher.handle_publish({"publication_id": PUB_ID})
        self.assertEqual(adapter.payloads[0]["due_at"], due.isoformat())

    def test_registered_as_the_real_publish_handler(self):
        self.assertIs(jobs._handler("publish"), publisher.handle_publish)
        jobs.register("publish", publisher.handle_publish)
        self.assertIs(jobs._handler("publish"), publisher.handle_publish)


# --------------------------------------------------------------------------------------------
# published_transition (readback)
# --------------------------------------------------------------------------------------------


class TestPublishedTransition(PublisherTestCase):
    def lookup(self, row):
        self.fake_db.rows = [[row]]

    def test_processing_to_published_confirms(self):
        self.lookup(publication_row(state="processing", provider_id="provider-1"))
        outcome = publisher.published_transition("provider-1", "published")
        self.assertEqual(outcome, {"publication_id": PUB_ID, "provider_id": "provider-1",
                                   "previous_state": "processing", "state": "confirmed"})
        self.assertWorkspaceScoped(self.fake_db.queries)
        ws, sql, params = self.fake_db.executes[0]
        self.assertIn("state = 'confirmed'", sql)
        self.assertIn("confirmed_at = now()", sql)
        self.assertEqual(params[0], None)
        self.assertEqual(params[1], WS)
        self.assertEqual(params[2], PUB_ID)

    def test_processing_to_published_keeps_supplied_url(self):
        self.lookup(publication_row(state="processing", provider_id="provider-1"))
        publisher.published_transition("provider-1", "sent", external_url="https://x.test/p/1")
        self.assertEqual(self.fake_db.executes[0][2][0], "https://x.test/p/1")

    def test_processing_to_failed(self):
        self.lookup(publication_row(state="processing", provider_id="provider-1"))
        outcome = publisher.published_transition("provider-1", "failed")
        self.assertEqual(outcome["state"], "failed")
        self.assertIn("state = 'failed'", self.fake_db.executes[0][1])

    def test_processing_again_is_a_noop(self):
        self.lookup(publication_row(state="processing", provider_id="provider-1"))
        outcome = publisher.published_transition("provider-1", "processing")
        self.assertEqual(outcome["state"], "processing")
        self.assertEqual(self.fake_db.executes, [])

    def test_confirmed_readback_is_idempotent(self):
        self.lookup(publication_row(state="confirmed", provider_id="provider-1"))
        outcome = publisher.published_transition("provider-1", "published")
        self.assertEqual(outcome["state"], "confirmed")
        self.assertEqual(self.fake_db.executes, [])

    def test_failed_readback_is_idempotent(self):
        self.lookup(publication_row(state="failed", provider_id="provider-1"))
        outcome = publisher.published_transition("provider-1", "failed")
        self.assertEqual(outcome["state"], "failed")
        self.assertEqual(self.fake_db.executes, [])

    def test_conflicting_readback_becomes_unknown(self):
        cases = [
            ("failed", "published"),
            ("scheduled", "published"),
            ("unknown", "published"),
            ("dispatching", "failed"),
        ]
        for previous, new_state in cases:
            with self.subTest(previous=previous, new_state=new_state):
                self.fake_db = FakeDB(rows=[[publication_row(state=previous)]])
                self._restore_db()
                self._restore_db = install_fake_db(self.fake_db)
                outcome = publisher.published_transition("provider-1", new_state)
                self.assertEqual(outcome["state"], "unknown")
                self.assertIn("state = 'unknown'", self.fake_db.executes[0][1])
                self.assertEqual(self.fake_db.executes[0][2][1], WS)

    def test_unrecognised_status_becomes_unknown(self):
        self.lookup(publication_row(state="processing"))
        outcome = publisher.published_transition("provider-1", "quantum")
        self.assertEqual(outcome["state"], "unknown")
        self.assertIn("state = 'unknown'", self.fake_db.executes[0][1])

    def test_unknown_provider_returns_none(self):
        self.fake_db.rows = [[]]
        self.assertIsNone(publisher.published_transition("nope", "published"))
        self.assertEqual(self.fake_db.executes, [])

    def test_empty_provider_id_is_rejected(self):
        with self.assertRaises(ValueError):
            publisher.published_transition("  ", "published")


if __name__ == "__main__":
    unittest.main(verbosity=2)


def test_attached_images_publish_unless_rejected():
    """The post's approval covers its image (asset_ids are in the snapshot)."""
    assert "a.status <> 'rejected'" in publisher.LOAD_SQL


def test_public_urls_switch_reels_types_and_rollback(tmp_path, monkeypatch):
    import publicmedia
    for name in ("a.png", "b.png", "bed.flac"):
        (tmp_path / name).write_bytes(name.encode())
    monkeypatch.setenv("MEDIA_DIR", str(tmp_path))
    deleted = []
    monkeypatch.setattr(publicmedia, "delete", lambda key: deleted.append(key))
    monkeypatch.setattr(publicmedia, "key_of", lambda url: url.rsplit("/", 1)[-1])

    # off unless the owner switched it on
    monkeypatch.setattr(publicmedia, "switched_on", lambda: False)
    monkeypatch.setattr(publicmedia, "upload", lambda f: f"https://pub/{f.name}")
    assert publisher._public_urls(["a.png"]) == []

    monkeypatch.setattr(publicmedia, "switched_on", lambda: True)
    assert publisher._public_urls(["a.png", "b.png"]) == ["https://pub/a.png", "https://pub/b.png"]
    # reels keep the hand-off (their MP4 is not an attached asset)
    assert publisher._public_urls(["a.png"], {"format": "reel"}) == []
    assert publisher._public_urls(["a.png"], {"render": "renders/x.mp4"}) == []
    # unsupported or missing files: nothing is uploaded at all
    calls = []
    monkeypatch.setattr(publicmedia, "upload", lambda f: calls.append(f) or f"https://pub/{f.name}")
    assert publisher._public_urls(["a.png", "bed.flac"]) == []
    assert publisher._public_urls(["a.png", "missing.png"]) == []
    assert calls == []

    # a later upload fails: the earlier one is deleted again
    def flaky(f):
        if f.name == "b.png":
            raise RuntimeError("boom")
        return f"https://pub/{f.name}"
    monkeypatch.setattr(publicmedia, "upload", flaky)
    assert publisher._public_urls(["a.png", "b.png"]) == []
    assert deleted == ["a.png"]
