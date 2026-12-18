"""Configuration on disk, all reloaded automatically when files change:

  /config/settings.yaml        device, sources, buttons (slots), timeline   (Settings / Data sources tabs)
  /config/dashboards/<id>.yaml one file per dashboard                       (Dashboards tab)
  /config/art/collections.yaml art collections and per-artwork settings     (Data sources → Art)
  /config/secrets.yaml         keys and tokens                              (Data sources tab)

A v1 /config/config.yaml (everything in one file) is split into these on first start.
"""
from __future__ import annotations

import os
import re
import secrets as pysecrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import yaml

CONFIG_DIR = Path(os.environ.get("INKDASH_CONFIG", "/config"))
SETTINGS_FILE = CONFIG_DIR / "settings.yaml"
LEGACY_FILE = CONFIG_DIR / "config.yaml"
SECRETS_FILE = CONFIG_DIR / "secrets.yaml"
DASH_DIR = CONFIG_DIR / "dashboards"
DATA_DIR = CONFIG_DIR / "data"
ART_DIR = CONFIG_DIR / "art"
COLLECTIONS_FILE = ART_DIR / "collections.yaml"
FIRMWARE_DIR = CONFIG_DIR / "firmware"
BACKUP_DIR = DATA_DIR / "backups"

PACKAGE_DIR = Path(__file__).parent
EXAMPLE_DIR = PACKAGE_DIR / "example"
TEMPLATE_DIR = PACKAGE_DIR / "templates"

ENV_SECRETS = {
    "device_token": "INKDASH_DEVICE_TOKEN",
    "readwise_token": "READWISE_TOKEN",
}

# name -> (help, is_secret). Non-secret values are shown in plain text fields.
KNOWN_SECRETS = {
    "readwise_token": ("Readwise access token: https://readwise.io/access_token", True),
}

DEVICE_W, DEVICE_H = 800, 480
SLOTS = 4
ORIENTATIONS = ("landscape", "landscape_flipped", "portrait", "portrait_flipped")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

DEFAULT_SETTINGS: dict[str, Any] = {
    "device": {
        "orientation": "landscape",
        "gray_levels": [0, 85, 170, 255],
        "sync_times": ["06:00", "12:00", "18:00"],  # when the X4 turns WiFi on for new data
        "manual_hold_minutes": 5,
        "firmware_auto_update": False,
        "firmware_repo": "quantumicrowave/inkdash",
    },
    "location": {"name": "Madrid", "latitude": 40.4168, "longitude": -3.7038},
    "units": "metric",
    "clock": "24",  # or "12": how times are written, in the web UI and on the X4
    "slots": ["weather", "reading", "highlights", "art"],
    # what the X4 shows by itself through the day: blocks of dashboards taking turns
    "timeline": [{"from": "06:00", "to": "06:00", "dashboards": ["highlights", "art"], "every": 60}],
}
# keys from earlier versions that mean nothing now (dropped when settings are saved)
OBSOLETE_DEVICE = ("refresh_minutes", "sync_hours", "quiet_hours", "quick_browse_seconds", "colors", "timezone")
OBSOLETE_TOP = ("schedule", "sources", "custom_sources", "locale")
DEFAULT_DASHBOARDS = ("weather", "reading", "highlights", "art")
OLD_FIRMWARE_REPOS = ("quantumicrowave/xteink-dashboard",)
MIGRATION_MARK = "migrated-1.4"
MIGRATION_MARK_15 = "migrated-1.5"
MIGRATION_MARK_19 = "migrated-1.9"
MIGRATION_MARK_191 = "migrated-1.9.1"
MIGRATION_MARK_192 = "migrated-1.9.2"
CUSTOM_KEYS = ("variables", "name", "description")


class ConfigError(Exception):
    pass


def read_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name}: top level must be a mapping")
    return data


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def dump_yaml(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110)


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s[:40] or "dashboard"


def deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _backup(path: Path) -> None:
    if path.exists():
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        shutil.copy(path, BACKUP_DIR / f"{path.stem}-{stamp}{path.suffix}")
        for old in sorted(BACKUP_DIR.glob(f"{path.stem}-*{path.suffix}"))[:-20]:
            old.unlink()


