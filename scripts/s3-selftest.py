"""Minimal S3 SigV4 self-test for the local Garage endpoint (stdlib only, no boto3).

Proves the S3 write/read/delete path, which no application uses yet.

Run inside a container on core_edge (content-factory has python + httpx, but this needs only stdlib):
  docker cp scripts/s3-selftest.py content-factory:/tmp/s3-selftest.py
  docker exec -e GARAGE_KEY_ID=... -e GARAGE_SECRET_KEY=... content-factory python /tmp/s3-selftest.py [bucket]

Env: GARAGE_ENDPOINT (default http://garage:3900), GARAGE_REGION (default garage), bucket arg (default apps).
Exit 0 = PASS. Secrets are never printed.
"""
import hashlib
import hmac
import os
import sys
import time
import urllib.request
import urllib.error

ENDPOINT = os.environ.get("GARAGE_ENDPOINT", "http://garage:3900").rstrip("/")
REGION = os.environ.get("GARAGE_REGION", "garage")
SERVICE = "s3"
KEY_ID = os.environ["GARAGE_KEY_ID"]
SECRET = os.environ["GARAGE_SECRET_KEY"]
BUCKET = sys.argv[1] if len(sys.argv) > 1 else "apps"
HOST = ENDPOINT.split("://", 1)[1]


def sign(method, path, payload=b"", query=""):
    amz_date = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    datestamp = amz_date[:8]
    payload_hash = hashlib.sha256(payload).hexdigest()
    canonical_headers = f"host:{HOST}\nx-amz-content-sha256:{payload_hash}\nx-amz-date:{amz_date}\n"
    signed_headers = "host;x-amz-content-sha256;x-amz-date"
    canonical_request = "\n".join([method, path, query, canonical_headers, signed_headers, payload_hash])
    scope = f"{datestamp}/{REGION}/{SERVICE}/aws4_request"
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256", amz_date, scope,
        hashlib.sha256(canonical_request.encode()).hexdigest(),
    ])
    k = ("AWS4" + SECRET).encode()
    for part in (datestamp, REGION, SERVICE, "aws4_request"):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(k, string_to_sign.encode(), hashlib.sha256).hexdigest()
    auth = (f"AWS4-HMAC-SHA256 Credential={KEY_ID}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}")
    return {
        "Authorization": auth,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }


def call(method, path, payload=b"", query=""):
    headers = sign(method, path, payload, query)
    url = ENDPOINT + path + (("?" + query) if query else "")
    req = urllib.request.Request(url, data=payload or None, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


key = f"selftest/{int(time.time())}.txt"
body = b"garage s3 selftest\n"
dirs = [(f"/{BUCKET}", "PUT"), (f"/{BUCKET}/{key}", "PUT"), (f"/{BUCKET}/{key}", "GET"), (f"/{BUCKET}/{key}", "DELETE")]
ok = True
for path, method in dirs:
    st, resp = call(method, path, body if method == "PUT" and path.endswith(".txt") else b"")
    label = f"{method} {path}"
    if method == "GET":
        good = st == 200 and resp == body
    elif method == "PUT" and path == f"/{BUCKET}":
        # creating a bucket we already own answers 409 BucketAlreadyOwnedByYou: that is success
        good = st in (200, 204) or (st == 409 and b"BucketAlreadyOwnedByYou" in resp)
    elif method == "PUT":
        good = st in (200, 204)
    else:
        good = st in (200, 204)
    print(f"{'PASS' if good else 'FAIL'} {label} -> {st}" + ("" if good else f" {resp[:160]!r}"))
    ok = ok and good

print("S3 SELFTEST " + ("PASSED" if ok else "FAILED"))
sys.exit(0 if ok else 1)
