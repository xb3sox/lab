"""Server-side client for the private Postiz Compose service."""

import http.client
import json
import os


class PostizError(RuntimeError):
    pass


def list_channels() -> list[dict[str, str]]:
    key = os.environ.get("POSTIZ_API_KEY", "").strip()
    if not key:
        raise PostizError("Configure the Postiz workspace API key first.")

    # The Compose address is fixed. Never forward the key through redirects.
    connection = http.client.HTTPConnection("postiz", 5000, timeout=5)
    try:
        connection.request("GET", "/api/public/v1/integrations", headers={"Authorization": key})
        response = connection.getresponse()
        if response.status in (401, 403):
            raise PostizError("Postiz rejected the workspace API key.")
        if response.status != 200:
            raise PostizError("Postiz channel discovery is unavailable.")
        data = json.loads(response.read(1024 * 1024))
    except (OSError, ValueError, http.client.HTTPException):
        raise PostizError("Postiz channel discovery is unavailable.") from None
    finally:
        connection.close()

    if not isinstance(data, list):
        raise PostizError("Postiz returned an invalid channel list.")
    return [
        {"id": row["id"], "service": row["identifier"], "name": row["name"]}
        for row in data
        if isinstance(row, dict)
        and row.get("disabled") is False
        and all(isinstance(row.get(field), str) and row[field] for field in ("id", "identifier", "name"))
    ]
