"""Data sources and templates.

A data source groups everything that belongs to one service: its settings, its
keys, its widgets and its templates, and can be switched off as a whole. There
are three kinds:

  builtin  Weather, Readwise, Home Assistant, Art
  plugin   registered by a file in /config/plugins with `register_source`
  custom   made on the Data sources tab (name, keys, plugin widgets); stored
           in settings.yaml under `custom_sources`, the keys in secrets.yaml

A template is a dashboard layout that belongs to a source. It may declare
`variables` (entities, a collection, any text) that appear as `${name}` in its
widget options; a dashboard made from it keeps `template:` and `variables:` and
follows the template. Bundled templates live in the package, your own in
/config/templates/<id>.yaml with a `source:` key.

Widgets that belong to no source (header, text, divider, image, device status,
and plugin widgets you haven't assigned) are always available.

    from inkdash import register_source
    register_source({
        "id": "plants", "name": "Plants", "icon": "flower",
        "description": "Which plants need water.",
        "secrets": [{"name": "plants_api_key", "label": "API key"}],
        "fields": [{"key": "plants.city", "label": "City", "type": "text"}],
        "widgets": ["plants"],
        "templates": {"plants": {"name": "Plants", "grid": [1, 1], "widgets": [{"type": "plants"}]}},
    })
"""
from __future__ import annotations

import copy
import re
from typing import Any

import yaml

from .config import CONFIG_DIR, TEMPLATE_DIR, ConfigError, atomic_write, dump_yaml

USER_TEMPLATE_DIR = CONFIG_DIR / "templates"
SOURCES: dict[str, dict[str, Any]] = {}
_ORDER: list[str] = []
CORE_WIDGETS = ("header", "text", "divider", "image_url", "device_status")
ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")


def register_source(spec: dict[str, Any]) -> dict[str, Any]:
    sid = spec["id"]
    s = {"name": sid, "icon": "puzzle-outline", "description": "", "secrets": [], "fields": [], "widgets": [],
         "templates": {}, "origin": "plugin"} | copy.deepcopy(spec)
    if isinstance(s["templates"], list):  # names of bundled template files
        s["templates"] = {t: None for t in s["templates"]}
    try:
        from . import plugins

        s["_file"] = plugins._current_origin  # the plugin file that registered it
    except Exception:
        s["_file"] = "builtin"
    SOURCES[sid] = s
    if sid not in _ORDER:
        _ORDER.append(sid)
    return s


def forget_file(path: str) -> None:
    """A plugin file was removed or changed: drop the sources it registered."""
    for sid in [k for k, v in SOURCES.items() if v.get("_file") == path]:
        SOURCES.pop(sid, None)
        if sid in _ORDER:
            _ORDER.remove(sid)


# ---- sources ----------------------------------------------------------------------------
def custom_sources(settings: dict) -> dict[str, dict]:
    out = {}
    for sid, c in (settings.get("custom_sources") or {}).items():
        out[sid] = {
            "id": sid, "origin": "custom", "name": c.get("name") or sid, "icon": c.get("icon") or "puzzle-outline",
            "description": c.get("description", ""), "fields": [], "templates": {},
            "secrets": [{"name": k, "label": k, "help": f'ctx.secret("{k}")', "secret": True}
                        for k in c.get("keys") or []],
            "widgets": list(c.get("widgets") or []),
        }
    return out


def all_sources(settings: dict) -> list[dict]:
    """Every source in display order: built-in, plugins, then your own."""
    custom = custom_sources(settings)
    return [SOURCES[i] for i in _ORDER if i in SOURCES and i not in custom] + list(custom.values())


def get_source(settings: dict, sid: str) -> dict | None:
    return custom_sources(settings).get(sid) or SOURCES.get(sid)


def source_of_widget(name: str, settings: dict | None = None) -> str | None:
    if name in CORE_WIDGETS:
        return None
    for s in all_sources(settings or {}):
        if name in s["widgets"]:
            return s["id"]
    try:
        from .plugins import REGISTRY

        return getattr(REGISTRY.get(name), "source", None) or None
    except Exception:
        return None


def enabled(settings: dict, sid: str | None) -> bool:
    if not sid:
        return True
    return bool(get_path(settings, f"sources.{sid}.enabled", True))


def dashboard_sources(d: dict, settings: dict) -> list[str]:
    """Sources a dashboard depends on (its widgets' sources, and its template's)."""
    out = []
    for w in d.get("widgets") or []:
        sid = source_of_widget(str(w.get("type", "")), settings)
        if sid and sid not in out:
            out.append(sid)
    t = d.get("_template_source")
    if t and t not in out:
        out.append(t)
    return out


def blocked_by(d: dict, settings: dict) -> list[str]:
    """Switched-off sources that hide this dashboard (empty: it is visible)."""
    return [s for s in dashboard_sources(d, settings) if not enabled(settings, s)]


# ---- templates --------------------------------------------------------------------------
def _load(text: str) -> dict:
    d = yaml.safe_load(text) or {}
    if not isinstance(d, dict):
        raise ConfigError("a template must be a mapping")
    return d


