"""Unit tests for report.py.

Stdlib ``unittest`` only -- no pytest, no network, no Postgres. Run from the app
directory with::

    python -m unittest test_report -v

The suite installs a fake database by monkeypatching the names every module
bound at import (``report.query``, ``provenance.query`` and ``jobs.query`` --
``jobs.enqueue`` must run for real so the re-arm is actually tested), and
replaces ``urllib.request.urlopen`` with a guard/fake so nothing can leave the
host. psycopg 3 is not installed on the plain host Python, so a tiny stub module
is registered before ``db`` is imported (same pattern as test_approval.py).

Covers: summary numbers and workspace scoping, provenance-gap reuse, currency
exponent formatting, the <=2000-char Telegram text, send_telegram's
configured/unconfigured/failing paths and secret hygiene, and report_job's
invariant that the next 7-day report is armed even when the send -- or the whole
summary build -- fails. Fixtures are fake rows; no secrets, no production data.
"""

from __future__ import annotations

import io
import json
import logging
import os
import pathlib
import sys
import types
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from unittest import mock


def _stub_psycopg_if_missing() -> None:
    """Register a psycopg stub only when the real driver is unavailable."""
    try:
        import psycopg  # noqa: F401
        import psycopg.rows  # noqa: F401
    except ModuleNotFoundError:
        psycopg_stub = types.ModuleType("psycopg")
        rows_stub = types.ModuleType("psycopg.rows")
        rows_stub.dict_row = lambda cursor: dict  # exported name only, never used
        psycopg_stub.rows = rows_stub
        psycopg_stub.connect = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("test_report: a real connection must never be opened")
        )
        sys.modules.setdefault("psycopg", psycopg_stub)
        sys.modules.setdefault("psycopg.rows", rows_stub)


_stub_psycopg_if_missing()

APP_DIR = pathlib.Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import db  # noqa: E402  (after the psycopg stub)
import jobs  # noqa: E402
import provenance  # noqa: E402
import report  # noqa: E402

# The real app lets logging propagate; in tests only assertLogs should see it.
report.log.propagate = False
report.log.addHandler(logging.NullHandler())

WS = db.WS
TOKEN = "123456789:test-token-do-not-log-abc"
CHAT_ID = "-1001234567890"

SUMMARY_KEYS = {
    "window_days",
    "pipeline",
    "awaiting_approval",
    "scheduled",
    "confirmed",
    "failed_or_unknown",
    "spend_minor_by_currency",
    "provenance_gaps",
    "approvals_expiring_24h",
    "top_learnings",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def http_error(code: int = 400, body: bytes = b'{"ok":false}') -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        f"{report.TELEGRAM_API}/bot{TOKEN}/sendMessage",
        code,
        "Bad Request",
        {},
        io.BytesIO(body),
    )


# --------------------------------------------------------------------------------------------
# Fake DB: routes each report statement to a scripted result by shape
# --------------------------------------------------------------------------------------------


