"""CreatorOS Lite end-to-end self-test (run INSIDE the content-factory container).

    Get-Content C:\\lab\\scripts\\creator-selftest.py -Raw | docker exec -i content-factory python -

Exercises the real HTTP API, the real database, the real Kokoro TTS service and the real ffmpeg
render path, in the honest dry-run publishing mode:

  create -> approve -> schedule -> dispatch_due -> publish job -> publication processing
  providers -> TTS configured -> render (TTS + ffmpeg) -> MP4 + thumbnail + provenance + ledger

Every row and file it creates is deleted again; it exits non-zero on the first failed assertion.
It is NOT part of selftest.ps1: it mutates the database (then cleans up), so it stays a
deliberate, separate check.
"""
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid

from db import query, execute, WS
import publisher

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
        resp = urllib.request.urlopen(req, timeout=30)
        return resp.status, resp.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def publishing_is_dry_run():
    if not publisher.dry_run_enabled():
        return False
    try:
        status, body = request("GET", "/creator/autoschedule")
        settings = json.loads(body) if status == 200 else None
        return isinstance(settings, dict) and settings.get("publish_dry_run") is True
    except (OSError, ValueError):
        return False


def cleanup(cid):
    if not cid:
        return
    for sql in (
        "delete from usage_entry where content_version_id = %s::uuid",
        "delete from asset where file like %s",
        "delete from publication where content_version_id = %s::uuid",
        "delete from approval where content_version_id = %s::uuid",
        "delete from content_version where id = %s::uuid",
    ):
        params = (f"renders/{cid}%",) if "asset" in sql else (cid,)
        try:
            execute(WS, sql, params)
        except Exception:
            pass
    for suffix in (".mp4", ".png", ".wav"):
        try:
            os.remove("/media/renders/" + cid + suffix)
        except FileNotFoundError:
            pass


def main():
    status, body = request("GET", "/creator/health")
    health = json.loads(body) if status == 200 else {}
    check("health endpoint", status == 200)
    check("schema ready", health.get("schema") == "ready", health)
    check("workspace bound", health.get("workspace_id") == WS, health.get("workspace_id"))

    status, body = request("GET", "/creator/providers")
    providers = {p["id"]: p for p in json.loads(body).get("providers", [])} if status == 200 else {}
    check("providers endpoint", status == 200 and bool(providers), status)
    check("kokoro tts configured", providers.get("kokoro", {}).get("configured") is True)

    status, _ = request("POST", "/brands", {"name": TITLE})
    check("brand create", status == 200, status)

    cid = None
    try:
        status, body = request("POST", "/creator/content",
                               {"title": TITLE, "script": "selftest body", "channel": "youtube"})
        check("content create", status in (200, 201), body[:160])
        if status in (200, 201):
            cid = json.loads(body).get("content_version_id")
        check("content id returned", bool(cid), body[:160])

        if publishing_is_dry_run():
            # Keep the worker in dry-run even if this process dies and the mode changes.
            execute(WS, "update content_version set meta = coalesce(meta, '{}'::jsonb) || %s::jsonb "
                        "where workspace_id = %s::uuid and id = %s::uuid",
                    (json.dumps({publisher.SELFTEST_DRY_RUN_ONLY: True}), WS, cid))
            status, _ = request("POST", "/creator/approve/" + cid, {"note": "selftest"}, form=True)
            check("approve", status == 200, status)
            rows = query(WS, "select status, snapshot_sha256 from approval "
                             "where content_version_id = %s::uuid order by created_at desc limit 1", (cid,))
            check("approval approved", bool(rows) and rows[0]["status"] == "approved", rows)

            due = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            status, body = request("POST", "/creator/schedule/" + cid, {"due_at": due})
            check("schedule", status == 200, body[:160])
            # Let normal maintenance claim the row without sweeping unrelated work here.
            deadline = time.monotonic() + (360 if status == 200 else 0)
            state, provider = None, None
            while time.monotonic() < deadline:
                rows = query(WS, "select state, provider_id from publication "
                                 "where content_version_id = %s::uuid order by created_at desc limit 1", (cid,))
                if rows:
                    state, provider = rows[0]["state"], rows[0]["provider_id"]
                    if state not in ("scheduled", "dispatching"):
                        break
                time.sleep(2)
            check("published via dry-run", state == "processing", state)
            check("dry-run provider id", bool(provider) and provider.startswith("dryrun:"), provider)
            check("not falsely confirmed", state != "confirmed", state)
        else:
            print("SKIP publish rehearsal: local publisher and serving API must both confirm dry-run")

        # --- local media lane: render with real Kokoro TTS + real ffmpeg ---
        images = [row["id"] for row in query(
            WS, "select id from asset where licence is not null and file like %s order by id desc limit 2",
            ("%.png",))]
        check("two image assets available", len(images) == 2, images)
        if len(images) == 2:
            execute(WS, "update content_version set asset_ids = %s where id = %s::uuid", (images, cid))
            status, body = request("POST", "/creator/render/" + cid)
            check("render queued", status == 200, body[:160])

            deadline = time.time() + 240
            rendered = {}
            while time.time() < deadline:
                status, body = request("GET", "/creator/render/" + cid)
                rendered = json.loads(body) if status == 200 else {}
                if rendered.get("rendered"):
                    break
                time.sleep(3)
            check("render produced a file", rendered.get("rendered") is True, rendered)

            mp4 = "/media/renders/" + cid + ".mp4"
            check("mp4 exists", os.path.exists(mp4), mp4)
            if os.path.exists(mp4):
                probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                        "stream=codec_name,width,height", "-of", "csv=p=0", mp4],
                                       capture_output=True, text=True)
                flat = (probe.stdout or "").replace(" ", "")
                check("mp4 is h264 1080x1920", probe.returncode == 0 and "h264,1080,1920" in flat, probe.stdout[:120])
                check("mp4 carries audio", "aac" in flat, probe.stdout[:120])
            check("thumbnail exists", os.path.exists("/media/renders/" + cid + ".png"))
            check("render ledger row", bool(query(
                WS, "select 1 from usage_entry where content_version_id = %s::uuid and kind = 'render'", (cid,))))
            check("render provenance row", bool(query(
                WS, "select 1 from asset where file like %s and licence = 'lab-owned'", (f"renders/{cid}%",))))
    finally:
        cleanup(cid)
        try:
            execute(WS, "delete from brand where name = %s", (TITLE,))
        except Exception:
            pass

    check("closed cleanly", not FAILURES, FAILURES)
    print("\nCREATOROS SELFTEST " + ("PASSED" if not FAILURES else "FAILED: " + ", ".join(FAILURES)))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    sys.exit(main())
