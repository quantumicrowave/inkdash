"""Sky: sunrise and sunset, day length, golden hour, the moon. Worked out from the place and
the date (NOAA's solar equations, a mean synodic month): no network, so the X4 can be given
the coming days in advance."""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

from ..plugins import Widget, clock, midnights, register

SYNODIC = 29.530588853
NEW_MOON = datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc)  # a known new moon
PHASES = [  # (age in days up to, name, Material Design icon)
    (1.0, "New moon", "moon-new"), (6.4, "Waxing crescent", "moon-waxing-crescent"),
    (8.4, "First quarter", "moon-first-quarter"), (13.8, "Waxing gibbous", "moon-waxing-gibbous"),
    (15.8, "Full moon", "moon-full"), (21.1, "Waning gibbous", "moon-waning-gibbous"),
    (23.1, "Last quarter", "moon-last-quarter"), (28.5, "Waning crescent", "moon-waning-crescent"),
    (SYNODIC + 1, "New moon", "moon-new"),
]
SEASONS = [(3, 20, "Spring equinox"), (6, 21, "Summer solstice"), (9, 22, "Autumn equinox"),
           (12, 21, "Winter solstice")]


def _solar(day: date, lon: float, lat: float, elevation: float) -> tuple[float | None, float | None]:
    """UTC minutes after midnight when the sun is at `elevation` degrees, rising and setting
    (None: it never gets there that day)."""
    g = 2 * math.pi / 365 * (day.timetuple().tm_yday - 1)
    eq = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                   - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    dec = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
           + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    la = math.radians(lat)
    cos_h = (math.sin(math.radians(elevation)) - math.sin(la) * math.sin(dec)) / (math.cos(la) * math.cos(dec))
    if not -1 <= cos_h <= 1:
        return None, None
    h = math.degrees(math.acos(cos_h))
    return 720 - 4 * (lon + h) - eq, 720 - 4 * (lon - h) - eq


def sun_day(day: date, lat: float, lon: float, tz) -> dict:
    def at(m):
        if m is None:
            return None
        return (datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + timedelta(minutes=m)).astimezone(tz)

    rise, sset = (at(m) for m in _solar(day, lon, lat, -0.833))
    _, golden = (at(m) for m in _solar(day, lon, lat, 6.0))
    return {"rise": rise, "set": sset, "golden": golden,
            "length": (sset - rise).total_seconds() / 60 if rise and sset else None}


def moon(t: datetime) -> dict:
    age = ((t - NEW_MOON).total_seconds() / 86400) % SYNODIC
    name, icon = next((n, i) for limit, n, i in PHASES if age < limit)
    lit = (1 - math.cos(2 * math.pi * age / SYNODIC)) / 2
    full = t + timedelta(days=(SYNODIC / 2 - age) % SYNODIC)
    new = t + timedelta(days=(SYNODIC - age) % SYNODIC)
    return {"age": age, "name": name, "icon": icon, "lit": lit, "next_full": full, "next_new": new}


def draw_moon(c, cx: float, cy: float, r: float, age: float) -> None:
    """The moon as it looks: the lit part white, the dark part dark gray, row by row."""
    k = math.cos(2 * math.pi * age / SYNODIC)  # 1 at new moon, -1 at full
    waxing = age < SYNODIC / 2
    dark = 85 if c.gray4 else 0
    for i in range(int(-r), int(r) + 1):
        half = math.sqrt(max(0.0, r * r - i * i))
        t = k * half
        lit = (t, half) if waxing else (-half, -t)
        y = cy + i
        c.draw.line((cx - half, y, cx + half, y), fill=dark)
        if lit[1] > lit[0]:
            c.draw.line((cx + lit[0], y, cx + lit[1], y), fill=255)
    c.draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=0, width=2)


def next_season(today: date) -> tuple[str, int]:
    for year in (today.year, today.year + 1):
        for m, d, name in SEASONS:
            day = date(year, m, d)
            if day >= today:
                return name, (day - today).days
    return "", 0


def _hm(minutes: float) -> str:
    h, m = divmod(round(minutes), 60)
    return f"{h} h {m:02d} min"


