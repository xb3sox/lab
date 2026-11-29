"""Public media URLs for Buffer via Cloudflare R2 (S3 API, SigV4 with the stdlib + httpx).

Buffer has no upload API: it fetches each image/video from a public URL at publish time.
The lab's media disk is private (Tailscale-only), so an approved post's files are copied to an
R2 bucket with public access, and Buffer gets those URLs. Nothing comes *in* through R2; the lab
only uploads. Off (and the Telegram hand-off stays) until every R2_* variable is set.

Env (compose/apps/content-factory/.env, owner-created, free tier):
* ``R2_ACCOUNT_ID``, ``R2_ACCESS_KEY_ID``, ``R2_SECRET_ACCESS_KEY`` -- an R2 API token (Object Read & Write,
  one bucket);
* ``R2_BUCKET`` -- the bucket name;
* ``R2_PUBLIC_BASE`` -- its public URL (r2.dev subdomain or custom domain), e.g. ``https://pub-xxx.r2.dev``.

Off unless the owner also sets ``PUBLISH_MEDIA_VIA=r2`` (``switched_on``): media posts go to the
owner's Telegram by default (AGENTS.md). Keys are content-addressed (``<sha256-16>/<name>``), so a re-publish reuses the same object and URL.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import mimetypes
import os
import pathlib
from urllib.parse import quote

import httpx

ENV = ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET", "R2_PUBLIC_BASE")
TIMEOUT_S = 60.0
MAX_BYTES = 200 * 1024 * 1024


class PublicMediaError(RuntimeError):
    pass


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def enabled() -> bool:
    return all(_env(n) for n in ENV)


def switched_on() -> bool:
    """The owner's explicit choice to let Buffer post media itself (default: Telegram hand-off)."""
    return _env("PUBLISH_MEDIA_VIA").lower() == "r2" and enabled()


def object_key(path: pathlib.Path, data: bytes) -> str:
    return f"{hashlib.sha256(data).hexdigest()[:16]}/{path.name}"


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def signed_put(*, account: str, access_key: str, secret: str, bucket: str, key: str, body: bytes,
               content_type: str, now: dt.datetime | None = None) -> tuple[str, dict]:
    """(url, headers) for an AWS SigV4 PUT to R2 (region ``auto``, service ``s3``). Pure: testable."""
    return signed_request("PUT", account=account, access_key=access_key, secret=secret, bucket=bucket,
                          key=key, body=body, content_type=content_type, now=now)


def signed_request(method: str, *, account: str, access_key: str, secret: str, bucket: str, key: str,
                   body: bytes = b"", content_type: str = "application/octet-stream",
                   now: dt.datetime | None = None) -> tuple[str, dict]:
    now = now or dt.datetime.now(dt.timezone.utc)
    amz_date, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    host = f"{account}.r2.cloudflarestorage.com"
    uri = "/" + quote(bucket, safe="") + "/" + "/".join(quote(part, safe="") for part in key.split("/"))
    payload_hash = hashlib.sha256(body).hexdigest()
    headers = {"content-type": content_type, "host": host, "x-amz-content-sha256": payload_hash,
               "x-amz-date": amz_date}
    signed = ";".join(sorted(headers))
    canonical = "\n".join([method, uri, "", "".join(f"{k}:{headers[k]}\n" for k in sorted(headers)),
                           signed, payload_hash])
    scope = f"{day}/auto/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = _sign(_sign(_sign(_sign(("AWS4" + secret).encode(), day), "auto"), "s3"), "aws4_request")
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["authorization"] = (f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
                                f"SignedHeaders={signed}, Signature={signature}")
    return f"https://{host}{uri}", headers


IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif")
VIDEO_EXT = (".mp4", ".mov", ".webm")


def supported(path: pathlib.Path) -> bool:
    """Only images and videos go to Buffer (an audio bed or a PDF never does)."""
    return pathlib.Path(path).suffix.lower() in IMAGE_EXT + VIDEO_EXT


def _creds() -> dict:
    return {"account": _env("R2_ACCOUNT_ID"), "access_key": _env("R2_ACCESS_KEY_ID"),
            "secret": _env("R2_SECRET_ACCESS_KEY"), "bucket": _env("R2_BUCKET")}


def delete(key: str, client: httpx.Client | None = None) -> None:
    """Remove one uploaded object (rollback after a partial multi-file upload). Best effort."""
    if not enabled():
        return
    url, headers = signed_request("DELETE", key=key, **_creds())
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT_S)
    try:
        client.delete(url, headers=headers)
    except httpx.HTTPError:
        pass
    finally:
        if own:
            client.close()


def key_of(url: str) -> str:
    """Object key from a public URL made by ``upload``."""
    from urllib.parse import unquote
    base = _env("R2_PUBLIC_BASE").rstrip("/") + "/"
    return unquote(url[len(base):]) if url.startswith(base) else ""


def upload(path: pathlib.Path, client: httpx.Client | None = None) -> str:
    """Upload one media file and return its public URL. Raises PublicMediaError (safe message)."""
    if not enabled():
        raise PublicMediaError("public media is not configured")
    path = pathlib.Path(path)
    data = path.read_bytes()
    if len(data) > MAX_BYTES:
        raise PublicMediaError(f"{path.name} is too large for public media")
    key = object_key(path, data)
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    url, headers = signed_put(key=key, body=data, content_type=ctype, **_creds())
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT_S)
    try:
        r = client.put(url, content=data, headers=headers)
    except httpx.HTTPError as e:
        raise PublicMediaError(f"upload failed ({type(e).__name__})") from None
    finally:
        if own:
            client.close()
    if r.status_code not in (200, 201):
        raise PublicMediaError(f"upload failed with HTTP {r.status_code}")
    return _env("R2_PUBLIC_BASE").rstrip("/") + "/" + "/".join(quote(p, safe="") for p in key.split("/"))
