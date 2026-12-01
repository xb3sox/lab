"""Per-brand content plan (autopilot settings): pure validation, no I/O."""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Network = Literal["linkedin", "twitter", "instagram", "facebook", "tiktok", "youtube", "pinterest"]
NETWORKS: tuple[str, ...] = ("linkedin", "twitter", "instagram", "facebook", "tiktok", "youtube", "pinterest")
_CHANNEL_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MIX_KEYS = ("design", "reel", "text")


class BrandPlan(BaseModel):
    pillars: list[str] = Field(default_factory=list, max_length=5)
    networks: list[Network] = Field(default_factory=list)
    buffer_channels: dict[str, str] = Field(default_factory=dict)
    postiz_channels: dict[str, str] = Field(default_factory=dict)
    per_day: int = Field(0, ge=0, le=5)
    mix: dict[str, int] = Field(default_factory=lambda: {"design": 70, "reel": 20, "text": 10})
    max_queue: int = Field(10, ge=1, le=50)
    autopilot: bool = False
    dry_run: bool = True
    blackout: list[str] = Field(default_factory=list, max_length=60)
    tier: Literal["local", "free", "paid"] = "free"
    monthly_budget_usd: float = Field(0.0, ge=0, le=1000)
    # True statements with numbers the writer may use (anything else with a % is refused).
    facts: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("facts")
    @classmethod
    def _facts(cls, v: list[str]) -> list[str]:
        out = [" ".join(str(f).split()) for f in v if str(f).strip()]
        for f in out:
            if len(f) > 160:
                raise ValueError("each fact must be 160 characters or fewer")
        return out

    @field_validator("pillars")
    @classmethod
    def _pillars(cls, v: list[str]) -> list[str]:
        out = [str(p).strip() for p in v]
        for p in out:
            if not 1 <= len(p) <= 60:
                raise ValueError("each pillar must be 1-60 characters")
        return out

    @field_validator("networks")
    @classmethod
    def _networks(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(v))

    @field_validator("mix")
    @classmethod
    def _mix(cls, v: dict[str, int]) -> dict[str, int]:
        if set(v) != set(MIX_KEYS):
            raise ValueError("mix needs exactly design, reel and text")
        for k, n in v.items():
            if not 0 <= n <= 100:
                raise ValueError(f"mix {k} must be 0-100")
        if sum(v.values()) != 100:
            raise ValueError("mix must add up to 100")
        return {k: v[k] for k in MIX_KEYS}

    @field_validator("blackout")
    @classmethod
    def _blackout(cls, v: list[str]) -> list[str]:
        out = []
        for d in v:
            d = str(d).strip()
            if not _DATE_RE.match(d):
                raise ValueError(f"blackout date {d[:12]!r} must be YYYY-MM-DD")
            try:
                datetime.strptime(d, "%Y-%m-%d")
            except ValueError:
                raise ValueError(f"blackout date {d!r} is not a real date")
            out.append(d)
        return list(dict.fromkeys(out))

    @model_validator(mode="after")
    def _channels(self):
        if self.buffer_channels.keys() & self.postiz_channels.keys():
            raise ValueError("Choose one publishing channel per network.")
        for provider, channels in (("Buffer", self.buffer_channels), ("Postiz", self.postiz_channels)):
            for net, cid in channels.items():
                if net not in self.networks:
                    raise ValueError(f"channel set for {net!r}, which is not an enabled network")
                if not _CHANNEL_RE.fullmatch(cid):
                    raise ValueError(f"{provider} channel id for {net} must be 1-64 letters, digits, - or _")
        return self


def parse_plan(raw: dict | None) -> BrandPlan:
    """Validate a raw dict (e.g. the stored jsonb); {} or None gives the defaults."""
    return BrandPlan.model_validate(raw or {})


def is_blackout(plan: BrandPlan | dict, day: date | datetime | str) -> bool:
    """True when `day` is listed in the plan's blackout dates."""
    if isinstance(plan, dict):
        plan = parse_plan(plan)
    if isinstance(day, datetime):
        day = day.date()
    key = day.isoformat() if isinstance(day, date) else str(day)[:10]
    return key in plan.blackout