class Config:
    def __init__(self):
        self._lock = threading.Lock()
        self._sig: tuple = ()
        self.settings: dict[str, Any] = deep_merge(DEFAULT_SETTINGS, {})
        self.dashboards: dict[str, dict] = {}  # resolved (template layouts filled in)
        self.raw: dict[str, dict] = {}         # as written in the files
        self.dash_errors: dict[str, str] = {}
        self.collections: dict[str, Any] = {}
        self.secrets: dict[str, Any] = {}
        self.error: str | None = None
        self.bootstrap()
        self.reload(force=True)
        self.tidy()

    # ---- setup / migration ------------------------------------------------------
    def bootstrap(self) -> None:
        for d in (CONFIG_DIR, DATA_DIR, ART_DIR, FIRMWARE_DIR, BACKUP_DIR, DASH_DIR):
            d.mkdir(parents=True, exist_ok=True)
        if LEGACY_FILE.exists() and not SETTINGS_FILE.exists():
            self._migrate_v1()
        if not SETTINGS_FILE.exists():
            atomic_write(SETTINGS_FILE, (EXAMPLE_DIR / "settings.yaml").read_text(encoding="utf-8"))
        if not any(DASH_DIR.glob("*.yaml")):
            for t in DEFAULT_DASHBOARDS[:4]:  # the ones on the buttons
                d = {"template": t}
                if t == "weather":  # somewhere to start from; search your own place in its settings
                    d["variables"] = {"place": dict(DEFAULT_SETTINGS["location"]), "units": "metric"}
                atomic_write(DASH_DIR / f"{t}.yaml", dump_yaml(d))
            for m in (MIGRATION_MARK, MIGRATION_MARK_15, MIGRATION_MARK_19, MIGRATION_MARK_191, MIGRATION_MARK_192):
                (DATA_DIR / m).touch()
        if not (DATA_DIR / MIGRATION_MARK).exists():
            self._migrate_13()
        if not (DATA_DIR / MIGRATION_MARK_15).exists():
            self._migrate_14()
        if not (DATA_DIR / MIGRATION_MARK_19).exists():
            self._migrate_18()
        if not (DATA_DIR / MIGRATION_MARK_191).exists():
            self._migrate_190()
        if not (DATA_DIR / MIGRATION_MARK_192).exists():
            self._migrate_191()
        if not COLLECTIONS_FILE.exists():
            shutil.copy(EXAMPLE_DIR / "collections.yaml", COLLECTIONS_FILE)
        sec = read_yaml(SECRETS_FILE)
        if not sec.get("device_token") and not os.environ.get(ENV_SECRETS["device_token"]):
            sec["device_token"] = pysecrets.token_urlsafe(18)
            for k in KNOWN_SECRETS:
                sec.setdefault(k, "")
            atomic_write(SECRETS_FILE, dump_yaml(sec))
            os.chmod(SECRETS_FILE, 0o600)

    def _migrate_v1(self) -> None:
        old = read_yaml(LEGACY_FILE)
        dev = dict(old.get("device") or {})
        dev.pop("presence", None)
        settings = deep_merge(DEFAULT_SETTINGS, {
            "device": dev, "location": old.get("location") or {}, "units": old.get("units", "metric"),
            "locale": old.get("locale") or {}})
        # v1 dashboards are kept in the library as "<name>-v1"; the redesigned
        # defaults go on the buttons.
        for d in old.get("dashboards") or []:
            did = slugify(d.get("name", "dashboard")) + "-v1"
            base, n = did, 2
            while (DASH_DIR / f"{did}.yaml").exists():
                did, n = f"{base}-{n}", n + 1
            d = dict(d)
            d.pop("button", None)
            d["name"] = f"{d.get('name', did)} (v1)"
            atomic_write(DASH_DIR / f"{did}.yaml", dump_yaml(d))
        for t in DEFAULT_DASHBOARDS:
            if not (DASH_DIR / f"{t}.yaml").exists():
                atomic_write(DASH_DIR / f"{t}.yaml", dump_yaml({"template": t}))
        settings["slots"] = ["weather", "reading", "highlights", "art"]
        atomic_write(SETTINGS_FILE, dump_yaml(settings))
        LEGACY_FILE.rename(LEGACY_FILE.with_suffix(".yaml.v1-migrated"))

    def _migrate_13(self) -> None:
        """1.3 copied templates into dashboards. A copy whose layout still matches its
        template becomes a dashboard that follows the template; anything edited stays yours."""
        keep = ("name", "description", "side_buttons", "colors", "refresh_minutes", "refresh", "orientation")
        layout_keys = ("grid", "style", "widgets")
        for p in sorted(DASH_DIR.glob("*.yaml")):
            try:
                d = read_yaml(p)
            except Exception:
                continue
            if d.get("template"):
                continue
            base = re.sub(r"(-\d+|-copy.*)$", "", p.stem)
            tp = TEMPLATE_DIR / f"{base}.yaml"
            if not tp.exists():
                continue
            from .sources import substitute, variable_values

            t = read_yaml(tp)
            t = substitute({k: t.get(k) for k in (*layout_keys, *keep)}, variable_values(t, {}))
            if all(d.get(k) == t.get(k) for k in layout_keys):
                new = {"template": base} | {k: d[k] for k in keep if k in d and d[k] != t.get(k)}
                _backup(p)
                atomic_write(p, dump_yaml(new))
        (DATA_DIR / MIGRATION_MARK).touch()

    def _migrate_14(self) -> None:
        """Copies of a template whose widgets are the template's (options aside) follow it
        again; option values the template now asks for become the dashboard's variables."""
        for p in sorted(DASH_DIR.glob("*.yaml")):
            try:
                d = read_yaml(p)
            except Exception:
                continue
            if d.get("template"):
                continue
            base = re.sub(r"(-\d+|-copy.*)$", "", p.stem)
            tp = TEMPLATE_DIR / f"{base}.yaml"
            if not tp.exists():
                continue
            t = read_yaml(tp)
            tw, dw = t.get("widgets") or [], d.get("widgets") or []
            if [w.get("type") for w in tw] != [w.get("type") for w in dw] or t.get("grid") != d.get("grid"):
                continue
            variables = {}
            for a, b in zip(tw, dw):
                for k, v in (a.get("options") or {}).items():
                    m = re.fullmatch(r"\$\{([a-z_][a-z0-9_]*)\}", str(v).strip())
                    if m and k in (b.get("options") or {}):
                        variables[m.group(1)] = b["options"][k]
            defaults = {k: s.get("default") for k, s in (t.get("variables") or {}).items()}
            new = {"template": base}
            if any(variables.get(k) != defaults.get(k) for k in variables):
                new["variables"] = variables
            for k in ("name", "side_buttons", "refresh_minutes"):
                if k in d and d[k] != t.get(k):
                    new[k] = d[k]
            _backup(p)
            atomic_write(p, dump_yaml(new))
        (DATA_DIR / MIGRATION_MARK_15).touch()

    def _migrate_18(self) -> None:
        """1.9 is leaner: no plugins, no templates or data sources of your own, no Home
        Assistant, one Highlights template (Daily Review is one of its sources) and a day
        timeline instead of per-dashboard rotation and schedule rules."""
        log = __import__("logging").getLogger("inkdash.config")
        user_tpl = CONFIG_DIR / "templates"
        gone_types = ("ha_climate", "ha_sensors", "ha_template", "readwise_book", "image_url", "device_status")
        for p in sorted(DASH_DIR.glob("*.yaml")):
            try:
                d = read_yaml(p)
            except Exception:
                continue
            t, new = d.get("template"), dict(d)
            if t == "review":
                new = {"template": "review", "name": d.get("name") or "Readwise Daily Review"}
            elif t == "highlights":
                new = {"template": "highlights"} | {k: d[k] for k in ("name", "description") if k in d}
            elif t in ("home", "book"):
                new = None
            elif t and (user_tpl / f"{t}.yaml").exists():  # followed one of your templates: now your own layout
                from .sources import substitute, variable_values

                tpl = read_yaml(user_tpl / f"{t}.yaml")
                new = substitute({k: v for k, v in tpl.items() if k not in ("source", "variables", "tags",
                                                                             "portrait", "landscape")},
                                 variable_values(tpl, d.get("variables")))
                new |= {k: d[k] for k in ("name", "description") if k in d}
            if new is not None and any(w.get("type") in gone_types for w in new.get("widgets") or []):
                new = None
            if new is None:
                _backup(p)
                p.unlink()
                log.info("1.9: %s used something that is gone (Home Assistant, Current book, plugins); "
                         "a copy is in data/backups", p.name)
                continue
            for k in ("side_buttons", "refresh_minutes"):
                new.pop(k, None)
            if new != d:
                _backup(p)
                atomic_write(p, dump_yaml(new))
        # settings: schedule rules become timeline blocks; what's obsolete goes
        raw = read_yaml(SETTINGS_FILE) if SETTINGS_FILE.exists() else {}
        if raw:
            dev = raw.setdefault("device", {})
            for k in OBSOLETE_DEVICE:
                dev.pop(k, None)
            if dev.get("manual_hold_minutes") == 30:  # the old default: now 5
                dev["manual_hold_minutes"] = 5
            blocks = [{"from": r["from"], "to": r["to"], "dashboards": [r["dashboard"]], "every": 60}
                      for r in raw.get("schedule") or [] if isinstance(r, dict) and r.get("dashboard")
                      and r.get("from") and r.get("to")]
            if blocks and "timeline" not in raw:
                raw["timeline"] = blocks
            for k in OBSOLETE_TOP:
                raw.pop(k, None)
            _backup(SETTINGS_FILE)
            atomic_write(SETTINGS_FILE, dump_yaml(raw))
        (DATA_DIR / MIGRATION_MARK_19).touch()

    def _migrate_190(self) -> None:
        """1.9.1: the Daily Review is a template of its own again (Readwise daily review),
        and the weather's place and units are set on each Weather dashboard."""
        raw = deep_merge(DEFAULT_SETTINGS, read_yaml(SETTINGS_FILE) if SETTINGS_FILE.exists() else {})
        place = {k: v for k, v in (raw.get("location") or {}).items() if k in ("name", "latitude", "longitude")}
        units = raw.get("units") or "metric"
        for p in sorted(DASH_DIR.glob("*.yaml")):
            try:
                d = read_yaml(p)
            except Exception:
                continue
            new = dict(d)
            v = d.get("variables") or {}
            if d.get("template") == "highlights" and v.get("source") == "review":
                new = {"template": "review"} | {k: d[k] for k in ("name", "description") if k in d}
            elif d.get("template") == "weather" and "place" not in v:
                new["variables"] = v | ({"place": place} if place.get("latitude") is not None else {}) \
                    | {"units": units}
            if new != d:
                _backup(p)
                atomic_write(p, dump_yaml(new))
        (DATA_DIR / MIGRATION_MARK_191).touch()

    def _migrate_191(self) -> None:
        """1.9.2: the Readwise templates' new names. A dashboard still called by an old
        default name (saving in the web UI stores the name) takes the new one."""
        old = {"highlights": ("Highlights", "Readwise highlights"),
               "review": ("Daily review", "Daily Review", "Readwise daily review"),
               "reading": ("Reading",)}
        new = {"highlights": "Readwise Highlights", "review": "Readwise Daily Review", "reading": "Readwise Books"}
        for p in sorted(DASH_DIR.glob("*.yaml")):
            try:
                d = read_yaml(p)
            except Exception:
                continue
            out = d
            if not d.get("template") and (back := _as_template(d)):
                # made "as a copy" of a template and never changed: following it again gives
                # back its settings form (the Library made these frozen copies before 1.9.2)
                out = back
            t = out.get("template")
            if t in old and out.get("name") in old[t]:
                out = out | {"name": new[t]}
            if out != d:
                _backup(p)
                atomic_write(p, dump_yaml(out))
        (DATA_DIR / MIGRATION_MARK_192).touch()

    def tidy(self) -> None:
        """Dashboards that only follow a template, unchanged, live on the buttons (or the
        schedule): taken off everywhere, they go. Anything you changed stays in the library."""
        used = set(self.settings.get("slots") or []) | set(self.timeline_dashboards())
        gone = False
        for did, raw in list(self.raw.items()):
            if raw.get("template") and did not in used and not any(k in raw for k in CUSTOM_KEYS):
                (DASH_DIR / f"{did}.yaml").unlink(missing_ok=True)
                gone = True
        if gone:
            self.reload(force=True)

    # ---- reload -----------------------------------------------------------------
    def _signature(self) -> tuple:
        files = [SETTINGS_FILE, SECRETS_FILE, COLLECTIONS_FILE, *sorted(DASH_DIR.glob("*.yaml"))]
        return tuple((str(p), p.stat().st_mtime) for p in files if p.exists())

    def reload(self, force: bool = False) -> None:
        sig = self._signature()
        if not force and sig == self._sig:
            return
        with self._lock:
            errors = []
            try:
                s = deep_merge(DEFAULT_SETTINGS, read_yaml(SETTINGS_FILE))
                if s["device"].get("firmware_repo") in OLD_FIRMWARE_REPOS:
                    s["device"]["firmware_repo"] = DEFAULT_SETTINGS["device"]["firmware_repo"]
                validate_settings(s)
                self.settings = s
            except Exception as e:
                errors.append(f"settings.yaml: {e}")
            from .sources import resolve_dashboard

            dashes, raws, derr = {}, {}, {}
            for p in sorted(DASH_DIR.glob("*.yaml")):
                try:
                    raw = read_yaml(p)
                    raw["_mtime"] = p.stat().st_mtime
                    d = resolve_dashboard(raw, self.settings)
                    validate_dashboard(d, self.settings)
                    dashes[p.stem], raws[p.stem] = d, raw
                except Exception as e:
                    derr[p.stem] = str(e)
                    if p.stem in self.dashboards:  # keep the last good version
                        dashes[p.stem], raws[p.stem] = self.dashboards[p.stem], self.raw.get(p.stem, {})
            self.dashboards, self.raw, self.dash_errors = dashes, raws, derr
            try:
                self.collections = read_yaml(COLLECTIONS_FILE).get("collections") or {}
            except Exception as e:
                errors.append(f"collections.yaml: {e}")
            try:
                self.secrets = read_yaml(SECRETS_FILE)
            except Exception as e:
                errors.append(f"secrets.yaml: {e}")
            self.error = "; ".join(errors) or None
            self._sig = sig

    # ---- writes -------------------------------------------------------------------
    def save_settings(self, data: dict) -> None:
        s = deep_merge(DEFAULT_SETTINGS, data)
        if "timeline" in data:  # a list: given as a whole, not merged
            s["timeline"] = data["timeline"]
        for k in OBSOLETE_DEVICE:
            s["device"].pop(k, None)
        for k in OBSOLETE_TOP:
            s.pop(k, None)
        validate_settings(s)
        _backup(SETTINGS_FILE)
        atomic_write(SETTINGS_FILE, dump_yaml(s))
        self.reload(force=True)
        self.tidy()

    def dashboard_text(self, did: str) -> str:
        p = DASH_DIR / f"{did}.yaml"
        if not p.exists():
            raise KeyError(did)
        return p.read_text(encoding="utf-8")

    def save_dashboard(self, did: str, text: str) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", did):
            raise ConfigError("dashboard id: lowercase letters, digits and dashes")
        d = yaml.safe_load(text) or {}
        if not isinstance(d, dict):
            raise ConfigError("top level must be a mapping")
        from .sources import resolve_dashboard

        validate_dashboard(resolve_dashboard(dict(d), self.settings), self.settings)
        p = DASH_DIR / f"{did}.yaml"
        _backup(p)
        atomic_write(p, text)
        self.reload(force=True)

    def delete_dashboard(self, did: str) -> None:
        p = DASH_DIR / f"{did}.yaml"
        _backup(p)
        p.unlink(missing_ok=True)
        s = dict(self.settings)
        s["slots"] = [x if x != did else None for x in s.get("slots", [])]
        s["timeline"] = [b | {"dashboards": [x for x in b.get("dashboards") or [] if x != did]}
                         | ({"stay": [x for x in b["stay"] if x != did]} if isinstance(b.get("stay"), list) else {})
                         for b in s.get("timeline") or []]
        s["timeline"] = [b for b in s["timeline"] if b["dashboards"]]
        self.save_settings(s)

    def save_collections(self, collections: dict) -> None:
        validate_collections(collections)
        _backup(COLLECTIONS_FILE)
        atomic_write(COLLECTIONS_FILE, dump_yaml({"collections": collections}))
        self.reload(force=True)

    def save_secrets(self, updates: dict[str, str | None]) -> None:
        sec = read_yaml(SECRETS_FILE)
        for k, v in updates.items():
            if v is None:
                continue
            if v == "" and k not in KNOWN_SECRETS and k != "device_token":
                sec.pop(k, None)
            else:
                sec[k] = v
        atomic_write(SECRETS_FILE, dump_yaml(sec))
        os.chmod(SECRETS_FILE, 0o600)
        self.reload(force=True)

    # ---- accessors ------------------------------------------------------------------
    def secret(self, name: str, default: str = "") -> str:
        env = ENV_SECRETS.get(name) or f"INKDASH_{name.upper()}"
        if os.environ.get(env):
            return os.environ[env]
        v = self.secrets.get(name)
        return str(v) if v not in (None, "") else default

    def secret_status(self) -> list[dict[str, Any]]:
        names = list(KNOWN_SECRETS) + [k for k in self.secrets if k not in KNOWN_SECRETS and k != "device_token"]
        out = []
        for n in names:
            env = ENV_SECRETS.get(n) or f"INKDASH_{n.upper()}"
            help_, is_secret = KNOWN_SECRETS.get(n, ("", True))
            val = self.secret(n)
            out.append({"name": n, "help": help_, "secret": is_secret, "set": bool(val),
                        "from_env": bool(os.environ.get(env)), "env": env,
                        "value": "" if is_secret else val,
                        "preview": (val[:4] + "…") if val and is_secret else ""})
        return out

    @property
    def device(self) -> dict:
        return self.settings.get("device") or {}

    @property
    def data(self) -> dict:
        """Settings view used by widgets (location, units)."""
        return self.settings

    @property
    def orientation(self) -> str:
        return self.device.get("orientation", "landscape")

    @property
    def clock12(self) -> bool:
        """12-hour times (5:52pm) instead of 24-hour (17:52), everywhere: web UI and X4."""
        return str(self.settings.get("clock", "24")) == "12"

    @property
    def timezone(self) -> str:
        """The container's TZ variable (Unraid sets it); UTC without a valid one."""
        from zoneinfo import ZoneInfo

        tz = os.environ.get("TZ") or "UTC"
        try:
            ZoneInfo(tz)
        except Exception:
            return "UTC"
        return tz

    def visible(self, did: str | None) -> bool:
        return bool(did) and did in self.dashboards

    def slot_ids(self) -> list[str | None]:
        """Dashboards on the four front buttons (None: an empty button)."""
        slots = list(self.settings.get("slots") or [])
        slots = (slots + [None] * SLOTS)[:SLOTS]
        return [s if self.visible(s) else None for s in slots]

    @property
    def timeline(self) -> list[dict]:
        return [b for b in self.settings.get("timeline") or [] if isinstance(b, dict)]

    def timeline_dashboards(self) -> list[str]:
        out: list[str] = []
        for b in self.timeline:
            for did in b.get("dashboards") or []:
                if did not in out:
                    out.append(did)
        return out

    def get_dashboard(self, did: str | None) -> dict | None:
        if not did or did not in self.dashboards:
            return None
        d = dict(self.dashboards[did])
        d.setdefault("orientation", self.orientation)
        d["id"] = did
        return d