@register
class Sky(Widget):
    name = "sky"
    title = "Sky"
    description = "Sunrise and sunset, day length and how it's changing, golden hour, and the moon. Needs no network."
    options = {
        "place": {"default": {}, "type": "dict", "help": "{name, latitude, longitude}"},
    }
    ttl = 86400

    def place(self, ctx) -> dict:
        p = self.opts.get("place")
        return p if isinstance(p, dict) and p.get("latitude") is not None else ctx.location

    async def fetch(self, ctx):
        p = self.place(ctx)
        if p.get("latitude") is None:
            raise ValueError("choose a place in the dashboard's settings")
        return {"lat": float(p["latitude"]), "lon": float(p["longitude"]), "name": p.get("name", "")}

    def stamp(self, ctx):
        return ctx.now.date().isoformat()

    def changes(self, start, end):
        return midnights(start, end)

    def draw(self, c, data, ctx):
        now, tz = ctx.now, ctx.now.tzinfo
        today = now.date()
        sun = sun_day(today, data["lat"], data["lon"], tz)
        before = sun_day(today - timedelta(days=1), data["lat"], data["lon"], tz)
        mo = moon(now)
        tw = ctx.clock12
        gray = 85 if c.gray4 else 0
        half = c.w * 0.56 if c.w > c.h else c.w
        # the sun: rise and set large, then the day's length and golden hour
        big = min(c.h * 0.16, half * 0.13, 64)
        rows = [("weather-sunset-up", sun["rise"]), ("weather-sunset-down", sun["set"])]
        for i, (ic, t) in enumerate(rows):
            y = c.h * (0.17 + 0.24 * i)
            c.icon(ic, (big * 0.7, y), size=big * 1.2)
            c.text((big * 1.6, y), clock(t, tw) if t else "—", size=big, weight="bold", anchor="lm")
        y = c.h * 0.64
        small = max(15, min(24, big * 0.42))
        if sun["length"]:
            delta = sun["length"] - before["length"] if before["length"] else 0
            trend = (f"{abs(round(delta))} min {'longer' if delta > 0 else 'shorter'} than yesterday"
                     if round(delta) else "about as long as yesterday")
            c.text((0, y), f"{_hm(sun['length'])} of daylight", size=small * 1.15, weight="medium", anchor="lm",
                   max_width=half - 10)
            c.text((0, y + small * 1.5), trend, size=small, anchor="lm", fill=gray, max_width=half - 10)
        if sun["golden"] and sun["set"]:
            c.icon("camera-outline", (small * 0.6, y + small * 3.3), size=small * 1.2, anchor="mm")
            c.text((small * 1.5, y + small * 3.3), f"Golden hour {clock(sun['golden'], tw)}–{clock(sun['set'], tw)}",
                   size=small, anchor="lm", max_width=half - small * 1.6)
        # the moon, and the next season
        if c.w > c.h:
            x0, w = half + 10, c.w - half - 10
            c.line((half - 4, c.h * 0.06, half - 4, c.h * 0.94), fill=gray)
        else:
            x0, w = 0, c.w
        cx = x0 + w / 2
        msz = min(w * 0.38, c.h * 0.32, 130)
        draw_moon(c, cx, c.h * 0.22, msz * 0.42, mo["age"])
        c.text((cx, c.h * 0.22 + msz * 0.62), mo["name"], size=small * 1.15, weight="medium", anchor="mm",
               max_width=w)
        c.text((cx, c.h * 0.22 + msz * 0.62 + small * 1.5), f"{round(mo['lit'] * 100)}% lit", size=small,
               anchor="mm", fill=gray)
        y = c.h * 0.72
        full = mo["next_full"].astimezone(tz)
        new = mo["next_new"].astimezone(tz)
        nxt = sorted([(full, "Full moon"), (new, "New moon")])[0]
        days = (nxt[0].date() - today).days
        c.text((cx, y), f"{nxt[1]} {'today' if days == 0 else 'tomorrow' if days == 1 else nxt[0].strftime('%a %-d %b')}",
               size=small, anchor="mm", max_width=w)
        season, sdays = next_season(today)
        if season:
            c.text((cx, y + small * 1.7), f"{season} {'today' if sdays == 0 else f'in {sdays} days'}",
                   size=small, anchor="mm", fill=gray, max_width=w)
