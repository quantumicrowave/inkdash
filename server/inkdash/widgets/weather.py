"""Weather from Open-Meteo (free, no key) plus what-to-wear and umbrella advice."""
from datetime import datetime, timedelta

from ..plugins import Widget, register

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


@register
class Weather(Widget):
    name = "weather"
    title = "Weather"
    description = ("Current conditions, today's range and an hourly strip from Open-Meteo, with advice on what to "
                   "wear and whether to take an umbrella. Uses `location:` from the config.")
    options = {
        "variant": {"default": "auto", "help": "auto | full | compact | advice"},
        "hours": {"default": 6, "type": "int", "help": "Points in the hourly strip."},
        "step": {"default": 2, "type": "int", "help": "Hours between points in the strip."},
        "day_start": {"default": 7, "type": "int", "help": "Advice covers day_start..day_end today (tomorrow after day_end)."},
        "day_end": {"default": 21, "type": "int"},
        "umbrella_probability": {"default": 45, "type": "int", "help": "% chance of rain that triggers the umbrella advice."},
        "wear": {"default": None, "type": "list",
                 "help": "Override clothing rules: list of [feels_like_min_°C, text], warmest first."},
        "latitude": {"default": None, "type": "float", "help": "Override the global location."},
        "longitude": {"default": None, "type": "float"},
    }
    ttl = 1200

    async def fetch(self, ctx):
        loc = ctx.location
        lat = self.opts["latitude"] or loc.get("latitude")
        lon = self.opts["longitude"] or loc.get("longitude")
        if lat is None or lon is None:
            raise ValueError("set location: latitude/longitude in the config")
        imperial = ctx.units == "imperial"
        params = {
            "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 2,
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

    def advice(self, data, ctx) -> dict:
        imperial = ctx.units == "imperial"
        now = datetime.fromisoformat(data["current"]["time"])
        hours = self._hours(data)
        start, end = int(self.opts["day_start"]), int(self.opts["day_end"])
        day = now.date()
        label = "Rest of today" if now.hour >= 12 else "Today"
        if now.hour >= end:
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
        variant = self.opts["variant"]
        if variant == "auto":
            variant = "compact" if c.h < 150 else ("full" if c.h >= 230 else "medium")
        deg = "°"
        cur, daily = data["current"], data["daily"]
        icon, label = wmo(cur["weather_code"], cur.get("is_day", 1))
        adv = self.advice(data, ctx)

        if variant == "advice":
            self._advice(c, adv, (0, 0, c.w, c.h), big=True)
            return

        top_h = c.h if variant == "compact" else min(c.h * 0.42, 130) if variant == "full" else c.h * 0.55
        isz = min(top_h * 0.9, 104)
        c.icon(icon, (isz / 2, top_h / 2), size=isz)
        x = isz + 14
        tsize = min(top_h * 0.62, 74)
        bb = c.text((x, top_h * 0.5), f"{round(cur['temperature_2m'])}{deg}", size=tsize, weight="bold", anchor="lm")
        c.text((x + 2, top_h * 0.5 + tsize * 0.48), label, size=max(12, tsize * 0.24), anchor="la",
               max_width=c.w - x)
        # right column: hi/lo, feels, rain
        rx = max(bb[2] + 16, c.w * 0.58)
        rows = [
            ("thermometer-chevron-up", f"{round(daily['temperature_2m_max'][0])}{deg}  "
                                       f"/ {round(daily['temperature_2m_min'][0])}{deg}"),
            ("account-outline", f"feels {round(cur['apparent_temperature'])}{deg}"),
            ("weather-pouring", f"rain {daily['precipitation_probability_max'][0] or 0}%"),
        ]
        rs = max(12, min(20, top_h / 6))
        for i, (ic, txt) in enumerate(rows):
            yy = top_h * (0.22 + i * 0.28)
            c.icon(ic, (rx, yy), size=rs * 1.3, anchor="lm")
            c.text((rx + rs * 1.5, yy), txt, size=rs, anchor="lm", max_width=c.w - rx - rs * 1.5)
        if variant == "compact":
            return

        y = top_h + 8
        if variant == "full":
            strip_h = min(110, (c.h - y) * 0.5)
            self._hourly(c, data, (0, y, c.w, strip_h))
            y += strip_h + 10
        c.hline(y - 5, 0, c.w, dotted=True)
        self._advice(c, adv, (0, y, c.w, c.h - y), big=False)

    def _hourly(self, c, data, box):
        x0, y0, w, h = box
        now = datetime.fromisoformat(data["current"]["time"])
        hours = [hh for hh in self._hours(data) if hh["dt"] > now]
        step = max(1, int(self.opts["step"]))
        pts = hours[step - 1::step][: max(2, int(self.opts["hours"]))]
        if not pts:
            return
        cw = w / len(pts)
        for i, p in enumerate(pts):
            cx = x0 + cw * i + cw / 2
            ic, _ = wmo(p["weather_code"], p.get("is_day", 1))
            c.text((cx, y0 + 2), p["dt"].strftime("%H"), size=13, anchor="ma")
            c.icon(ic, (cx, y0 + h * 0.42), size=min(cw * 0.55, h * 0.36))
            c.text((cx, y0 + h * 0.70), f"{round(p['temperature_2m'])}°", size=16, weight="bold", anchor="mm")
            prob = p["precipitation_probability"] or 0
            bar_w = cw * 0.6
            c.rect((cx - bar_w / 2, y0 + h - 9, bar_w, 7), radius=3)
            if prob:
                c.gray((cx - bar_w / 2 + 1, y0 + h - 8, max(1, (bar_w - 2) * prob / 100), 5), 0.67)

    def _advice(self, c, adv, box, big):
        x0, y0, w, h = box
        wear = adv["wear"] + (" · " + ", ".join(adv["extras"]) if adv["extras"] else "")
        if not big and adv["label"] != "Today":
            wear = f"{adv['label']}: {wear[0].lower()}{wear[1:]}"
        lines = [("tshirt-crew-outline", wear)]
        u = adv["umbrella"]
        lines.append(({"yes": "umbrella", "maybe": "umbrella-outline", "no": "umbrella-closed-outline"}[u[0]], u[1]))
        n = len(lines) + (1 if big else 0)
        lh = min(h / n, 64 if big else 34)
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