class FakeDB:
    """In-memory stand-in for db.query, covering report.py + provenance.py.

    ``jobs.enqueue`` is exercised for real against this fake: the INSERT
    statement is recognised and returns ``enqueue_id``, so the tests can assert
    the re-arm without postgres.
    """

    def __init__(self):
        self.pipeline_rows: list[dict] = []
        self.awaiting_rows: list[dict] = [{"n": 0}]
        self.expiring_rows: list[dict] = [{"n": 0}]
        self.scheduled_rows: list[dict] = [{"n": 0}]
        self.confirmed_rows: list[dict] = [{"n": 0}]
        self.failed_rows: list[dict] = [{"n": 0}]
        self.spend_rows: list[dict] = []
        self.provenance_rows: list[dict] = []
        self.learning_rows: list[dict] = []
        self.enqueue_id = "99999999-9999-4999-8999-999999999999"
        self.queries: list[tuple] = []
        self.fail_report = False
        self.enqueue_fail = False

    # -- patched db API ----------------------------------------------------
    def query(self, ws, sql, params=()):
        self.queries.append((ws, sql, tuple(params)))
        flat = " ".join(sql.split()).lower()
        if flat.startswith("insert into jobs"):
            if self.enqueue_fail:
                raise RuntimeError("jobs insert unavailable")
            return [{"id": self.enqueue_id}]
        if self.fail_report:
            raise RuntimeError("fake database unavailable")
        if "from content_version" in flat:
            return self.pipeline_rows
        if "from publication" in flat:
            if "'scheduled'" in flat:
                return self.scheduled_rows
            if "'confirmed'" in flat:
                return self.confirmed_rows
            if "'failed'" in flat:
                return self.failed_rows
        if "from approval" in flat:
            if "'approved'" in flat:
                return self.expiring_rows
            return self.awaiting_rows
        if "from usage_entry" in flat:
            return self.spend_rows
        if "from asset" in flat:
            return self.provenance_rows
        if "from learning_note" in flat:
            return self.learning_rows
        return []

    # -- assertions helpers ------------------------------------------------
    def enqueue_calls(self) -> list[tuple[str, tuple]]:
        return [
            (sql, params)
            for (_ws, sql, params) in self.queries
            if sql.strip().lower().startswith("insert into jobs")
        ]

    def report_queries(self) -> list[tuple[str, tuple]]:
        return [
            (sql, params)
            for (_ws, sql, params) in self.queries
            if not sql.strip().lower().startswith("insert into jobs")
        ]

    def sql_for(self, fragment: str) -> str:
        for sql, _params in self.report_queries():
            if fragment.lower() in " ".join(sql.split()).lower():
                return sql
        raise AssertionError(f"no statement containing {fragment!r} was issued")

    def params_for(self, fragment: str) -> tuple:
        for sql, params in self.report_queries():
            if fragment.lower() in " ".join(sql.split()).lower():
                return params
        raise AssertionError(f"no statement containing {fragment!r} was issued")


# --------------------------------------------------------------------------------------------
# Base case: fake DB wired in, env cleaned, network forbidden by default
# --------------------------------------------------------------------------------------------


