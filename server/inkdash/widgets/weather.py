"""Weather from Open-Meteo (free, no key) plus what-to-wear and umbrella advice."""
from datetime import datetime, timedelta

from ..plugins import Widget, clock, register

# WMO weather code -> (day icon, night icon, label)
WMO = {
    0: ("weather-sunny", "weather-night", "Clear"),
    1: ("weather-partly-cloudy", "weather-night-partly-cloudy", "Mostly clear"),
    2: ("weather-partly-cloudy", "weather-night-partly-cloudy", "Partly cloudy"),
    3: ("weather-cloudy", "weather-cloudy", "Overcast"),
    45: ("weather-fog", "weather-fog", "Fog"),
    48: ("weather-fog", "weather-fog", "Freezing fog"),
    51: ("weather-partly-rainy", "weather-partly-rainy", "Light drizzle"),
    53: ("weather-rainy", "weather-rainy", "Drizzle"),
    55: ("weather-rainy", "weather-rainy", "Heavy drizzle"),
    56: ("weather-snowy-rainy", "weather-snowy-rainy", "Freezing drizzle"),
    57: ("weather-snowy-rainy", "weather-snowy-rainy", "Freezing drizzle"),
    61: ("weather-rainy", "weather-rainy", "Light rain"),
    63: ("weather-rainy", "weather-rainy", "Rain"),
    65: ("weather-pouring", "weather-pouring", "Heavy rain"),
    66: ("weather-snowy-rainy", "weather-snowy-rainy", "Freezing rain"),
    67: ("weather-snowy-rainy", "weather-snowy-rainy", "Freezing rain"),
    71: ("weather-snowy", "weather-snowy", "Light snow"),
    73: ("weather-snowy", "weather-snowy", "Snow"),
    75: ("weather-snowy-heavy", "weather-snowy-heavy", "Heavy snow"),
    77: ("weather-snowy", "weather-snowy", "Snow grains"),
    80: ("weather-partly-rainy", "weather-partly-rainy", "Showers"),
    81: ("weather-rainy", "weather-rainy", "Showers"),
    82: ("weather-pouring", "weather-pouring", "Violent showers"),
    85: ("weather-partly-snowy", "weather-partly-snowy", "Snow showers"),
    86: ("weather-snowy-heavy", "weather-snowy-heavy", "Snow showers"),
    95: ("weather-lightning", "weather-lightning", "Thunderstorm"),
    96: ("weather-lightning-rainy", "weather-lightning-rainy", "Thunderstorm, hail"),
    99: ("weather-lightning-rainy", "weather-lightning-rainy", "Thunderstorm, hail"),
}
SNOW = {71, 73, 75, 77, 85, 86}

# feels-like °C lower bound -> what to wear (first match wins)
DEFAULT_WEAR = [
    [26, "T-shirt and shorts"],
    [21, "T-shirt, light trousers"],
    [16, "Long sleeves or a light jacket"],
    [11, "Sweater and a light jacket"],
    [6, "Warm coat"],
    [0, "Heavy coat and a scarf"],
    [-100, "Heavy coat, hat and gloves"],
]


def wmo(code, is_day=True):
    d, n, label = WMO.get(int(code or 0), ("weather-cloudy", "weather-cloudy", "—"))
    return (d if is_day else n), label


def _day_name(day, today, ctx) -> str:
    if (day - today).days == 1:
        return "Tomorrow"
    return day.strftime("%A")