# ---- validation --------------------------------------------------------------------
_HHMM = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")


def _as_template(d: dict) -> dict | None:
    """A dashboard of your own whose layout is exactly a bundled template's (filled in
    with some values) as {template, variables, name}; None if it differs anywhere."""
    from .sources import _PH, substitute, templates

    best = None
    cands = [(tid, lay) for tid, t in templates().items()
             for lay in (t["data"], t["data"].get("portrait")) if isinstance(lay, dict)]
    for tid, t in cands:
        tw, dw = t.get("widgets") or [], d.get("widgets") or []
        if len(tw) != len(dw) or t.get("grid") != d.get("grid"):
            continue
        values: dict = {}
        ok = True
        for a, b in zip(tw, dw):
            if a.get("type") != b.get("type"):
                ok = False
                break
            for k, v in (a.get("options") or {}).items():
                m = _PH.fullmatch(str(v).strip()) if isinstance(v, str) else None
                if m and k in (b.get("options") or {}):
                    values[m.group(1)] = b["options"][k]
        if not ok:
            continue
        values = {k: v for k, v in values.items() if k in (templates()[tid].get("variables") or {})}
        filled = substitute({k: t.get(k) for k in ("grid", "style", "widgets")}, values)
        mine = {k: d.get(k) for k in ("grid", "style", "widgets")}
        if filled == mine and (best is None or len(values) < len(best[1])):
            best = (tid, values)  # the closest: the Daily Review over Highlights with source review
    if best is None:
        return None
    out = {"template": best[0]} | ({"variables": best[1]} if best[1] else {})
    if d.get("name"):
        out["name"] = d["name"]
    if d.get("description") and d["description"] != templates()[best[0]]["description"]:
        out["description"] = d["description"]
    return out