class ReportTestBase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDB()
        for patcher in (
            mock.patch.object(report, "query", self.fake.query),
            mock.patch.object(provenance, "query", self.fake.query),
            mock.patch.object(jobs, "query", self.fake.query),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        self._env_saved = {
            name: os.environ.get(name)
            for name in (report.TELEGRAM_TOKEN_ENV, report.TELEGRAM_CHAT_ENV)
        }
        for name in self._env_saved:
            os.environ.pop(name, None)
        self.addCleanup(self._restore_env)

        # Any URL access that is not explicitly faked fails the test.
        self._original_urlopen = urllib.request.urlopen
        urllib.request.urlopen = self._no_network
        self.addCleanup(setattr, urllib.request, "urlopen", self._original_urlopen)

    def _restore_env(self) -> None:
        for name, value in self._env_saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    @staticmethod
    def _no_network(*args, **kwargs):
        raise AssertionError("test_report: no network in tests")

    def configure_telegram(self) -> None:
        os.environ[report.TELEGRAM_TOKEN_ENV] = TOKEN
        os.environ[report.TELEGRAM_CHAT_ENV] = CHAT_ID

    def install_urlopen(self, payload=None, body=None, error=None, read_error=None) -> list:
        """Replace urlopen with a recorder; returns the call list."""
        if body is None:
            body = json.dumps({"ok": True} if payload is None else payload).encode("utf-8")
        calls: list[dict] = []

        class FakeResponse:
            status = 200

            def read(self):
                if read_error is not None:
                    raise read_error
                return body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def fake_urlopen(request, timeout=None, **kwargs):
            calls.append({"request": request, "timeout": timeout, "kwargs": kwargs})
            if error is not None:
                raise error
            return FakeResponse()

        urllib.request.urlopen = fake_urlopen
        self.addCleanup(setattr, urllib.request, "urlopen", self._no_network)
        return calls


# --------------------------------------------------------------------------------------------
# summary()
# --------------------------------------------------------------------------------------------


class SummaryTests(ReportTestBase):
    def test_summary_returns_the_contract_keys(self):
        s = report.summary()
        self.assertEqual(set(s), SUMMARY_KEYS)
        self.assertEqual(s["window_days"], 7)

    def test_summary_reads_real_rows(self):
        self.fake.pipeline_rows = [
            {"status": "review", "n": 2},
            {"status": "scheduled", "n": 1},
        ]
        self.fake.awaiting_rows = [{"n": 3}]
        self.fake.expiring_rows = [{"n": 1}]
        self.fake.scheduled_rows = [{"n": 4}]
        self.fake.confirmed_rows = [{"n": 2}]
        self.fake.failed_rows = [{"n": 1}]
        self.fake.spend_rows = [
            {"currency": "USD", "minor": 1234},
            {"currency": "EUR", "minor": 5},
        ]
        self.fake.provenance_rows = [{"id": 1}, {"id": 2}, {"id": 3}]
        self.fake.learning_rows = [
            {"title": "Hooks as questions", "created_at": _now()},
        ]

        s = report.summary()

        self.assertEqual(s["pipeline"], {"review": 2, "scheduled": 1})
        self.assertEqual(s["awaiting_approval"], 3)
        self.assertEqual(s["approvals_expiring_24h"], 1)
        self.assertEqual(s["scheduled"], 4)
        self.assertEqual(s["confirmed"], 2)
        self.assertEqual(s["failed_or_unknown"], 1)
        self.assertEqual(s["spend_minor_by_currency"], {"USD": 1234, "EUR": 5})
        self.assertEqual(s["provenance_gaps"], 3)
        self.assertEqual(len(s["top_learnings"]), 1)
        self.assertEqual(s["top_learnings"][0]["title"], "Hooks as questions")

    def test_pipeline_order_is_canonical_and_keeps_unknown_statuses(self):
        self.fake.pipeline_rows = [
            {"status": "zzz", "n": 1},
            {"status": "review", "n": 2},
            {"status": "archived", "n": 1},
            {"status": "ideation", "n": 5},
            {"status": "aaa", "n": 1},
            {"status": "", "n": 9},
        ]
        pipeline = report.summary()["pipeline"]
        self.assertEqual(
            list(pipeline.items()),
            [("ideation", 5), ("review", 2), ("archived", 1), ("aaa", 1), ("zzz", 1)],
        )

    def test_missing_count_rows_read_as_zero(self):
        for name in (
            "awaiting_rows",
            "expiring_rows",
            "scheduled_rows",
            "confirmed_rows",
            "failed_rows",
        ):
            setattr(self.fake, name, [])
        s = report.summary()
        self.assertEqual(s["awaiting_approval"], 0)
        self.assertEqual(s["approvals_expiring_24h"], 0)
        self.assertEqual(s["scheduled"], 0)
        self.assertEqual(s["confirmed"], 0)
        self.assertEqual(s["failed_or_unknown"], 0)
        self.assertEqual(s["pipeline"], {})
        self.assertEqual(s["spend_minor_by_currency"], {})
        self.assertEqual(s["provenance_gaps"], 0)
        self.assertEqual(s["top_learnings"], [])

    def test_counts_coerce_text_numbers(self):
        self.fake.awaiting_rows = [{"n": "4"}]
        self.fake.spend_rows = [{"currency": "USD", "minor": "1234"}]
        s = report.summary()
        self.assertEqual(s["awaiting_approval"], 4)
        self.assertEqual(s["spend_minor_by_currency"], {"USD": 1234})

    def test_every_tenant_statement_is_workspace_scoped(self):
        report.summary(30)
        seen = 0
        for sql, params in self.fake.report_queries():
            if "from asset" in sql:
                continue  # legacy table: documented workspace-agnostic query
            seen += 1
            self.assertIn("workspace_id = %s::uuid", " ".join(sql.split()))
            self.assertEqual(params[0], WS)
        self.assertGreaterEqual(seen, 7)
        # no f-string SQL: no interpolated quoted identifiers/values
        for sql, _params in self.fake.report_queries():
            self.assertNotIn("{", sql)
            self.assertNotIn("}", sql)

    def test_spend_uses_settled_minor_and_bound_window(self):
        report.summary(30)
        sql = self.fake.sql_for("from usage_entry")
        self.assertIn("settled_minor", sql)
        self.assertNotIn("reserved_minor", sql)
        self.assertIn("make_interval(days => %s::integer)", " ".join(sql.split()))
        self.assertEqual(self.fake.params_for("from usage_entry"), (WS, 30))

    def test_provenance_gaps_reuse_the_provenance_helper(self):
        # The real helper runs through provenance.query -> our fake DB.
        self.fake.provenance_rows = [{"id": 7}, {"id": 8}]
        self.assertEqual(report.summary()["provenance_gaps"], 2)
        self.fake.sql_for("from asset")

        # And it really is provenance.missing_provenance() that decides the count.
        sentinel = types.SimpleNamespace(missing_provenance=lambda: [{}, {}, {}, {}, {}])
        with mock.patch.object(report, "provenance", sentinel):
            self.assertEqual(report.summary()["provenance_gaps"], 5)

    def test_provenance_gaps_fall_back_to_the_same_sql_without_the_module(self):
        # The fallback statement is a count, so the fake answers with its shape.
        self.fake.provenance_rows = [{"n": 3}]
        with mock.patch.object(report, "provenance", None):
            self.assertEqual(report.summary()["provenance_gaps"], 3)
        self.assertIn("from asset", self.fake.sql_for("from asset").lower())

    def test_top_learnings_are_three_with_iso_dates(self):
        when = datetime(2026, 11, 14, 9, 5, tzinfo=timezone.utc)
        self.fake.learning_rows = [
            {"title": f"note {i}", "created_at": when} for i in range(4)
        ]
        learnings = report.summary()["top_learnings"]
        self.assertEqual(len(learnings), 3)
        self.assertEqual(learnings[0]["title"], "note 0")
        self.assertEqual(learnings[0]["created_at"], "2026-11-14T09:05:00+00:00")

    def test_top_learnings_tolerate_null_fields(self):
        self.fake.learning_rows = [{"title": None, "created_at": None}]
        self.assertEqual(
            report.summary()["top_learnings"],
            [{"title": "", "created_at": None}],
        )

    def test_summary_rejects_invalid_days(self):
        for bad in (0, -1, True, None, "nope", 0.5, report.MAX_WINDOW_DAYS + 1):
            with self.subTest(days=bad):
                with self.assertRaises(ValueError):
                    report.summary(bad)

    def test_summary_accepts_digit_string_days(self):
        self.assertEqual(report.summary("14")["window_days"], 14)

    def test_summary_raises_on_unavailable_database(self):
        self.fake.fail_report = True
        with self.assertRaises(RuntimeError):
            report.summary()


# --------------------------------------------------------------------------------------------
# render_text() + currency formatting
# --------------------------------------------------------------------------------------------


def sample_summary() -> dict:
    return {
        "window_days": 7,
        "pipeline": {"ideation": 3, "review": 2},
        "awaiting_approval": 3,
        "scheduled": 4,
        "confirmed": 2,
        "failed_or_unknown": 1,
        "spend_minor_by_currency": {"USD": 1234, "JPY": 1234},
        "provenance_gaps": 3,
        "approvals_expiring_24h": 1,
        "top_learnings": [
            {
                "title": "Hooks written as questions get replies",
                "created_at": "2026-11-14T09:05:00+00:00",
            }
        ],
    }


class RenderTests(unittest.TestCase):
    def test_render_text_contains_the_real_numbers(self):
        text = report.render_text(sample_summary())
        self.assertTrue(text.startswith("CreatorOS Lite - weekly report - last 7 days"))
        self.assertIn("Pipeline: ideation 3 · review 2", text)
        self.assertIn("Approvals: 3 awaiting decision · 1 expiring within 24 hours", text)
        self.assertIn(
            "Publishing: 4 scheduled · 2 confirmed · 1 failed or unknown", text
        )
        self.assertIn("Spend (settled): USD 12.34 · JPY 1,234", text)
        self.assertIn("Provenance: 3 assets missing licence/model", text)
        self.assertIn(
            "- Hooks written as questions get replies (2026-11-14)", text
        )

    def test_render_text_is_plain_text(self):
        text = report.render_text(sample_summary())
        for marker in ("|", "```", "**", "<", ">"):
            self.assertNotIn(marker, text)

    def test_render_text_is_stable(self):
        data = sample_summary()
        self.assertEqual(report.render_text(data), report.render_text(data))

    def test_render_text_is_capped_at_2000_chars(self):
        data = sample_summary()
        data["spend_minor_by_currency"] = {
            f"XX{i:03d}": 10 ** 12 + i for i in range(120)
        }
        data["top_learnings"] = [
            {"title": "word " * 100, "created_at": "2026-11-14"},
            {"title": "word " * 100, "created_at": "2026-11-14"},
            {"title": "word " * 100, "created_at": "2026-11-14"},
        ]
        text = report.render_text(data)
        self.assertLessEqual(len(text), report.MAX_REPORT_CHARS)
        self.assertTrue(text.endswith("..."))

    def test_render_text_empty_summary_is_honest(self):
        text = report.render_text({})
        self.assertIn("last 7 days", text)
        self.assertIn("Pipeline: none", text)
        self.assertIn("Approvals: 0 awaiting decision · 0 expiring within 24 hours", text)
        self.assertIn(
            "Publishing: 0 scheduled · 0 confirmed · 0 failed or unknown", text
        )
        self.assertIn("Spend (settled): none recorded", text)
        self.assertIn("Provenance: 0 assets missing licence/model", text)
        self.assertIn("Latest learnings:", text)
        self.assertIn("- none recorded", text)

    def test_render_text_singular_day_and_gap(self):
        text = report.render_text({"window_days": 1, "provenance_gaps": 1})
        self.assertIn("last 1 day", text)
        self.assertIn("Provenance: 1 asset missing licence/model", text)

    def test_render_text_truncates_long_learning_title(self):
        data = sample_summary()
        data["top_learnings"] = [{"title": "x" * 300, "created_at": None}]
        text = report.render_text(data)
        learning_lines = [line for line in text.splitlines() if line.startswith("- ")]
        self.assertEqual(len(learning_lines), 1)
        self.assertLess(len(learning_lines[0]), 130)
        self.assertIn("...", learning_lines[0])

    def test_render_text_requires_a_mapping(self):
        for bad in (None, "text", ["a"]):
            with self.subTest(value=bad):
                with self.assertRaises(TypeError):
                    report.render_text(bad)

    def test_currency_exponent_map_and_fallback(self):
        self.assertEqual(report.currency_exponent("USD"), 2)
        self.assertEqual(report.currency_exponent("usd"), 2)
        self.assertEqual(report.currency_exponent("JPY"), 0)
        self.assertEqual(report.currency_exponent("KWD"), 3)
        self.assertEqual(report.currency_exponent("tokens_cents"), 2)
        self.assertEqual(report.currency_exponent("energy_minor"), 0)
        self.assertEqual(report.currency_exponent("XYZ"), 2)
        self.assertEqual(report.currency_exponent(None), 2)

    def test_format_minor_uses_the_currency_exponent(self):
        self.assertEqual(report.format_minor(1234, "USD"), "USD 12.34")
        self.assertEqual(report.format_minor(0, "USD"), "USD 0.00")
        self.assertEqual(report.format_minor(-5, "USD"), "USD -0.05")
        self.assertEqual(report.format_minor(1234, "JPY"), "JPY 1,234")
        self.assertEqual(report.format_minor(1234, "KWD"), "KWD 1.234")
        self.assertEqual(report.format_minor(None, "USD"), "USD ?")
        self.assertEqual(report.format_minor("oops", ""), "?")


# --------------------------------------------------------------------------------------------
# send_telegram()
# --------------------------------------------------------------------------------------------


class SendTelegramTests(ReportTestBase):
    def test_unconfigured_returns_false_without_network(self):
        self.assertFalse(report.send_telegram("hello"))

    def test_half_configured_returns_false(self):
        os.environ[report.TELEGRAM_TOKEN_ENV] = TOKEN
        self.assertFalse(report.send_telegram("hello"))
        os.environ.pop(report.TELEGRAM_TOKEN_ENV, None)
        os.environ[report.TELEGRAM_CHAT_ENV] = CHAT_ID
        self.assertFalse(report.send_telegram("hello"))

    def test_empty_text_returns_false(self):
        self.configure_telegram()
        self.assertFalse(report.send_telegram(""))
        self.assertFalse(report.send_telegram(None))

    def test_posts_to_send_message(self):
        self.configure_telegram()
        calls = self.install_urlopen(payload={"ok": True})
        self.assertTrue(report.send_telegram("hello world"))

        self.assertEqual(len(calls), 1)
        request = calls[0]["request"]
        self.assertEqual(
            request.full_url,
            f"{report.TELEGRAM_API}/bot{TOKEN}/sendMessage",
        )
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(calls[0]["timeout"], 10)
        self.assertEqual(report.TELEGRAM_TIMEOUT_S, 10)
        body = json.loads(request.data.decode("utf-8"))
        self.assertEqual(body["chat_id"], CHAT_ID)
        self.assertEqual(body["text"], "hello world")
        self.assertIs(body["disable_web_page_preview"], True)

    def test_truncates_to_the_telegram_limit(self):
        self.configure_telegram()
        calls = self.install_urlopen(payload={"ok": True})
        report.send_telegram("x" * 5000)
        body = json.loads(calls[0]["request"].data.decode("utf-8"))
        self.assertEqual(len(body["text"]), report.TELEGRAM_MAX_CHARS)
        self.assertEqual(report.TELEGRAM_MAX_CHARS, 4096)

    def test_api_rejection_returns_false(self):
        self.configure_telegram()
        self.install_urlopen(payload={"ok": False, "description": "chat not found"})
        self.assertFalse(report.send_telegram("hello"))

    def test_http_error_returns_false_and_hides_secrets(self):
        self.configure_telegram()
        self.install_urlopen(error=http_error(401))
        with self.assertLogs("report", level="WARNING") as captured:
            self.assertFalse(report.send_telegram("hello"))
        output = "\n".join(captured.output)
        self.assertIn("http 401", output)
        self.assertNotIn(TOKEN, output)
        self.assertNotIn(CHAT_ID, output)

    def test_network_error_returns_false_and_hides_secrets(self):
        self.configure_telegram()
        self.install_urlopen(error=urllib.error.URLError("connection refused"))
        with self.assertLogs("report", level="WARNING") as captured:
            self.assertFalse(report.send_telegram("hello"))
        output = "\n".join(captured.output)
        self.assertNotIn(TOKEN, output)
        self.assertNotIn(CHAT_ID, output)

    def test_non_json_response_returns_false(self):
        self.configure_telegram()
        self.install_urlopen(body=b"<html>gateway</html>")
        self.assertFalse(report.send_telegram("hello"))

    def test_read_error_returns_false(self):
        self.configure_telegram()
        self.install_urlopen(read_error=OSError("socket closed"))
        self.assertFalse(report.send_telegram("hello"))


# --------------------------------------------------------------------------------------------
# report_job(): the chain never dies
# --------------------------------------------------------------------------------------------


class ReportJobTests(ReportTestBase):
    def _next_at(self) -> datetime:
        calls = self.fake.enqueue_calls()
        self.assertEqual(len(calls), 1, "exactly one report job must be armed")
        _sql, params = calls[0]
        self.assertEqual(len(params), 4)
        self.assertEqual(params[0], WS)
        self.assertEqual(params[1], "report")
        self.assertEqual(json.loads(params[2]), {})
        self.assertIsInstance(params[3], str)
        return datetime.fromisoformat(params[3])

    def test_registered_as_the_report_handler(self):
        handlers = getattr(jobs, "_HANDLERS", {})
        self.assertIs(handlers.get("report"), report.report_job)

    def test_rearms_even_without_telegram(self):
        self.fake.pipeline_rows = [{"status": "review", "n": 2}]
        with self.assertLogs("report", level="INFO") as captured:
            self.assertIsNone(report.report_job({}))
        next_at = self._next_at()
        delta = next_at - _now()
        self.assertGreater(delta, timedelta(days=6, hours=23))
        self.assertLess(delta, timedelta(days=7, minutes=1))
        output = "\n".join(captured.output)
        self.assertIn("not delivered", output)
        # The text is still produced and surfaced: the log is the fallback channel.
        self.assertIn("CreatorOS Lite - weekly report", output)
        self.assertIn("Pipeline: review 2", output)

    def test_rearms_and_sends_when_telegram_is_configured(self):
        self.configure_telegram()
        calls = self.install_urlopen(payload={"ok": True})
        with self.assertLogs("report", level="INFO") as captured:
            report.report_job({})
        self.assertEqual(len(calls), 1)
        body = json.loads(calls[0]["request"].data.decode("utf-8"))
        self.assertTrue(body["text"].startswith("CreatorOS Lite - weekly report"))
        self._next_at()
        self.assertIn("delivered", "\n".join(captured.output))

    def test_rearms_when_the_send_fails(self):
        self.configure_telegram()
        calls = self.install_urlopen(error=urllib.error.URLError("down"))
        with self.assertLogs("report", level="WARNING"):
            self.assertIsNone(report.report_job({}))
        self.assertEqual(len(calls), 1)
        self._next_at()

    def test_rearms_when_the_summary_cannot_be_built(self):
        self.fake.fail_report = True
        with self.assertLogs("report", level="ERROR") as captured:
            self.assertIsNone(report.report_job({}))
        self._next_at()
        self.assertIn("could not build", "\n".join(captured.output))

    def test_does_not_send_when_the_summary_cannot_be_built(self):
        self.configure_telegram()
        self.fake.fail_report = True
        calls = self.install_urlopen(payload={"ok": True})
        with self.assertLogs("report", level="ERROR"):
            report.report_job({})
        self.assertEqual(calls, [])
        self._next_at()

    def test_enqueue_is_attempted_before_any_work(self):
        # Even a hard crash inside Telegram cannot lose next week's report: the
        # INSERT is the first thing the handler does.
        self.configure_telegram()
        self.install_urlopen(read_error=OSError("killed mid-read"))
        report.report_job({})
        self.assertEqual(len(self.fake.enqueue_calls()), 1)
        self.assertGreater(len(self.fake.report_queries()), 0)

    def test_rearms_when_the_enqueue_succeeds_but_send_is_unconfigured(self):
        self.assertFalse(report.send_telegram("x"))
        report.report_job({})
        self.assertEqual(len(self.fake.enqueue_calls()), 1)

    def test_payload_days_override_the_window(self):
        report.report_job({"days": 30})
        self.assertEqual(self.fake.params_for("from usage_entry"), (WS, 30))
        self._next_at()

    def test_invalid_payload_days_fall_back_to_the_default(self):
        report.report_job({"days": "nope"})
        self.assertEqual(self.fake.params_for("from usage_entry"), (WS, 7))
        self._next_at()

    def test_enqueue_failure_propagates_so_jobs_retries(self):
        self.fake.enqueue_fail = True
        with self.assertRaises(RuntimeError):
            report.report_job({})
        self.assertEqual(self.fake.report_queries(), [])

    def test_logs_never_contain_the_token_or_chat_id(self):
        self.configure_telegram()
        self.install_urlopen(error=http_error(400))
        with self.assertLogs("report", level="DEBUG") as captured:
            report.report_job({})
        output = "\n".join(captured.output)
        self.assertNotIn(TOKEN, output)
        self.assertNotIn(CHAT_ID, output)
        self._next_at()

    def test_report_payload_is_summary_without_side_effects(self):
        self.fake.pipeline_rows = [{"status": "review", "n": 2}]
        payload = report.report_payload(30)
        self.assertEqual(set(payload), SUMMARY_KEYS)
        self.assertEqual(payload["window_days"], 30)
        self.assertEqual(payload["pipeline"], {"review": 2})
        self.assertEqual(self.fake.enqueue_calls(), [])
        self.assertTrue(self.fake.report_queries())


if __name__ == "__main__":
    unittest.main(verbosity=2)
