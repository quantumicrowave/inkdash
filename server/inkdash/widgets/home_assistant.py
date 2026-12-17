"""Home Assistant: sensor tiles, calendar agenda, and free-form templates."""
from datetime import datetime, timedelta

from ..plugins import Widget, register

DEVICE_CLASS_ICONS = {
    "temperature": "thermometer", "humidity": "water-percent", "carbon_dioxide": "molecule-co2",
    "pressure": "gauge", "atmospheric_pressure": "gauge", "battery": "battery", "illuminance": "brightness-5",
    "power": "flash", "energy": "lightning-bolt", "pm25": "air-filter", "pm10": "air-filter",
    "volatile_organic_compounds": "air-filter", "gas": "meter-gas", "water": "water", "monetary": "cash",
    "door": "door", "window": "window-closed-variant", "motion": "motion-sensor", "occupancy": "account",
    "presence": "home-account", "moisture": "water-alert", "opening": "square-rounded-outline",
    "plug": "power-plug", "light": "lightbulb", "connectivity": "lan-connect",
}
DOMAIN_ICONS = {"light": "lightbulb", "switch": "toggle-switch", "climate": "thermostat", "person": "account",
                "lock": "lock", "cover": "window-shutter", "media_player": "speaker", "fan": "fan",
                "vacuum": "robot-vacuum", "sun": "white-balance-sunny", "weather": "weather-partly-cloudy"}
BINARY_TEXT = {
    "door": ("Open", "Closed"), "window": ("Open", "Closed"), "opening": ("Open", "Closed"),
    "garage_door": ("Open", "Closed"), "motion": ("Motion", "Clear"), "occupancy": ("Occupied", "Clear"),
    "presence": ("Home", "Away"), "moisture": ("Wet", "Dry"), "plug": ("Plugged in", "Unplugged"),
    "lock": ("Unlocked", "Locked"), "connectivity": ("Connected", "Offline"),
}


async def ha_request(ctx, path: str, method="GET", body=None, ttl=0, text=False):
    url, token = ctx.require("home_assistant_url", "home_assistant_token")
    full = url.rstrip("/") + path
    headers = {"Authorization": f"Bearer {token}"}
    if text:
        return await ctx.http.text(full, headers=headers, method=method, body=body)
    return await ctx.http.json(full, headers=headers, method=method, body=body, ttl=ttl)


def format_state(st: dict, spec: dict) -> str:
    attrs = st.get("attributes", {})
    if spec.get("attribute"):
        raw = attrs.get(spec["attribute"])
    else:
        raw = st.get("state")
    if raw in (None, "unknown", "unavailable"):
        return "—"
    dc = attrs.get("device_class")
    if st["entity_id"].startswith("binary_sensor.") and not spec.get("attribute"):
        on, off = BINARY_TEXT.get(dc, ("On", "Off"))
        return spec.get("on", on) if raw == "on" else spec.get("off", off)
    try:
        num = float(raw)
        prec = spec.get("precision")
        if prec is None:
            prec = 0 if abs(num) >= 100 or num == int(num) else 1
        txt = f"{num:.{prec}f}"
    except (TypeError, ValueError):
        txt = str(raw).replace("_", " ").capitalize()
        return txt
    unit = spec.get("unit", attrs.get("unit_of_measurement", "") if not spec.get("attribute") else "")
    if unit in ("°C", "°F"):
        return f"{txt}°"
    return f"{txt}{'' if unit in ('%',) else ' '}{unit}".strip() if unit else txt


def pick_icon(st: dict | None, spec: dict) -> str:
    if spec.get("icon"):
        return spec["icon"]
    if not st:
        return "help-circle-outline"
    attrs = st.get("attributes", {})
    if attrs.get("icon"):
        return attrs["icon"]
    dc = attrs.get("device_class")
    if dc == "door":
        return "door-open" if st.get("state") == "on" else "door-closed"
    if dc in ("window", "opening"):
        return "window-open-variant" if st.get("state") == "on" else "window-closed-variant"
    return DEVICE_CLASS_ICONS.get(dc) or DOMAIN_ICONS.get(st["entity_id"].split(".")[0], "eye-outline")


