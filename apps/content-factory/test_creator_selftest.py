"""Offline coverage for the full self-test's publishing gate."""

import importlib.util
import json
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "local,server,should_schedule",
    [
        ("1", (200, '{"publish_dry_run": true}'), True),
        ("0", (200, '{"publish_dry_run": true}'), False),
        ("", (200, '{"publish_dry_run": true}'), False),
        ("invalid", (200, '{"publish_dry_run": true}'), False),
        ("1", (200, '{"publish_dry_run": false}'), False),
        ("1", (200, '{"publish_dry_run": "true"}'), False),
        ("1", (200, '{}'), False),
        ("1", (200, 'invalid JSON'), False),
        ("1", (503, '{"publish_dry_run": true}'), False),
    ],
)
def test_selftest_publishing_gate(monkeypatch, local, server, should_schedule):
    script = Path(__file__).resolve().parents[2] / "scripts" / "creator-selftest.py"
    spec = importlib.util.spec_from_file_location("creator_selftest", script)
    selftest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(selftest)
    monkeypatch.setenv("PUBLISH_DRY_RUN", local)
    calls = []
    publication = None

    def request(method, path, data=None, form=False):
        nonlocal publication
        calls.append(path)
        if path == "/creator/autoschedule":
            return server
        if path == "/creator/health":
            return 200, json.dumps({"schema": "ready", "workspace_id": selftest.WS})
        if path == "/creator/providers":
            return 200, '{"providers": [{"id": "kokoro", "configured": true}]}'
        if path == "/creator/content":
            return 201, '{"content_version_id": "fixture"}'
        if path == "/creator/approve/fixture":
            assert calls[-2] == "mark dry-run only"
        if path == "/creator/schedule/fixture":
            # Maintenance has already claimed this publication before the first poll.
            publication = {"state": "dispatching", "provider_id": None}
        return 200, "{}"

    def query(ws, sql, params):
        nonlocal publication
        if "from approval" in sql:
            return [{"status": "approved"}]
        if "from publication" in sql:
            assert publication is not None
            row = publication
            publication = {"state": "processing", "provider_id": "dryrun:fixture"}
            return [row]
        return []  # No image assets in this publishing-only test.

    monkeypatch.setattr(selftest, "request", request)
    monkeypatch.setattr(selftest, "query", query)
    def execute(ws, sql, params):
        if sql.startswith("update content_version set meta"):
            assert json.loads(params[0]) == {selftest.publisher.SELFTEST_DRY_RUN_ONLY: True}
            calls.append("mark dry-run only")

    monkeypatch.setattr(selftest, "execute", execute)
    monkeypatch.setattr(selftest, "cleanup", lambda *args: None)
    monkeypatch.setattr(selftest.time, "sleep", lambda *args: None)
    selftest.main()
    assert ("/creator/approve/fixture" in calls) is should_schedule
    assert ("/creator/schedule/fixture" in calls) is should_schedule
    assert selftest.FAILURES == ["two image assets available", "closed cleanly"]
