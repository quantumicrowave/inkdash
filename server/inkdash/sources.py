"""Data sources: everything that belongs to one service, bundled.

A source groups its settings, its secrets, its widgets and its dashboard
templates, and can be switched off as a whole. The web UI's Data sources tab is
built from this registry. Plugins add their own with `register_source`:

    from inkdash import register_source
    register_source({
        "id": "plants", "name": "Plants", "icon": "flower",
        "description": "Which plants need water.",
        "secrets": [{"name": "plants_api_key", "label": "API key"}],
        "fields": [{"key": "plants.city", "label": "City", "type": "text"}],
        "widgets": ["plants"],
        "templates": {"plants": "name: Plants\\ngrid: [1, 1]\\nwidgets:\\n  - type: plants\\n"},
    })
"""
from __future__ import annotations

import copy
from typing import Any

import yaml

from .config import TEMPLATE_DIR

SOURCES: dict[str, dict[str, Any]] = {}
_ORDER: list[str] = []


def register_source(spec: dict[str, Any]) -> dict[str, Any]:
    sid = spec["id"]
    s = {"name": sid, "icon": "puzzle-outline", "description": "", "secrets": [], "fields": [], "widgets": [],
         "templates": {}, "origin": "plugin", "custom_secrets": False} | copy.deepcopy(spec)
    if isinstance(s["templates"], list):  # names of bundled template files
        s["templates"] = {t: None for t in s["templates"]}
    SOURCES[sid] = s
    if sid not in _ORDER:
        _ORDER.append(sid)
    return s


def ordered() -> list[dict]:
    return [SOURCES[i] for i in _ORDER if i in SOURCES]


def source_of_widget(name: str) -> str | None:
    for s in SOURCES.values():
        if name in s["widgets"]:
            return s["id"]
    return None


def template_text(tid: str) -> str | None:
    """Template YAML from a bundled file or a plugin source."""
    for s in SOURCES.values():
        if tid in s["templates"]:
            t = s["templates"][tid]
            if t is None:
                p = TEMPLATE_DIR / f"{tid}.yaml"
                return p.read_text(encoding="utf-8") if p.exists() else None
            return t if isinstance(t, str) else yaml.safe_dump(t, sort_keys=False, allow_unicode=True)
    return None


def get_path(d: dict, path: str, default=None):
    cur: Any = d
    for k in path.split("."):
        if not isinstance(cur, dict) or k not in cur:
            return default
        cur = cur[k]
    return cur


def set_path(d: dict, path: str, value) -> None:
    keys = path.split(".")
    cur = d
    for k in keys[:-1]:
        cur = cur.setdefault(k, {})
    cur[keys[-1]] = value


def enabled(settings: dict, sid: str | None) -> bool:
    if not sid:
        return True
    return bool(get_path(settings, f"sources.{sid}.enabled", True))


# ---- built-in sources -------------------------------------------------------------------
register_source({
    "id": "weather", "origin": "builtin", "name": "Weather", "icon": "weather-partly-cloudy",
    "description": "Forecasts from Open-Meteo: free, no account or key. Includes what-to-wear and umbrella advice.",
    "fields": [
        {"key": "location.name", "label": "Place name", "type": "text", "geocode": True},
        {"key": "location.latitude", "label": "Latitude", "type": "number"},
        {"key": "location.longitude", "label": "Longitude", "type": "number"},
        {"key": "units", "label": "Units", "type": "select",
         "options": [["metric", "Metric (°C, km/h)"], ["imperial", "Imperial (°F, mph)"]]},
    ],
    "widgets": ["weather", "header"],
    "templates": ["weather"],
})
register_source({
    "id": "readwise", "origin": "builtin", "name": "Readwise", "icon": "book-open-page-variant-outline",
    "description": "Highlights (Daily Review, favourites, by book or tag) and Readwise Books: your reading "
                   "sessions, current book and reading streak. One token covers both APIs.",
    "secrets": [{"name": "readwise_token", "label": "Access token",
                 "help": "From https://readwise.io/access_token"}],
    "widgets": ["readwise_highlight", "reading_session", "readwise_book", "reading_streak"],
    "templates": ["highlights", "review", "reading", "book"],
})
register_source({
    "id": "home_assistant", "origin": "builtin", "name": "Home Assistant", "icon": "home-assistant",
    "description": "Room temperatures and humidity, any sensor, or any text from a Jinja template.",
    "secrets": [
        {"name": "home_assistant_url", "label": "URL", "secret": False,
         "help": "As the container reaches it, e.g. http://192.168.1.10:8123 or your https address."},
        {"name": "home_assistant_token", "label": "Long-lived access token",
         "help": "Home Assistant → your profile → Security → Long-lived access tokens."},
    ],
    "widgets": ["ha_climate", "ha_sensors", "ha_template"],
    "templates": ["home"],
})
register_source({
    "id": "art", "origin": "builtin", "name": "Art", "icon": "palette-outline",
    "description": "Public-domain artworks from the Art Institute of Chicago, the Cleveland Museum of Art, the Met "
                   "and Wikimedia Commons, or your own images. Build collections on the Art tab.",
    "widgets": ["art"],
    "templates": ["art"],
})
register_source({
    "id": "combined", "origin": "builtin", "name": "Combined and custom", "icon": "view-dashboard-outline",
    "description": "Dashboards that mix sources, a blank canvas, simple building blocks, and secrets for your own "
                   "plugins (read them with ctx.secret(\"name\")).",
    "widgets": ["text", "divider", "image_url", "device_status"],
    "templates": ["today", "gallery-quote", "blank"],
    "custom_secrets": True,
})
