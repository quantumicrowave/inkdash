"""Air and pollen, from Open-Meteo's free air-quality API (no key): the European air quality
index now with its main pollutants, and today's pollen by kind (Europe only)."""
from __future__ import annotations

from ..plugins import Widget, register

API = "https://air-quality-api.open-meteo.com/v1/air-quality"
AQI_BANDS = [(20, "Good"), (40, "Fair"), (60, "Moderate"), (80, "Poor"), (100, "Very poor"), (10 ** 6, "Extremely poor")]
# grains/m³ at which a kind's level becomes moderate, high, very high (after national allergy services)
POLLEN = {
    "grass_pollen": ("Grass", (20, 50, 150)),
    "olive_pollen": ("Olive", (50, 200, 400)),
    "birch_pollen": ("Birch", (10, 50, 500)),
    "alder_pollen": ("Alder", (10, 50, 500)),
    "mugwort_pollen": ("Mugwort", (10, 50, 100)),
    "ragweed_pollen": ("Ragweed", (5, 20, 50)),
}
LEVELS = ["None", "Low", "Moderate", "High", "Very high"]


def aqi_band(v: float) -> str:
    return next(name for top, name in AQI_BANDS if v <= top)


def pollen_level(v: float, steps) -> int:
    if v <= 0.5:
        return 0
    return 1 + sum(v >= s for s in steps)


@register
class Air(Widget):
    name = "air"
    title = "Air and pollen"
    description = ("European air quality index with PM2.5, PM10 and ozone, and today's pollen levels by kind, "
                   "from Open-Meteo (pollen covers Europe only).")
    options = {
        "place": {"default": {}, "type": "dict", "help": "{name, latitude, longitude}"},
    }
    ttl = 3600

    def place(self, ctx) -> dict:
        p = self.opts.get("place")
        return p if isinstance(p, dict) and p.get("latitude") is not None else ctx.location

    async def fetch(self, ctx):
        p = self.place(ctx)
        if p.get("latitude") is None:
            raise ValueError("choose a place in the dashboard's settings")
        return await ctx.http.json(API, params={
            "latitude": p["latitude"], "longitude": p["longitude"], "timezone": "auto", "forecast_days": 1,
            "current": "european_aqi,pm2_5,pm10,ozone",
            "hourly": ",".join(POLLEN)}, ttl=self.ttl)

    def draw(self, c, data, ctx):
        cur = data.get("current") or {}
        hourly = data.get("hourly") or {}
        gray = 85 if c.gray4 else 0
        aqi = cur.get("european_aqi")
        left = c.w * 0.42 if c.w > c.h else c.w
        big = min(c.h * 0.3, left * 0.32, 110)
        c.text((0, c.h * 0.05), "AIR QUALITY", size=13, weight="bold", anchor="la", fill=gray)
        if aqi is None:
            c.text((0, c.h * 0.3), "—", size=big, weight="bold", anchor="lm")
        else:
            c.text((0, c.h * 0.32), str(round(aqi)), size=big, weight="bold", anchor="lm")
            c.text((0, c.h * 0.32 + big * 0.7), aqi_band(aqi), size=max(18, big * 0.32), weight="medium",
                   anchor="lm", max_width=left - 10)
        small = max(15, min(22, c.h * 0.05))
        y = c.h * 0.32 + big * 0.7 + small * 2.4
        for key, label, unit in (("pm2_5", "PM2.5", "µg/m³"), ("pm10", "PM10", "µg/m³"), ("ozone", "Ozone", "µg/m³")):
            v = cur.get(key)
            if v is not None and y < c.h - small:
                c.text((0, y), f"{label}  {round(v)} {unit}", size=small, anchor="lm", max_width=left - 10)
                y += small * 1.55
        # pollen: today's highest reading of each kind there is any of
        if c.w > c.h:
            x0, w, top = left + 14, c.w - left - 14, c.h * 0.05
            c.line((left, c.h * 0.05, left, c.h * 0.95), fill=gray)
        else:
            x0, w, top = 0, c.w, y + small
        c.text((x0, top), "POLLEN TODAY", size=13, weight="bold", anchor="la", fill=gray)
        rows = []
        for key, (label, steps) in POLLEN.items():
            vals = [v for v in hourly.get(key) or [] if v is not None]
            if vals:
                peak = max(vals)
                rows.append((pollen_level(peak, steps), label, peak))
        rows.sort(key=lambda r: -r[0])
        if not rows:
            c.text((x0, top + 40), "No pollen data here", size=small, anchor="la", fill=gray)
            return
        rh = min((c.h - top - 30) / len(rows), small * 2.6)
        bar_x = x0 + w * 0.36
        bar_w = w * 0.34
        for i, (lvl, label, peak) in enumerate(rows):
            yy = top + 30 + rh * (i + 0.5)
            c.text((x0, yy), label, size=small, weight="medium" if lvl >= 3 else "regular", anchor="lm",
                   max_width=bar_x - x0 - 8)
            seg = bar_w / 4
            for k in range(4):
                box = (bar_x + k * seg + 2, yy - small * 0.4, seg - 4, small * 0.8)
                if k < lvl:
                    c.rect(box, outline=None, fill=0, radius=3)
                else:
                    c.rect(box, outline=0, radius=3)
            c.text((bar_x + bar_w + 10, yy), LEVELS[lvl], size=small, anchor="lm", fill=0 if lvl >= 3 else gray,
                   max_width=x0 + w - bar_x - bar_w - 10)
