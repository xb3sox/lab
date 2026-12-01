"""Server-side client for the private Postiz Compose service."""

import http.client
import json
import os
from datetime import datetime, timedelta, timezone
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


def _request(method: str, path: str, body: dict | None = None):
    key = os.environ.get("POSTIZ_API_KEY", "").strip()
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
