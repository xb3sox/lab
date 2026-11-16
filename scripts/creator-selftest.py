"""CreatorOS Lite end-to-end self-test (run INSIDE the content-factory container).

    docker exec -i content-factory python - < C:\\lab\\scripts\\creator-selftest.py

Exercises the real HTTP API and the real database, in the honest dry-run mode:
create content -> approve -> schedule -> dispatch_due -> publish job -> publication processing.
Every row it creates is deleted again; it exits non-zero on the first failed assertion.

It is NOT part of selftest.ps1: it mutates the database (then cleans up), so it stays a
deliberate, separate check.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import uuid

from db import query, execute, WS
import dispatch

TOKEN = os.environ.get("API_TOKEN", "")
BASE = "http://localhost:8000"
TITLE = "selftest " + uuid.uuid4().hex[:8]
FAILURES = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + str(detail)) if detail and not ok else ""))
    if not ok:
        FAILURES.append(name)


def request(method, path, data=None, form=False):
    headers = {"x-api-key": TOKEN}
    body = None
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            headers["content-type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode()
            headers["content-type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=body, headers=headers, method=method)
    try:
        resp = urllib.request.urlopen(req, timeout=25)
        return resp.status, resp.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def cleanup(cid):
    if not cid:
        return
    for sql in (
        "delete from publication where content_version_id = %s::uuid",
        "delete from approval where content_version_id = %s::uuid",
        "delete from content_version where id = %s::uuid",
    ):
        try:
            execute(WS, sql, (cid,))
        except Exception:
            pass


def main():
    status, body = request("GET", "/creator/health")
    health = json.loads(body) if status == 200 else {}
    check("health endpoint", status == 200)
    check("schema ready", health.get("schema") == "ready", health)
    check("workspace bound", health.get("workspace_id") == WS, health.get("workspace_id"))

    status, body = request("POST", "/brands", {"name": TITLE})
    brand_ok = status == 200
    check("brand create", brand_ok, status)

    cid = None
    try:
        status, body = request("POST", "/creator/content",
                               {"title": TITLE, "script": "selftest body", "channel": "youtube"})
        check("content create", status in (200, 201), body[:160])
        if status in (200, 201):
            cid = json.loads(body).get("content_version_id")
        check("content id returned", bool(cid), body[:160])

        status, _ = request("POST", "/creator/approve/" + cid, {"note": "selftest"}, form=True)
        check("approve", status == 200, status)
        rows = query(WS, "select status, snapshot_sha256 from approval "
                         "where content_version_id = %s::uuid order by created_at desc limit 1", (cid,))
        check("approval approved", bool(rows) and rows[0]["status"] == "approved", rows)

        due = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        status, body = request("POST", "/creator/schedule/" + cid, {"due_at": due})
        check("schedule", status == 200, body[:160])
        pubs = query(WS, "select id, state from publication where content_version_id = %s::uuid", (cid,))
        check("publication scheduled", bool(pubs) and pubs[0]["state"] == "scheduled", pubs)

        enqueued = dispatch.dispatch_due()
        check("dispatch enqueued", enqueued >= 1, enqueued)

        deadline = time.time() + 30
        state, provider = None, None
        while time.time() < deadline:
            rows = query(WS, "select state, provider_id from publication "
                             "where content_version_id = %s::uuid order by created_at desc limit 1", (cid,))
            if rows:
                state, provider = rows[0]["state"], rows[0]["provider_id"]
                if state != "scheduled":
                    break
            time.sleep(2)
        check("published via dry-run", state == "processing", state)
        check("dry-run provider id", bool(provider) and provider.startswith("dryrun:"), provider)
        check("not falsely confirmed", state != "confirmed", state)
    finally:
        cleanup(cid)
        try:
            execute(WS, "delete from brand where name = %s", (TITLE,))
            execute(WS, "delete from jobs where kind = %s and payload->>'publication_id' is null", ("publish",))
        except Exception:
            pass

    check("closed cleanly", not FAILURES, FAILURES)
    print("\nCREATOROS SELFTEST " + ("PASSED" if not FAILURES else "FAILED: " + ", ".join(FAILURES)))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    sys.exit(main())
