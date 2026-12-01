"""Server-side client for the private Postiz Compose service."""

import http.client
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

PROVIDER_NETWORKS = {
    "x": "twitter",
    "linkedin": "linkedin",
    "linkedin-page": "linkedin",
    "facebook": "facebook",
    "instagram": "instagram",
    "instagram-standalone": "instagram",
}


class PostizError(RuntimeError):
    pass


class PostizSubmissionUnknown(PostizError):
    pass


def _api_key() -> str:
    return os.environ.get("POSTIZ_API_KEY", "").strip()


def configured() -> bool:
    return bool(_api_key())


def _request(method: str, path: str, body: dict | None = None):
    key = _api_key()
    if not key:
        raise PostizError("Configure the Postiz workspace API key first.")

    # The Compose address is fixed. Never forward the key through redirects.
    connection = http.client.HTTPConnection("postiz", 5000, timeout=5)
    headers = {"Authorization": key}
    if body is not None:
        headers["Content-Type"] = "application/json"
    try:
        connection.request(method, f"/api/public/v1/{path}", body=json.dumps(body) if body else None,
                           headers=headers)
        response = connection.getresponse()
        if response.status in (401, 403):
            raise PostizError("Postiz rejected the workspace API key.")
        if response.status not in (200, 201):
            raise ValueError("unexpected Postiz response")
        return json.loads(response.read(1024 * 1024))
    except (OSError, ValueError, http.client.HTTPException):
        if method == "POST":
            raise PostizSubmissionUnknown("Check Postiz before sending this post again.") from None
        raise PostizError("Postiz channel discovery is unavailable.") from None
    finally:
        connection.close()


def list_channels() -> list[dict[str, str]]:
    data = _request("GET", "integrations")
    if not isinstance(data, list):
        raise PostizError("Postiz returned an invalid channel list.")
    return [
        {"id": row["id"], "service": row["identifier"], "name": row["name"]}
        for row in data
        if isinstance(row, dict)
        and row.get("disabled") is False
        and all(isinstance(row.get(field), str) and row[field] for field in ("id", "identifier", "name"))
    ]


def upload_media(path: Path) -> dict[str, str]:
    """Stream a local attachment to the private Postiz upload endpoint."""
    import httpx

    key = _api_key()
    if not key:
        raise PostizError("Configure the Postiz workspace API key first.")
    try:
        with path.open("rb") as file, httpx.Client(timeout=30, trust_env=False, follow_redirects=False) as client:
            with client.stream(
                "POST", "http://postiz:5000/api/public/v1/upload",
                headers={"Authorization": key}, files={"file": (path.name, file)},
            ) as response:
                response.raise_for_status()
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 1024 * 1024:
                        raise ValueError("oversized Postiz response")
                data = json.loads(raw)
    except (OSError, ValueError, httpx.HTTPError):
        raise PostizError("Postiz could not upload the approved attachment.") from None
    if not isinstance(data, dict) or not all(isinstance(data.get(key), str) and data[key] for key in ("id", "path")):
        raise PostizError("Postiz did not return an uploaded attachment.")
    return {"id": data["id"], "path": data["path"]}


def create_post(account_id: str, identifier: str, text: str, images: list[dict]) -> str:
    """Submit one due publication. A provider ID means accepted, not published."""
    settings = {"__type": identifier}
    if identifier in ("instagram", "instagram-standalone"):
        settings["post_type"] = "post"
    if identifier == "x":
        settings["who_can_reply_post"] = "everyone"
    data = _request("POST", "posts", {
        "type": "now",
        "date": datetime.now(timezone.utc).isoformat(),
        "shortLink": False,
        "tags": [],
        "posts": [{
            "integration": {"id": account_id},
            "settings": settings,
            "value": [{"content": text, "image": images}],
        }],
    })
    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
        post_id = data[0].get("postId")
        if data[0].get("integration") == account_id and isinstance(post_id, str) and post_id:
            return post_id
    raise PostizSubmissionUnknown("Check Postiz before sending this post again.")


def get_status(post_id: str, accepted_at: datetime) -> str:
    """Read the scheduled window around the original immediate submission."""
    window = timedelta(hours=1)
    query = urlencode({
        "startDate": (accepted_at - window).isoformat(),
        "endDate": (accepted_at + window).isoformat(),
    })
    data = _request("GET", f"posts?{query}")
    posts = data.get("posts") if isinstance(data, dict) else None
    if not isinstance(posts, list):
        raise PostizError("Postiz status is unavailable.")
    for row in posts:
        if isinstance(row, dict) and row.get("id") == post_id:
            return {"PUBLISHED": "published", "ERROR": "failed", "QUEUE": "processing"}.get(
                str(row.get("state")), "unknown"
            )
    raise PostizError("Postiz did not return the submitted post.")
