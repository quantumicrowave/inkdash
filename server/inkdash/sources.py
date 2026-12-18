"""The built-in data sources and their templates.

A data source groups what belongs to one service: its settings, its keys, its widgets
and its templates. There are three: Weather, Readwise and Art. Each is always on; a
source with no key set just shows what's missing on its dashboards.

A template is a dashboard layout that ships with inkdash. It may declare `variables`
(a collection, a highlight source, a number of days) that appear as `${name}` in its
widget options; a dashboard made from it keeps `template:` and `variables:` and
follows the template. A dashboard can also be your own copy of a layout, to change
freely.
"""
from __future__ import annotations

import copy
import re
from typing import Any

import yaml

from .config import TEMPLATE_DIR, ConfigError

CORE_WIDGETS = ("header", "text", "divider")

SOURCES: dict[str, dict[str, Any]] = {
    "weather": {
        "id": "weather", "name": "Weather", "icon": "weather-partly-cloudy",
        "description": "Forecasts from Open-Meteo: free, no account or key. Includes what-to-wear and umbrella advice.",
        "fields": [
            {"key": "location.name", "label": "Place name", "type": "text", "geocode": True},
            {"key": "location.latitude", "label": "Latitude", "type": "number"},
            {"key": "location.longitude", "label": "Longitude", "type": "number"},
            {"key": "units", "label": "Units", "type": "select",
             "options": [["metric", "Metric (°C, km/h)"], ["imperial", "Imperial (°F, mph)"]]},
        ],
        "secrets": [], "widgets": ["weather"], "templates": ["weather"],
    },
    "readwise": {
        "id": "readwise", "name": "Readwise", "icon": "book-open-page-variant-outline",
        "description": "Your highlights (Daily Review, favourites, everything, by kind) and, from Readwise Books, "
                       "your reading sessions and streak. One token covers both.",
        "fields": [],
        "secrets": [{"name": "readwise_token", "label": "Access token",
                     "help": "From https://readwise.io/access_token"}],
        "widgets": ["readwise_highlight", "reading_session", "reading_streak"],
        "templates": ["highlights", "reading"],
    },
    "art": {
        "id": "art", "name": "Art", "icon": "palette-outline",
        "description": "Public-domain artworks from Wikimedia Commons, the Cleveland Museum of Art, the Art "
                       "Institute of Chicago and the Met, or your own images, in collections you tune per artwork.",
        "fields": [], "secrets": [], "widgets": ["art"], "templates": ["art"], "panel": "art",
    },
}


def all_sources() -> list[dict]:
    return list(SOURCES.values())


def source_of_widget(name: str) -> str | None:
    for s in SOURCES.values():
        if name in s["widgets"]:
            return s["id"]
    return None


def dashboard_sources(d: dict) -> list[str]:
    out = []
    for w in d.get("widgets") or []:
        sid = source_of_widget(str(w.get("type", "")))
        if sid and sid not in out:
            out.append(sid)
    return out


# ---- templates --------------------------------------------------------------------------
def templates() -> dict[str, dict]:
    """id -> {id, source, name, description, variables, data}."""
    out: dict[str, dict] = {}
    for s in SOURCES.values():
        for tid in s["templates"]:
            p = TEMPLATE_DIR / f"{tid}.yaml"
            try:
                data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            except Exception:
                continue
            out[tid] = {"id": tid, "source": s["id"], "name": data.get("name", tid),
                        "description": data.get("description", ""), "variables": data.get("variables") or {},
                        "data": data}
    return out


def template_text(tid: str) -> str | None:
    p = TEMPLATE_DIR / f"{tid}.yaml"
    return p.read_text(encoding="utf-8") if tid in templates() and p.exists() else None


_PH = re.compile(r"\$\{([a-z_][a-z0-9_]*)\}")


def substitute(obj: Any, values: dict) -> Any:
    """Replace ${name} placeholders. A string that is only a placeholder takes the
    value as it is (a list stays a list); inside longer text it is written out."""
    if isinstance(obj, dict):
        return {k: substitute(v, values) for k, v in obj.items()}
    if isinstance(obj, list):
        return [substitute(v, values) for v in obj]
    if isinstance(obj, str):
        m = _PH.fullmatch(obj.strip())
        if m and m.group(1) in values:
            return copy.deepcopy(values[m.group(1)])
        return _PH.sub(lambda m: str(values.get(m.group(1), m.group(0))), obj)
    return obj


def variable_values(tpl: dict, given: dict | None) -> dict:
    vals = {k: copy.deepcopy(s.get("default", [] if s.get("type") in ("list", "multi") else ""))
            for k, s in (tpl.get("variables") or {}).items()}
    for k, v in (given or {}).items():
        if k in vals:
            vals[k] = v
    return vals


TEMPLATE_ONLY = ("variables", "portrait", "landscape")


def resolve_dashboard(raw: dict, settings: dict) -> dict:
    """A dashboard file as the renderer sees it. One with `template:` takes its
    layout from that template, with its variables filled in."""
    tid = raw.get("template")
    if not tid:
        return dict(raw)
    t = templates().get(tid)
    if not t:
        raise ConfigError(f"template '{tid}' no longer exists")
    base = {k: v for k, v in t["data"].items() if k not in TEMPLATE_ONLY}
    # dashboards that follow a template follow the X4's orientation too, with the
    # template's portrait layout when it has one
    orient = (settings.get("device") or {}).get("orientation", "landscape")
    variant = t["data"].get("portrait" if orient.startswith("portrait") else "landscape")
    if isinstance(variant, dict):
        base |= variant
    values = variable_values(t["data"], raw.get("variables"))
    base = substitute(base, values)
    for k, v in raw.items():
        if k not in ("template", "variables", "orientation", "colors", "grid", "style", "widgets"):
            base[k] = v
    base["orientation"] = orient
    base["_template"] = tid
    base["_variables"] = values
    return base


# ---- settings paths -----------------------------------------------------------------------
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