def validate_settings(s: dict) -> None:
    dev = s.get("device") or {}
    if dev.get("orientation", "landscape") not in ORIENTATIONS:
        raise ConfigError(f"device.orientation must be one of {', '.join(ORIENTATIONS)}")
    lv = dev.get("gray_levels") or [0, 85, 170, 255]
    if not (isinstance(lv, list) and len(lv) == 4 and all(0 <= int(v) <= 255 for v in lv)):
        raise ConfigError("device.gray_levels must be four values 0-255")
    times = dev.get("sync_times") or []
    if not (isinstance(times, list) and 1 <= len(times) <= 12 and all(_HHMM.match(str(t)) for t in times)):
        raise ConfigError('device.sync_times must be 1-12 times like "06:00"')
    if str(s.get("clock", "24")) not in ("12", "24"):
        raise ConfigError('clock must be "12" or "24"')
    if s.get("units", "metric") not in ("metric", "imperial"):
        raise ConfigError("units must be metric or imperial")
    slots = s.get("slots") or []
    if not isinstance(slots, list) or len(slots) > SLOTS:
        raise ConfigError("slots must be a list of up to 4 dashboard ids")
    tl = s.get("timeline") or []
    if not isinstance(tl, list):
        raise ConfigError("timeline must be a list of blocks")
    for i, blk in enumerate(tl):
        if not isinstance(blk, dict):
            raise ConfigError(f"timeline block {i + 1}: must be a mapping")
        for k in ("from", "to"):
            if not _HHMM.match(str(blk.get(k, ""))):
                raise ConfigError(f"timeline block {i + 1}: `{k}` must be HH:MM")
        if not isinstance(blk.get("dashboards"), list) or not blk["dashboards"]:
            raise ConfigError(f"timeline block {i + 1}: needs at least one dashboard")
        if "stay" in blk and not isinstance(blk["stay"], list):
            raise ConfigError(f"timeline block {i + 1}: `stay` must be a list of dashboards")
        if not 5 <= int(blk.get("every", 60) or 0) <= 1440:
            raise ConfigError(f"timeline block {i + 1}: `every` must be 5-1440 minutes")


