from datetime import date, datetime

import pytest
from pydantic import ValidationError

import brandplan
from brandplan import BrandPlan, is_blackout, parse_plan


def test_defaults():
    p = parse_plan({})
    assert p.pillars == [] and p.networks == [] and p.per_day == 0
    assert p.mix == {"design": 70, "reel": 20, "text": 10}
    assert p.max_queue == 10 and p.autopilot is False and p.dry_run is True
    assert p.tier == "free" and p.monthly_budget_usd == 0
    assert parse_plan(None) == p


def test_mix_must_sum_100():
    with pytest.raises(ValidationError):
        BrandPlan(mix={"design": 50, "reel": 20, "text": 10})
    with pytest.raises(ValidationError):
        BrandPlan(mix={"design": 100, "reel": 0})
    with pytest.raises(ValidationError):
        BrandPlan(mix={"design": 110, "reel": -10, "text": 0})
    assert BrandPlan(mix={"design": 0, "reel": 0, "text": 100}).mix["text"] == 100


def test_bad_network():
    with pytest.raises(ValidationError):
        BrandPlan(networks=["myspace"])


def test_networks_dedup():
    assert BrandPlan(networks=["linkedin", "twitter", "linkedin"]).networks == ["linkedin", "twitter"]


def test_pillars_limits_and_strip():
    assert BrandPlan(pillars=["  a  ", "b"]).pillars == ["a", "b"]
    with pytest.raises(ValidationError):
        BrandPlan(pillars=["x"] * 6)
    with pytest.raises(ValidationError):
        BrandPlan(pillars=["   "])
    with pytest.raises(ValidationError):
        BrandPlan(pillars=["x" * 61])


def test_buffer_channels():
    ok = BrandPlan(networks=["linkedin"], buffer_channels={"linkedin": "abc_12-3"})
    assert ok.buffer_channels == {"linkedin": "abc_12-3"}
    with pytest.raises(ValidationError):
        BrandPlan(networks=["linkedin"], buffer_channels={"linkedin": "bad id!"})
    with pytest.raises(ValidationError):
        BrandPlan(networks=["linkedin"], buffer_channels={"linkedin": "x" * 65})
    with pytest.raises(ValidationError):
        BrandPlan(networks=["linkedin"], buffer_channels={"twitter": "abc"})


def test_numeric_bounds():
    for bad in ({"per_day": 6}, {"per_day": -1}, {"max_queue": 0}, {"max_queue": 51},
                {"monthly_budget_usd": -1}, {"monthly_budget_usd": 1001}, {"tier": "gold"}):
        with pytest.raises(ValidationError):
            BrandPlan(**bad)


def test_blackout_parsing():
    p = BrandPlan(blackout=["2026-12-25", " 2026-12-31 ", "2026-12-25"])
    assert p.blackout == ["2026-12-25", "2026-12-31"]
    for bad in ("25-12-2026", "2026-13-01", "2026-02-30", "tomorrow"):
        with pytest.raises(ValidationError):
            BrandPlan(blackout=[bad])
    with pytest.raises(ValidationError):
        BrandPlan(blackout=[f"2027-01-{i:02d}" for i in range(1, 29)] * 3)


def test_is_blackout():
    p = BrandPlan(blackout=["2026-12-25"])
    assert is_blackout(p, date(2026, 12, 25))
    assert is_blackout(p, datetime(2026, 12, 25, 9, 30))
    assert is_blackout(p, "2026-12-25")
    assert not is_blackout(p, date(2026, 12, 26))
    assert is_blackout({"blackout": ["2026-12-25"]}, "2026-12-25")


def test_roundtrip_dump():
    p = BrandPlan(networks=["linkedin"], per_day=2)
    assert parse_plan(p.model_dump()) == p
    assert brandplan.NETWORKS[0] == "linkedin"


def test_facebook_is_a_network():
    assert BrandPlan(networks=["facebook"], buffer_channels={"facebook": "abc"}).networks == ["facebook"]


def test_facts_are_kept_and_bounded():
    assert BrandPlan(facts=["  500 shops  use us ", ""]).facts == ["500 shops use us"]
    with pytest.raises(ValidationError):
        BrandPlan(facts=["x" * 161])
