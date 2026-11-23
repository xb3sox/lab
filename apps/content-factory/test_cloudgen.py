"""cloudgen: fail-closed lanes, request shape, error mapping (all HTTP mocked; no real calls)."""
from __future__ import annotations

import base64
import json

import httpx
import pytest

import cloudgen

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16
WEBM = b"\x1aE\xdf\xa3" + b"0" * 16


@pytest.fixture
def cf_env(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct123")
    monkeypatch.setenv("CLOUDFLARE_AI_TOKEN", "decoy-token")


def test_unconfigured_names_env_vars_never_values(monkeypatch):
    monkeypatch.delenv("CLOUDFLARE_AI_TOKEN", raising=False)
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct123")
    with pytest.raises(cloudgen.CloudUnavailable) as e:
        cloudgen.cloudflare_image("x", seed=1)
    assert "CLOUDFLARE_AI_TOKEN" in str(e.value) and "acct123" not in str(e.value)


def test_cloudflare_request_and_decode(cf_env):
    seen = {}

    def handler(req: httpx.Request):
        seen["url"], seen["auth"], seen["body"] = str(req.url), req.headers["authorization"], json.loads(req.content)
        return httpx.Response(200, json={"success": True, "result": {"image": base64.b64encode(PNG).decode()}})
    data, ext = cloudgen.cloudflare_image("a mug", seed=7, steps=20, client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert data == PNG and ext == ".png"
    assert seen["url"].endswith("/accounts/acct123/ai/run/@cf/black-forest-labs/flux-1-schnell")
    assert "?" not in seen["url"] and seen["auth"] == "Bearer decoy-token"
    assert seen["body"] == {"prompt": "a mug", "steps": 8, "seed": 7}      # steps clamped to the max


def test_cloudflare_quota_error_is_typed(cf_env):
    c = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(429, json={"errors": []})))
    with pytest.raises(cloudgen.CloudError, match="429"):
        cloudgen.cloudflare_image("x", seed=1, client=c)


def test_hf_flow_upload_call_stream_download(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "decoy")
    calls = []

    def handler(req: httpx.Request):
        calls.append(req.url.path)
        if req.url.path.endswith("/upload"):
            return httpx.Response(200, json=["/tmp/gradio/ref.png"])
        if req.method == "POST":
            body = json.loads(req.content)
            assert body["data"][2]["path"] == "/tmp/gradio/ref.png" and body["data"][8] == 5
            return httpx.Response(200, json={"event_id": "ev1"})
        if req.url.path.endswith("/ev1"):
            return httpx.Response(200, text='event: complete\ndata: [{"video": {"url": "https://x.hf.space/file=o.webm"}}, 5]\n')
        return httpx.Response(200, content=WEBM)
    data, ext = cloudgen.hf_image_to_video(PNG, "ref.png", "dolly in", seed=5,
                                           client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert ext == ".webm" and len(calls) == 4


def test_hf_space_error_event(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "decoy")
    with pytest.raises(cloudgen.CloudError, match="space returned an error"):
        cloudgen._sse_result("event: error\ndata: null\n")


def test_unknown_payload_is_refused():
    with pytest.raises(cloudgen.CloudError):
        cloudgen._sniff(b"<html>")
