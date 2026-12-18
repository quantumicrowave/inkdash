"""The day timeline: what the X4 shows by itself, and when it syncs.

Settings hold a list of blocks:

    timeline:
      - {from: "06:00", to: "10:00", dashboards: [review], every: 45}
      - {from: "10:00", to: "06:00", dashboards: [highlights, art], every: 60}

Inside a block its dashboards take turns, `every` minutes each. Each time a dashboard
comes round it shows its next item: the next highlight or artwork, carrying on from day
to day (or, for the Daily Review, from the first one each day). Dashboards whose widgets
don't rotate (weather, reading) always show their own current item. A block whose `to`
equals its `from` lasts all day. Where blocks overlap the first one wins; outside every
block the X4 leaves the screen as it is.

The X4 syncs at the times in device.sync_times; in between it follows the plan built
here from what it already has on its SD card.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from .config import Config


def hhmm(s: str) -> int:
    h, m = str(s).strip().split(":")
    return int(h) * 60 + int(m)


@dataclass
class Block:
    index: int
    start: int  # minutes after midnight
    length: int  # minutes (1440: all day)
    dashboards: list[str]
    every: int  # minutes

    def occurrence(self, t: datetime) -> datetime | None:
        """The start of the occurrence of this block that contains t, if any."""
        for days_back in (0, 1):
            day = (t - timedelta(days=days_back)).replace(hour=0, minute=0, second=0, microsecond=0)
            s = day + timedelta(minutes=self.start)
            if s <= t < s + timedelta(minutes=self.length):
                return s
        return None

    @property
    def visits_per_day(self) -> int:
        """How many times each of its dashboards comes round in one occurrence."""
        return max(1, math.ceil(self.length / (self.every * len(self.dashboards))))


def blocks(cfg: Config) -> list[Block]:
    out = []
    for i, b in enumerate(cfg.timeline):
        try:
            a, z = hhmm(b["from"]), hhmm(b["to"])
        except Exception:
            continue
        dashes = [d for d in b.get("dashboards") or [] if cfg.visible(d)]
        if dashes:
            out.append(Block(i, a, (z - a) % 1440 or 1440, dashes, max(5, int(b.get("every", 60) or 60))))
    return out


@dataclass
class Turn:
    dashboard: str
    visit: int  # how many times it came round before, in this occurrence of the block
    day_visit: int  # the same counted from a fixed day, for rotations that carry on
    block: int


def turn_at(cfg: Config, t: datetime, bl: list[Block] | None = None) -> Turn | None:
    for b in bl if bl is not None else blocks(cfg):
        s = b.occurrence(t)
        if s is None:
            continue
        c = int((t - s).total_seconds() // (b.every * 60))
        n = len(b.dashboards)
        visit = c // n
        return Turn(b.dashboards[c % n], visit, s.date().toordinal() * b.visits_per_day + visit, b.index)
    return None


def item_for(rotates: str | None, turn: Turn, count: int, default: int) -> int:
    if not rotates or count <= 0:
        return default
    v = turn.day_visit if rotates == "continuous" else turn.visit
    return v % count


def changes(cfg: Config, start: datetime, end: datetime) -> list[datetime]:
    """Every moment between start and end when the timeline's choice can change."""
    out: set[datetime] = set()
    for b in blocks(cfg):
        day = (start - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        while day <= end:
            s = day + timedelta(minutes=b.start)
            e = s + timedelta(minutes=b.length)
            t = s
            while t < e and t <= end:
                if t > start:
                    out.add(t)
                t += timedelta(minutes=b.every)
            if start < e <= end:
                out.add(e)
            day += timedelta(days=1)
    return sorted(out)


def sync_times(cfg: Config) -> list[int]:
    times = sorted({hhmm(x) for x in cfg.device.get("sync_times") or ["06:00", "12:00", "18:00"]})
    return times or [360]


def next_sync(cfg: Config, now: datetime, after: int = 1) -> datetime:
    """The `after`-th sync time after now (1: the next one)."""
    times = sync_times(cfg)
    found = 0
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for d in range(0, 3):
        for m in times:
            t = day + timedelta(days=d, minutes=m)
            if t > now + timedelta(seconds=60):
                found += 1
                if found == after:
                    return t
    return now + timedelta(hours=24)


def horizon(cfg: Config, now: datetime) -> datetime:
    """How far ahead the X4 gets a plan: past the sync after next, so one failed sync
    leaves it with something to follow."""
    return min(next_sync(cfg, now, 2) + timedelta(hours=1), now + timedelta(hours=30))