def validate_dashboard(d: dict, settings: dict | None = None) -> None:
    default_or = ((settings or {}).get("device") or {}).get("orientation", "landscape")
    d.setdefault("orientation", default_or)
    if d["orientation"] not in ORIENTATIONS:
        raise ConfigError(f"orientation must be one of {', '.join(ORIENTATIONS)}")
    if "colors" in d and int(d["colors"]) not in (2, 4):
        raise ConfigError("colors must be 2 or 4")
    grid = d.get("grid", [4, 8])
    if not (isinstance(grid, list) and len(grid) == 2 and all(isinstance(v, int) and v > 0 for v in grid)):
        raise ConfigError("grid must be [columns, rows]")
    widgets = d.get("widgets") or []
    if not isinstance(widgets, list):
        raise ConfigError("widgets must be a list")
    for j, w in enumerate(widgets):
        if not isinstance(w, dict) or not w.get("type"):
            raise ConfigError(f"widget {j + 1}: needs a `type`")
        area = w.get("area", [0, 0, grid[0], grid[1]])
        if not (isinstance(area, list) and len(area) == 4 and all(isinstance(v, int) for v in area)):
            raise ConfigError(f"widget {j + 1} ({w['type']}): area must be [col, row, width, height]")
        c, r, cw, rh = area
        if c < 0 or r < 0 or cw < 1 or rh < 1 or c + cw > grid[0] or r + rh > grid[1]:
            raise ConfigError(f"widget {j + 1} ({w['type']}): area {area} falls outside the {grid[0]}x{grid[1]} grid")
        if w.get("options") is not None and not isinstance(w["options"], dict):
            raise ConfigError(f"widget {j + 1} ({w['type']}): options must be a mapping")


def validate_collections(c: dict) -> None:
    if not isinstance(c, dict):
        raise ConfigError("collections must be a mapping of id -> collection")
    for cid, col in c.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", str(cid)):
            raise ConfigError(f"collection id '{cid}': lowercase letters, digits and dashes")
        if not isinstance(col, dict) or not isinstance(col.get("items", []), list):
            raise ConfigError(f"collection '{cid}': needs an items list")
        for it in col.get("items", []):
            if not isinstance(it, dict) or not it.get("ref"):
                raise ConfigError(f"collection '{cid}': every item needs a ref")