@register
class HASensors(Widget):
    name = "ha_sensors"
    title = "Home Assistant sensors"
    description = ("Tiles for any Home Assistant entities: temperature, humidity, CO₂, doors, presence… Icons and "
                   "units come from Home Assistant unless you override them.")
    options = {
        "entities": {"default": [], "type": "list",
                     "help": "List of entity ids, or mappings {entity, label, icon, unit, precision, attribute, on, off}."},
        "columns": {"default": 0, "type": "int", "help": "0 = automatic."},
        "style": {"default": "tiles", "help": "tiles | list"},
    }
    secrets = ["home_assistant_url", "home_assistant_token"]
    ttl = 120

    def _specs(self):
        out = []
        for e in self.opts["entities"] or []:
            out.append({"entity": e} if isinstance(e, str) else dict(e))
        return out

    async def fetch(self, ctx):
        states = await ha_request(ctx, "/api/states", ttl=20)
        by_id = {s["entity_id"]: s for s in states}
        return [{"spec": sp, "state": by_id.get(sp["entity"])} for sp in self._specs()]

    def draw(self, c, data, ctx):
        n = len(data)
        if not n:
            c.error("No entities", "Add `entities:` to this widget's options.")
            return
        if self.opts["style"] == "list":
            lh = min(c.h / n, 44)
            for i, item in enumerate(data):
                st, sp = item["state"], item["spec"]
                y = i * lh + lh / 2
                c.icon(pick_icon(st, sp), (lh * 0.4, y), size=lh * 0.62)
                label = sp.get("label") or (st or {}).get("attributes", {}).get("friendly_name", sp["entity"])
                c.text((lh * 0.9, y), label, size=lh * 0.4, anchor="lm", max_width=c.w * 0.6)
                c.text((c.w, y), format_state(st, sp) if st else "missing", size=lh * 0.46, weight="bold",
                       anchor="rm")
            return
        cols = self.opts["columns"] or (n if n <= 3 else (2 if n == 4 else 3))
        rows = -(-n // cols)
        gap = 8
        tw, th = (c.w - gap * (cols - 1)) / cols, (c.h - gap * (rows - 1)) / rows
        for i, item in enumerate(data):
            st, sp = item["state"], item["spec"]
            x, y = (i % cols) * (tw + gap), (i // cols) * (th + gap)
            c.rect((x, y, tw, th), radius=8)
            label = sp.get("label") or (st or {}).get("attributes", {}).get("friendly_name", sp["entity"])
            ls = max(11, min(16, th * 0.16))
            c.icon(pick_icon(st, sp), (x + 10, y + 8), size=ls * 1.5, anchor="la")
            c.text((x + 14 + ls * 1.5, y + 10 + ls * 0.75), label, size=ls, anchor="lm",
                   max_width=tw - 24 - ls * 1.5)
            val = format_state(st, sp) if st else "missing"
            vs = c.fit_size(val, tw - 14, min(th * 0.42, 54), 11, weight="bold")
            c.text((x + tw / 2, y + th * 0.62), val, size=vs, weight="bold", anchor="mm", max_width=tw - 12)


@register
class HACalendar(Widget):
    name = "ha_calendar"
    title = "Calendar (Home Assistant)"
    description = "Upcoming events from one or more Home Assistant calendar entities."
    options = {
        "entities": {"default": [], "type": "list", "help": "calendar.* entity ids"},
        "days": {"default": 3, "type": "int"},
        "max_events": {"default": 8, "type": "int"},
    }
    secrets = ["home_assistant_url", "home_assistant_token"]
    ttl = 600

    async def fetch(self, ctx):
        start = ctx.now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=int(self.opts["days"]))
        events = []
        for ent in self.opts["entities"]:
            evs = await ha_request(ctx, f"/api/calendars/{ent}?start={start.isoformat()}&end={end.isoformat()}")
            for e in evs or []:
                s = e["start"].get("dateTime") or e["start"].get("date")
                events.append({"summary": e.get("summary", ""), "start": s,
                               "all_day": "date" in e["start"] and "dateTime" not in e["start"]})
        events.sort(key=lambda e: e["start"])
        return events

    def draw(self, c, data, ctx):
        evs = [e for e in data][: int(self.opts["max_events"])]
        if not evs:
            c.icon("calendar-check-outline", (c.w / 2, c.h / 2 - 12), size=min(48, c.h / 2))
            c.text((c.w / 2, c.h / 2 + 26), "Nothing planned", size=16, anchor="mm")
            return
        lh = min(c.h / len(evs), 36)
        last_day = None
        y = 0
        for e in evs:
            dt = datetime.fromisoformat(e["start"])
            day = dt.date()
            if day != last_day:
                lbl = "Today" if day == ctx.now.date() else ("Tomorrow" if day == ctx.now.date() + timedelta(1)
                                                             else dt.strftime("%a %-d"))
                c.text((0, y + lh * 0.55), lbl, size=lh * 0.4, weight="bold", anchor="lm")
                last_day = day
            when = "all day" if e["all_day"] else dt.strftime("%H:%M")
            c.text((c.w * 0.26, y + lh * 0.55), when, size=lh * 0.4, anchor="lm")
            c.text((c.w * 0.44, y + lh * 0.55), e["summary"], size=lh * 0.42, anchor="lm", max_width=c.w * 0.56)
            y += lh
            if y + lh > c.h:
                break


@register
class HATemplate(Widget):
    name = "ha_template"
    title = "Home Assistant template"
    description = ("Renders a Home Assistant Jinja template and shows the text. Anything HA knows can go on the "
                   "screen this way, e.g. \"{{ states('sensor.washing_machine') }}\".")
    options = {
        "template": {"default": "", "help": "Jinja template evaluated by Home Assistant."},
        "icon": {"default": "", "help": "Optional MDI icon name."},
        "label": {"default": "", "help": "Small caption above the text."},
        "max_size": {"default": 40, "type": "int"},
        "align": {"default": "left", "help": "left | center | right"},
    }
    secrets = ["home_assistant_url", "home_assistant_token"]
    ttl = 300

    async def fetch(self, ctx):
        return await ha_request(ctx, "/api/template", method="POST", body={"template": self.opts["template"]},
                                text=True)

    def draw(self, c, data, ctx):
        x = 0
        if self.opts["icon"]:
            s = min(c.h * 0.7, 56)
            c.icon(self.opts["icon"], (s / 2, c.h / 2), size=s)
            x = s + 10
        y = 0
        if self.opts["label"]:
            c.text((x, 0), self.opts["label"], size=13, weight="bold")
            y = 20
        c.text_box((x, y, c.w - x, c.h - y), str(data).strip(), max_size=self.opts["max_size"], min_size=11,
                   valign="middle", align=self.opts["align"])


@register
class HAClimate(Widget):
    name = "ha_climate"
    title = "Rooms (temperature + humidity)"
    description = ("One compact line per room: name, temperature large, humidity small. Any extra entity "
                   "(e.g. a window sensor) can be added per room as `extra`.")
    options = {
        "rooms": {"default": [], "type": "list",
                  "help": "List of {name, temperature: sensor.x, humidity: sensor.y, extra: sensor.z, icon}"},
    }
    secrets = ["home_assistant_url", "home_assistant_token"]
    ttl = 120

    async def fetch(self, ctx):
        states = await ha_request(ctx, "/api/states", ttl=20)
        by_id = {s["entity_id"]: s for s in states}
        out = []
        for r in self.opts["rooms"] or []:
            row = {"name": r.get("name", ""), "icon": r.get("icon", "home-thermometer-outline")}
            for k in ("temperature", "humidity", "extra"):
                if r.get(k):
                    st = by_id.get(r[k])
                    row[k] = format_state(st, {"entity": r[k]}) if st else "—"
                    if k == "extra" and st:
                        row["extra_icon"] = pick_icon(st, {})
            out.append(row)
        return out

    def draw(self, c, data, ctx):
        if not data:
            c.error("No rooms", "Add `rooms:` with temperature/humidity entities to this widget's options.")
            return
        n = len(data)
        lh = min(c.h / n, 78)
        for i, r in enumerate(data):
            y = i * lh
            mid = y + lh / 2
            if i:
                c.hline(y, 0, c.w, dotted=True)
            name_size = max(12, min(18, lh * 0.24))
            c.text((0, mid - lh * 0.16), r["name"], size=name_size, weight="medium", anchor="ls", max_width=c.w * 0.5)
            sub = []
            if r.get("humidity"):
                sub.append(f"{r['humidity']} humidity")
            if r.get("extra"):
                sub.append(r["extra"])
            if sub:
                c.text((0, mid + lh * 0.2), " · ".join(sub), size=max(11, name_size * 0.8), anchor="ls",
                       fill=85 if c.gray4 else 0, max_width=c.w * 0.55)
            if r.get("temperature"):
                size = c.fit_size(r["temperature"], c.w * 0.45, min(lh * 0.62, 48), 14, weight="bold")
                c.text((c.w, mid), r["temperature"], size=size, weight="bold", anchor="rm")