@register
class Weather(Widget):
    name = "weather"
    side = ("previous", "next")
    side_help = "the coming days: tomorrow, then the day after"
    title = "Weather"
    description = ("Current conditions, today's range and an hourly strip from Open-Meteo, with advice on what to "
                   "wear and whether to take an umbrella. `place: {name, latitude, longitude}` and `units:` "
                   "(metric | imperial) are set on the dashboard.")
    options = {
        "variant": {"default": "auto", "help": "auto | full | compact | advice"},
        "hours": {"default": 0, "type": "int", "help": "Points in the hourly strip (0 = as many as fit)."},
        "days": {"default": 3, "type": "int", "help": "Days the side buttons step through: today plus the next ones (1-7)."},
        "step": {"default": 2, "type": "int", "help": "Hours between points in the strip."},
        "day_start": {"default": 7, "type": "int", "help": "Advice covers day_start..day_end today (tomorrow after day_end)."},
        "day_end": {"default": 21, "type": "int"},
        "umbrella_probability": {"default": 45, "type": "int", "help": "% chance of rain that triggers the umbrella advice."},
        "wear": {"default": None, "type": "list",
                 "help": "Override clothing rules: list of [feels_like_min_°C, text], warmest first."},
        "place": {"default": {}, "type": "dict", "help": "{name, latitude, longitude}: where the forecast is for."},
        "units": {"default": "", "help": "metric | imperial"},
        "latitude": {"default": None, "type": "float", "help": "Instead of place."},
        "longitude": {"default": None, "type": "float"},
    }
    ttl = 1200

    def place(self, ctx) -> dict:
        p = self.opts.get("place")
        return p if isinstance(p, dict) and p.get("latitude") is not None else ctx.location

    def units(self, ctx) -> str:
        return self.opts.get("units") or ctx.units

    async def fetch(self, ctx):
        loc = self.place(ctx)
        lat = self.opts["latitude"] or loc.get("latitude")
        lon = self.opts["longitude"] or loc.get("longitude")
        if lat is None or lon is None:
            raise ValueError("choose a place in the dashboard's settings")
        imperial = self.units(ctx) == "imperial"
        params = {
            "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 7,
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m,is_day",
            "hourly": "temperature_2m,apparent_temperature,precipitation_probability,precipitation,weather_code,"
                      "wind_speed_10m,uv_index,is_day",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
                     "precipitation_sum,sunrise,sunset,uv_index_max,wind_speed_10m_max",
        }
        if imperial:
            params |= {"temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "precipitation_unit": "inch"}
        return await ctx.http.json("https://api.open-meteo.com/v1/forecast", params=params)

    # ---- analysis -----------------------------------------------------------
    def _hours(self, data):
        h = data["hourly"]
        return [
            {k: h[k][i] for k in h} | {"dt": datetime.fromisoformat(h["time"][i])}
            for i in range(len(h["time"]))
        ]

    def page_count(self, data):
        n = len((data.get("daily") or {}).get("time") or []) - 1  # the last day may be gone after midnight
        return min(max(1, n), max(1, min(7, int(self.opts["days"] or 3)))) or None

    # The X4 shows the forecast for hours after the sync: frames are drawn ahead every two
    # hours, each with "now" read from the hourly forecast, so the strip starts at the
    # right hour and today's range and days move on at midnight.
    SLOT_HOURS = 2

    def stamp(self, ctx):
        return f"{ctx.now.date().isoformat()}T{ctx.now.hour // self.SLOT_HOURS}"

    def changes(self, start, end):
        out = []
        t = start.replace(minute=0, second=0, microsecond=0)
        t += timedelta(hours=self.SLOT_HOURS - t.hour % self.SLOT_HOURS)
        while t <= end:
            out.append(t)
            t += timedelta(hours=self.SLOT_HOURS)
        return out

    @staticmethod
    def at(data, ctx):
        """The forecast as seen from ctx.now: "current" from that hour of the hourly
        forecast, and the days from that date on. Unchanged when now is the fetch time."""
        try:
            fetched = datetime.fromisoformat(data["current"]["time"])
        except Exception:
            return data
        now = ctx.now.replace(tzinfo=None)
        if now < fetched + timedelta(minutes=59):
            return data
        hrs = data.get("hourly") or {}
        target = now.replace(minute=0, second=0, microsecond=0).isoformat(timespec="minutes")
        times = hrs.get("time") or []
        if target not in times:
            return data
        i = times.index(target)
        cur = dict(data["current"]) | {k: hrs[k][i] for k in ("temperature_2m", "apparent_temperature", "weather_code",
                                                               "wind_speed_10m", "is_day") if k in hrs}
        cur["time"] = target
        daily = data.get("daily") or {}
        skip = sum(1 for t in daily.get("time") or [] if t < now.date().isoformat())
        return data | {"current": cur, "daily": {k: v[skip:] for k, v in daily.items()}}

    def advice(self, data, ctx, offset: int = 0) -> dict:
        imperial = self.units(ctx) == "imperial"
        now = datetime.fromisoformat(data["current"]["time"])
        hours = self._hours(data)
        start, end = int(self.opts["day_start"]), int(self.opts["day_end"])
        day = now.date()
        label = "Rest of today" if now.hour >= 12 else "Today"
        if offset:
            day = (now + timedelta(days=offset)).date()
            label = _day_name(day, now.date(), ctx)
            now = datetime.combine(day, datetime.min.time())
        elif now.hour >= end:
            day = (now + timedelta(days=1)).date()
            label = "Tomorrow"
        window = [h for h in hours if h["dt"].date() == day and start <= h["dt"].hour < end and h["dt"] >= now.replace(minute=0)]
        if not window:
            window = [h for h in hours if h["dt"] >= now][:6]
        def c(v):  # to °C for the rules
            return (v - 32) * 5 / 9 if imperial else v
        feels = [c(h["apparent_temperature"]) for h in window if h["apparent_temperature"] is not None]
        lo, hi = (min(feels), max(feels)) if feels else (15, 15)
        typical = (lo * 2 + hi) / 3  # dress for the cooler part of the day
        rules = self.opts["wear"] or DEFAULT_WEAR
        wear = next((t for m, t in rules if typical >= m), rules[-1][1])
        extras = []
        if hi - lo >= 9:
            extras.append("dress in layers")
        wind = max((h["wind_speed_10m"] or 0) for h in window)
        if wind >= (20 if imperial else 32):
            extras.append("windy")
        uv = max((h["uv_index"] or 0) for h in window)
        if uv >= 6:
            extras.append("sunscreen")
        if any(int(h["weather_code"] or 0) in SNOW for h in window):
            extras.append("boots")

        probs = [(h["precipitation_probability"] or 0, h) for h in window]
        pmax = max((p for p, _ in probs), default=0)
        rain_total = sum((h["precipitation"] or 0) for h in window)
        wet = [h["dt"].hour for p, h in probs if p >= int(self.opts["umbrella_probability"])]
        if pmax >= int(self.opts["umbrella_probability"]) and rain_total >= (0.02 if imperial else 0.4):
            if wet and ctx.clock12:
                span = f"{clock(f'{wet[0]}:00', True, hour_only=True)}–{clock(f'{(wet[-1] + 1) % 24}:00', True, hour_only=True)}"
            else:
                span = f"{wet[0]:02d}–{(wet[-1] + 1) % 24:02d}h" if wet else ""
            umbrella = ("yes", f"Take an umbrella{(' · rain ' + span) if span else ''}")
        elif pmax >= 25:
            umbrella = ("maybe", f"Small umbrella just in case ({pmax}%)")
        else:
            umbrella = ("no", "No umbrella needed")
        return {"label": label, "wear": wear, "extras": extras, "umbrella": umbrella, "pmax": pmax,
                "feels": (lo, hi)}

    # ---- drawing ------------------------------------------------------------
    def draw(self, c, data, ctx):
        data = self.at(data, ctx)
        variant = self.opts["variant"]
        if variant == "auto":
            variant = "compact" if c.h < 150 else ("full" if c.h >= 260 else "medium")
        cur, daily = data["current"], data["daily"]
        if ctx.page:
            self._day(c, data, ctx, ctx.page, variant)
            return
        icon, label = wmo(cur["weather_code"], cur.get("is_day", 1))
        adv = self.advice(data, ctx)
        if variant == "advice":
            self._advice(c, adv, (0, 0, c.w, c.h), big=True)
            return
        if variant == "full":
            self._full(c, data, ctx, icon, label, adv)
            return
        top_h = c.h if variant == "compact" else c.h * 0.55
        self._now(c, data, icon, label, (0, 0, c.w, top_h), ctx)
        if variant == "medium":
            c.hline(top_h + 3, 0, c.w, dotted=True)
            self._advice(c, adv, (0, top_h + 8, c.w, c.h - top_h - 8), big=False)

    def _now(self, c, data, icon, label, box, ctx):
        """Big icon + temperature + condition on the left, a 2x2 grid of stats on the right."""
        x0, y0, w, h = box
        cur, daily = data["current"], data["daily"]
        isz = min(h * 0.9, w * 0.22, 130)
        c.icon(icon, (x0 + isz / 2, y0 + h * 0.46), size=isz)
        x = x0 + isz + 12
        tsize = min(h * 0.58, w * 0.17, 96)
        bb = c.text((x, y0 + h * 0.46), f"{round(cur['temperature_2m'])}°", size=tsize, weight="bold", anchor="lm")
        rx = max(bb[2] + 24, x0 + w * 0.56)
        stats_fit = rx <= x0 + w - 120
        label_w = (rx - x - 10) if stats_fit else (w - (x - x0))
        ls = max(12, min(19, tsize * 0.24))
        # the condition on one line; "feels" only when it fits beside it, never wrapped under
        feels = f"{label} · feels {round(cur['apparent_temperature'])}°"
        line = feels if c.measure(feels, ls)[0] <= label_w else label
        c.text((x + 3, y0 + h * 0.46 + tsize * 0.5), line, size=c.fit_size(line, label_w, ls, 11), anchor="la",
               max_width=label_w)
        wind_u = "mph" if self.units(ctx) == "imperial" else "km/h"
        sunset = clock((daily.get("sunset") or [""])[0][11:16], ctx.clock12)
        sunrise = clock((daily.get("sunrise") or [""])[0][11:16], ctx.clock12)
        stats = [
            ("thermometer", f"{round(daily['temperature_2m_max'][0])}° / {round(daily['temperature_2m_min'][0])}°"),
            ("water-outline", f"{daily['precipitation_probability_max'][0] or 0}% rain"),
            ("weather-windy", f"{round(cur.get('wind_speed_10m') or 0)} {wind_u}"),
            ("weather-sunset-down" if cur.get("is_day", 1) else "weather-sunset-up",
             sunset if cur.get("is_day", 1) else sunrise),
        ]
        if not stats_fit:
            return  # no room for the stats grid
        cols = 2 if x0 + w - rx > 300 else 1
        rows = len(stats) // cols
        cw = (x0 + w - rx) / cols
        rs = max(16, min(26, h / (rows * 1.75)))  # readable from across the room
        for i, (ic, txt) in enumerate(stats):
            col, row = (i % cols, i // cols) if cols == 2 else (0, i)
            yy = y0 + h * (row + 0.5) / rows
            xx = rx + col * cw
            c.icon(ic, (xx, yy), size=rs * 1.35, anchor="lm")
            c.text((xx + rs * 1.6, yy), txt, size=c.fit_size(txt, cw - rs * 1.7, rs, max(12, rs * 0.85)), anchor="lm",
                   max_width=cw - rs * 1.7)

    def _full(self, c, data, ctx, icon, label, adv):
        if c.h > c.w * 1.3:  # portrait: room for the days as a list under everything
            top_h = round(c.h * 0.24)
            self._now(c, data, icon, label, (0, 0, c.w, top_h), ctx)
            y = top_h + 10
            strip_h = round(c.h * 0.24)
            c.hline(y - 5, 0, c.w, dotted=True)
            self._hourly(c, data, (0, y, c.w, strip_h), twelve=ctx.clock12)
            y += strip_h + 10
            c.hline(y - 5, 0, c.w, dotted=True)
            adv_h = round(c.h * 0.16)
            self._advice(c, adv, (0, y, c.w, adv_h), big=False)
            y += adv_h + 8
            c.hline(y - 4, 0, c.w, dotted=True)
            self._days(c, data, (0, y + 4, c.w, c.h - y - 4), n=5)
            return
        top_h = round(c.h * 0.33)
        self._now(c, data, icon, label, (0, 0, c.w, top_h), ctx)
        y = top_h + 10
        strip_h = round(c.h * 0.36)
        c.hline(y - 5, 0, c.w, dotted=True)
        self._hourly(c, data, (0, y, c.w, strip_h), twelve=ctx.clock12)
        y += strip_h + 10
        c.hline(y - 5, 0, c.w, dotted=True)
        rest = c.h - y
        days_w = c.w * 0.34 if c.w > 420 else 0
        self._advice(c, adv, (0, y, c.w - days_w - (12 if days_w else 0), rest), big=False)
        if days_w:
            self._days(c, data, (c.w - days_w, y, days_w, rest))

    def _days(self, c, data, box, n=2):
        x0, y0, w, h = box
        d = data["daily"]
        n = min(n, len(d["time"]) - 1) if "time" in d else 0
        if n <= 0:
            return
        lh = h / n
        for i in range(1, n + 1):
            yy = y0 + lh * (i - 0.5)
            ic, _ = wmo(d["weather_code"][i])
            name = "Tomorrow" if i == 1 else datetime.fromisoformat(d["time"][i]).strftime("%A")
            s = min(lh * 0.62, 34)
            c.icon(ic, (x0 + s / 2, yy), size=s)
            c.text((x0 + s + 8, yy - 1), name, size=min(17, lh * 0.32), anchor="ls", max_width=w - s - 8)
            c.text((x0 + s + 8, yy + 2), f"{round(d['temperature_2m_max'][i])}° / {round(d['temperature_2m_min'][i])}°"
                   + (f"  {d['precipitation_probability_max'][i]}%" if (d['precipitation_probability_max'][i] or 0) >= 30 else ""),
                   size=min(18, lh * 0.34), weight="bold", anchor="la", max_width=w - s - 8)

    def _day(self, c, data, ctx, i, variant):
        """A later day (side buttons): its summary, hours and advice."""
        d = data["daily"]
        today = datetime.fromisoformat(data["current"]["time"]).date()
        day = datetime.fromisoformat(d["time"][i]).date()
        icon, label = wmo(d["weather_code"][i])
        wind_u = "mph" if self.units(ctx) == "imperial" else "km/h"
        compact = variant == "compact" or c.h < 150
        top_h = c.h if compact else round(c.h * (0.33 if variant == "full" else 0.55))
        narrow = c.w < 600 and not compact
        head_h = top_h * 0.5 if narrow else top_h
        isz = min(head_h * 0.8, c.w * 0.2, 120)
        c.icon(icon, (isz / 2, head_h * 0.5), size=isz)
        x = isz + 14
        name_s = min(head_h * 0.3 if narrow else head_h * 0.2, 30)
        c.text((x, head_h * 0.5 - 4), _day_name(day, today, ctx), size=name_s, weight="bold", anchor="ls")
        c.text((x, head_h * 0.5 + 2), f"{round(d['temperature_2m_max'][i])}° / {round(d['temperature_2m_min'][i])}° · {label}",
               size=min(head_h * (0.22 if narrow else 0.17), 24), anchor="la", max_width=c.w - x if narrow else c.w * 0.5 - x)
        if not compact:
            stats = [("water-outline", f"{d['precipitation_probability_max'][i] or 0}% · {d['precipitation_sum'][i] or 0:g}"
                      + (" in" if self.units(ctx) == "imperial" else " mm")),
                     ("weather-windy", f"{round(d['wind_speed_10m_max'][i] or 0)} {wind_u}"),
                     ("weather-sunset-up", clock((d.get("sunrise") or [""] * 7)[i][11:16], ctx.clock12)),
                     ("weather-sunset-down", clock((d.get("sunset") or [""] * 7)[i][11:16], ctx.clock12))]
            if narrow:
                rx, cw, sy, sh = 0, c.w / 2, head_h, top_h - head_h
            else:
                rx, cw, sy, sh = c.w * 0.56, c.w * 0.22, 0, top_h
            rs = max(16, min(24, sh / 3.8))
            for k, (ic, txt) in enumerate(stats):
                xx, yy = rx + (k % 2) * cw, sy + sh * (k // 2 + 0.5) / 2
                c.icon(ic, (xx, yy), size=rs * 1.35, anchor="lm")
                c.text((xx + rs * 1.6, yy), txt, size=c.fit_size(txt, cw - rs * 1.7, rs, max(12, rs * 0.85)), anchor="lm",
                   max_width=cw - rs * 1.7)
        if compact:
            return
        y = top_h + 10
        c.hline(y - 5, 0, c.w, dotted=True)
        if variant == "full":
            strip_h = round(c.h * 0.36)
            self._hourly(c, data, (0, y, c.w, strip_h), day=day, twelve=ctx.clock12)
            y += strip_h + 10
            c.hline(y - 5, 0, c.w, dotted=True)
        self._advice(c, self.advice(data, ctx, i) | {"label": ""}, (0, y, c.w, c.h - y), big=False)

    def _hourly(self, c, data, box, day=None, twelve=False):
        x0, y0, w, h = box
        now = datetime.fromisoformat(data["current"]["time"])
        hours = [hh for hh in self._hours(data) if hh["dt"] > now]
        if day is not None:  # a later day: its daytime hours
            hours = [hh for hh in self._hours(data) if hh["dt"].date() == day and hh["dt"].hour >= 6]
        step = max(1, int(self.opts["step"]))
        want = int(self.opts["hours"]) or max(4, int(w // 96))
        pts = hours[step - 1::step][:max(2, want)]
        if not pts:
            return
        cw = w / len(pts)
        lab = max(14, min(19, h * 0.14))
        for i, p in enumerate(pts):
            cx = x0 + cw * i + cw / 2
            ic, _ = wmo(p["weather_code"], p.get("is_day", 1))
            c.text((cx, y0 + 2), clock(p["dt"], twelve, hour_only=True), size=lab, anchor="ma")
            c.icon(ic, (cx, y0 + h * 0.38), size=min(cw * 0.6, h * 0.34))
            c.text((cx, y0 + h * 0.68), f"{round(p['temperature_2m'])}°", size=min(28, h * 0.2), weight="bold",
                   anchor="mm")
            prob = p["precipitation_probability"] or 0
            bar_w = cw * 0.62
            c.rect((cx - bar_w / 2, y0 + h - 10, bar_w, 8), radius=4)
            if prob:
                c.gray((cx - bar_w / 2 + 1, y0 + h - 9, max(1, (bar_w - 2) * prob / 100), 6), 0.67, radius=3)
            if prob >= 20:
                c.text((cx, y0 + h - 13), f"{prob}%", size=15, weight="medium", anchor="md")

    def _advice(self, c, adv, box, big):
        x0, y0, w, h = box
        wear = adv["wear"] + (" · " + ", ".join(adv["extras"]) if adv["extras"] else "")
        if not big and adv["label"] not in ("Today", ""):
            wear = f"{adv['label']}: {wear[0].lower()}{wear[1:]}"
        lines = [("tshirt-crew-outline", wear)]
        u = adv["umbrella"]
        lines.append(({"yes": "umbrella", "maybe": "umbrella-outline", "no": "umbrella-closed-outline"}[u[0]], u[1]))
        n = len(lines) + (1 if big else 0)
        lh = min(h / n, 64 if big else 46)
        y = y0
        if big:
            c.text((x0, y + lh * 0.6), adv["label"], size=lh * 0.45, weight="bold", anchor="lm")
            y += lh
        for ic, txt in lines:
            isz = lh * 0.72
            c.icon(ic, (x0 + isz / 2, y + lh / 2), size=isz)
            c.text_box((x0 + isz + 10, y + 2, w - isz - 10, lh - 2), txt, max_size=lh * 0.5, min_size=11,
                       valign="middle", weight="medium" if ic.startswith("umbrella") and u[0] == "yes" else "regular")
            y += lh
