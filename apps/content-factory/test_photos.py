"""photos.py: ladder order, cool-down, never-paid, all-fail. Fakes only, no network or DB."""
from __future__ import annotations

import pytest

import cloudgen
import photos
import stock

NOW = 1_000_000.0


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    photos.COOLDOWNS.clear()
    monkeypatch.setattr(photos, "_attach_brand", lambda *a: None)
    yield
    photos.COOLDOWNS.clear()


def _stock_ok(monkeypatch):
    monkeypatch.setattr(stock, "search", lambda p, q, k="photo", n=10: [
        {"provider": p, "id": 1, "photographer": "Ann"}])
    monkeypatch.setattr(stock, "import_asset", lambda p, r, brand=None: {
        "asset_id": 7, "file": "x.jpg", "licence": p})


def test_stock_first_and_shape(monkeypatch):
    _stock_ok(monkeypatch)
    got = photos.pick_photo("sunset", brand_id=3, now=NOW)
    assert got == {"asset_id": 7, "source": "pexels", "licence": "pexels", "credit": "Ann"}


def test_ladder_order_falls_to_cloudflare(monkeypatch):
    order = []
    monkeypatch.setitem(photos.LANES, "stock", lambda *a: order.append("stock"))
    monkeypatch.setitem(photos.LANES, "cloudflare",
                        lambda *a: order.append("cloudflare") or {
                            "asset_id": 9, "source": "cloudflare", "licence": "lab-owned", "credit": "AI"})
    got = photos.pick_photo("q", brand_id=1, now=NOW)
    assert order == ["stock", "cloudflare"] and got["asset_id"] == 9


def test_custom_ladder_order(monkeypatch):
    order = []
    monkeypatch.setitem(photos.LANES, "stock", lambda *a: order.append("stock"))
    monkeypatch.setitem(photos.LANES, "cloudflare", lambda *a: order.append("cloudflare"))
    photos.pick_photo("q", brand_id=1, ladder=["cloudflare", "stock"], now=NOW)
    assert order == ["cloudflare", "stock"]


def test_429_sets_cooldown_and_skips(monkeypatch):
    calls = []

    def boom(p, q, k="photo", n=10):
        calls.append(p)
        raise stock.StockRequestError(f"{p} search failed with HTTP 429")

    monkeypatch.setattr(stock, "search", boom)
    assert photos.pick_photo("q", brand_id=1, ladder=["stock"], now=NOW) is None
    assert calls == ["pexels", "pixabay"]
    assert photos.COOLDOWNS["pexels"] == NOW + photos.COOLDOWN_SECONDS
    calls.clear()
    assert photos.pick_photo("q", brand_id=1, ladder=["stock"], now=NOW + 60) is None
    assert calls == []  # both cooling: not called
    photos.pick_photo("q", brand_id=1, ladder=["stock"], now=NOW + photos.COOLDOWN_SECONDS + 1)
    assert calls == ["pexels", "pixabay"]  # expired: tried again


def test_injected_cooldowns_isolated(monkeypatch):
    _stock_ok(monkeypatch)
    book = {"pexels": NOW + 100}
    got = photos.pick_photo("q", brand_id=1, now=NOW, cooldowns=book)
    assert got["source"] == "pixabay" and photos.COOLDOWNS == {}


def test_cloudflare_quota_cooldown(monkeypatch):
    monkeypatch.setattr(cloudgen, "configured", lambda lane: True)
    n = []

    def cf(*a, **k):
        n.append(1)
        raise cloudgen.CloudError("cloudflare: HTTP 429 (quota exhausted or bad request)")

    monkeypatch.setattr(cloudgen, "cloudflare_image", cf)
    assert photos.pick_photo("q", brand_id=1, ladder=["cloudflare"], now=NOW) is None
    assert photos.pick_photo("q", brand_id=1, ladder=["cloudflare"], now=NOW + 5) is None
    assert len(n) == 1


def test_cloudflare_skipped_without_keys(monkeypatch):
    monkeypatch.setattr(cloudgen, "configured", lambda lane: False)
    monkeypatch.setattr(cloudgen, "cloudflare_image",
                        lambda *a, **k: pytest.fail("must not be called"))
    assert photos.pick_photo("q", brand_id=1, ladder=["cloudflare"], now=NOW) is None


@pytest.mark.parametrize("name", ["comfyui", "kling_kie", "fal_video", "replicate_video"])
def test_paid_or_forbidden_never_called(monkeypatch, name):
    monkeypatch.setitem(photos.LANES, name, lambda *a: pytest.fail(f"{name} was called"))
    assert photos.is_paid(name)
    assert photos.pick_photo("q", brand_id=1, ladder=[name], now=NOW) is None


def test_all_fail_returns_none(monkeypatch):
    def unavailable(*a, **k):
        raise stock.StockUnavailable("pexels", ["K"])

    monkeypatch.setattr(stock, "search", unavailable)
    monkeypatch.setattr(cloudgen, "configured", lambda lane: False)
    assert photos.pick_photo("q", brand_id=1, now=NOW) is None
    assert photos.pick_photo("   ", brand_id=1, now=NOW) is None


def test_broken_lane_does_not_raise(monkeypatch):
    monkeypatch.setitem(photos.LANES, "stock", lambda *a: 1 / 0)
    assert photos.pick_photo("q", brand_id=1, ladder=["stock"], now=NOW) is None



def test_pick_stock_prefers_sharp_portrait():
    import photos
    rows = [{"id": 1, "width": 6000, "height": 800}, {"id": 2, "width": 1200, "height": 1800},
            {"id": 3, "width": 900, "height": 1200}]
    assert photos.pick_stock(rows)["id"] == 2
    assert photos.pick_stock([{"id": 9, "width": 0, "height": 0}])["id"] == 9