def templates(settings: dict) -> dict[str, dict]:
    """id -> {id, source, origin, name, description, variables, data}."""
    out: dict[str, dict] = {}
    for s in all_sources(settings):
        for tid, inline in s["templates"].items():
            try:
                if inline is None:
                    p = TEMPLATE_DIR / f"{tid}.yaml"
                    if not p.exists():
                        continue
                    data = _load(p.read_text(encoding="utf-8"))
                else:
                    data = _load(inline) if isinstance(inline, str) else copy.deepcopy(inline)
            except Exception:
                continue
            out[tid] = _entry(tid, s["id"], "builtin" if s["origin"] == "builtin" else "plugin", data)
    if USER_TEMPLATE_DIR.exists():
        for p in sorted(USER_TEMPLATE_DIR.glob("*.yaml")):
            if p.stem in out:
                continue
            try:
                data = _load(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            out[p.stem] = _entry(p.stem, data.get("source"), "user", data)
    return out


def _entry(tid: str, sid: str | None, origin: str, data: dict) -> dict:
    return {"id": tid, "source": sid, "origin": origin, "name": data.get("name", tid),
            "description": data.get("description", ""), "variables": data.get("variables") or {}, "data": data}


def template_text(tid: str, settings: dict | None = None) -> str | None:
    t = templates(settings or {}).get(tid)
    if not t:
        return None
    if t["origin"] == "user":
        return (USER_TEMPLATE_DIR / f"{tid}.yaml").read_text(encoding="utf-8")
    if t["origin"] == "builtin":
        return (TEMPLATE_DIR / f"{tid}.yaml").read_text(encoding="utf-8")
    return dump_yaml(t["data"])


def save_user_template(tid: str, text: str, settings: dict) -> None:
    if not ID_RE.fullmatch(tid):
        raise ConfigError("template id: lowercase letters, digits, dashes")
    existing = templates(settings).get(tid)
    if existing and existing["origin"] != "user":
        raise ConfigError(f"'{tid}' is a built-in template; save under another name")
    data = _load(text)
    if not data.get("source") or not get_source(settings, data["source"]):
        raise ConfigError("a template needs `source:` set to one of your data sources")
    _validate_variables(data.get("variables") or {})
    atomic_write(USER_TEMPLATE_DIR / f"{tid}.yaml", text)


def delete_user_template(tid: str) -> None:
    (USER_TEMPLATE_DIR / f"{tid}.yaml").unlink(missing_ok=True)


VAR_TYPES = ("text", "number", "entity", "entities", "collection", "list", "select")


def _validate_variables(v: dict) -> None:
    if not isinstance(v, dict):
        raise ConfigError("variables must be a mapping of name -> {label, type, default}")
    for k, spec in v.items():
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", str(k)):
            raise ConfigError(f"variable '{k}': lowercase letters, digits and _")
        if not isinstance(spec, dict) or spec.get("type", "text") not in VAR_TYPES:
            raise ConfigError(f"variable '{k}': type is one of {', '.join(VAR_TYPES)}")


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
    vals = {k: copy.deepcopy(s.get("default", [] if s.get("type") in ("entities", "list") else ""))
            for k, s in (tpl.get("variables") or {}).items()}
    for k, v in (given or {}).items():
        if k in vals:
            vals[k] = v
    return vals


TEMPLATE_ONLY = ("source", "variables", "tags", "portrait", "landscape")


def resolve_dashboard(raw: dict, settings: dict) -> dict:
    """A dashboard file as the renderer sees it. One with `template:` takes its
    layout from that template, with its variables filled in."""
    tid = raw.get("template")
    if not tid:
        return dict(raw)
    t = templates(settings).get(tid)
    if not t:
        raise ConfigError(f"template '{tid}' no longer exists; open the dashboard and save its layout to keep it")
    base = {k: v for k, v in t["data"].items() if k not in TEMPLATE_ONLY}
    # dashboards that follow a template follow the X4's orientation too, with the
    # template's portrait layout when it has one
    orient = (settings.get("device") or {}).get("orientation", "landscape")
    variant = t["data"].get("portrait" if orient.startswith("portrait") else "landscape")
    if isinstance(variant, dict):
        base |= variant
    base = substitute(base, variable_values(t["data"], raw.get("variables")))
    for k, v in raw.items():
        if k not in ("template", "variables", "orientation", "colors", "grid", "style", "widgets"):
            base[k] = v
    base["orientation"] = orient
    base["_template"] = tid
    base["_template_source"] = t["source"]
    base["_variables"] = variable_values(t["data"], raw.get("variables"))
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
    "widgets": ["weather"],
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
    "description": "Public-domain artworks from Wikimedia Commons, the Cleveland Museum of Art, the Art Institute "
                   "of Chicago and the Met, or your own images, in collections you tune per artwork.",
    "widgets": ["art"],
    "templates": ["art"],
    "panel": "art",
})
