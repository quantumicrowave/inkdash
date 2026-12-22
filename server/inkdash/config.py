"""Configuration on disk, all reloaded automatically when files change:

  /config/settings.yaml         device, buttons (slots), rotations, the day   (Device and Rotations tabs)
  /config/dashboards/<id>.yaml  one file per dashboard                        (Dashboards tab)
  /config/art/library.yaml      artworks (picture, label, tuning), collections   (Art tab)
  /config/highlight-lists.yaml  the highlight lists                           (Highlights tab)
  /config/photo-lists.yaml      the photo lists and On this day               (Photos tab)
  /config/secrets.yaml          keys and tokens                               (Connections tab)
"""
from __future__ import annotations

import os
import copy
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
SECRETS_FILE = CONFIG_DIR / "secrets.yaml"
DASH_DIR = CONFIG_DIR / "dashboards"
DATA_DIR = CONFIG_DIR / "data"
ART_DIR = CONFIG_DIR / "art"
LIBRARY_FILE = ART_DIR / "library.yaml"
HIGHLIGHT_LISTS_FILE = CONFIG_DIR / "highlight-lists.yaml"
PHOTO_LISTS_FILE = CONFIG_DIR / "photo-lists.yaml"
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
    "immich_url": ("Immich server address, e.g. http://immich_server:2283", False),
    "immich_key": ("Immich API key (Account settings → API keys; album.read, asset.read, asset.view)", True),
}

DEVICE_W, DEVICE_H = 800, 480
SLOTS = 4
ORIENTATIONS = ("landscape", "landscape_flipped", "portrait", "portrait_flipped")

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
    # what the X4 shows by itself: rotations (dashboards taking turns), and the day split
    # into parts, each playing one rotation (or none: the screen stays as it is)
    "rotations": {"all-day": {"name": "All day", "dashboards": ["highlights", "art"], "minutes": {"art": 60}}},
    "day": [{"at": "06:00", "rotation": "all-day"}],
}
WHOLE_KEYS = ("rotations", "day")  # given as a whole, never merged with the defaults
DEFAULT_DASHBOARDS = ("weather", "reading", "highlights", "art")  # on the buttons of a new install
CUSTOM_KEYS = ("variables", "name", "description", "side")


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
        digits = "[0-9]" * 8 + "-" + "[0-9]" * 6  # only this file's: "art" isn't "art-2"
        for old in sorted(BACKUP_DIR.glob(f"{path.stem}-{digits}{path.suffix}"))[:-20]:
            old.unlink()


class Config:
    def __init__(self):
        self._lock = threading.Lock()
        self._sig: tuple = ()
        self.settings: dict[str, Any] = deep_merge(DEFAULT_SETTINGS, {})
        self.dashboards: dict[str, dict] = {}  # resolved (template layouts filled in)
        self.raw: dict[str, dict] = {}         # as written in the files
        self.dash_errors: dict[str, str] = {}
        self.art: dict[str, Any] = {"artworks": {}, "collections": {}}
        self.highlight_lists: dict[str, Any] = {}
        self.photo_lists: dict[str, Any] = {}
        self.secrets: dict[str, Any] = {}
        self.error: str | None = None
        self.bootstrap()
        self.split_on_this_day()
        self.reload(force=True)
        self.tidy()

    # ---- setup ------------------------------------------------------------------
    def bootstrap(self) -> None:
        for d in (CONFIG_DIR, DATA_DIR, ART_DIR, FIRMWARE_DIR, BACKUP_DIR, DASH_DIR):
            d.mkdir(parents=True, exist_ok=True)
        if not SETTINGS_FILE.exists():
            atomic_write(SETTINGS_FILE, (EXAMPLE_DIR / "settings.yaml").read_text(encoding="utf-8"))
        if not any(DASH_DIR.glob("*.yaml")):
            for t in DEFAULT_DASHBOARDS:
                d = {"template": t}
                if t == "weather":  # somewhere to start from; search your own place in its settings
                    d["variables"] = {"place": dict(DEFAULT_SETTINGS["location"]), "units": "metric"}
                atomic_write(DASH_DIR / f"{t}.yaml", dump_yaml(d))
        self._art_examples()
        sec = read_yaml(SECRETS_FILE)
        if not sec.get("device_token") and not os.environ.get(ENV_SECRETS["device_token"]):
            sec["device_token"] = pysecrets.token_urlsafe(18)
            for k in KNOWN_SECRETS:
                sec.setdefault(k, "")
            atomic_write(SECRETS_FILE, dump_yaml(sec))
            os.chmod(SECRETS_FILE, 0o600)

    def _art_examples(self) -> None:
        """The public-domain works inkdash ships with go to /config/art/examples. A new
        library starts with them as artworks, in a "Default" collection."""
        src, dst = EXAMPLE_DIR / "art", ART_DIR / "examples"
        dst.mkdir(parents=True, exist_ok=True)
        for p in src.glob("*"):
            if p.suffix in (".jpg", ".txt") and not (dst / p.name).exists():
                shutil.copy(p, dst / p.name)
        if LIBRARY_FILE.exists():
            return
        artworks: dict = {}
        classics = []
        for p in sorted(src.glob("*.jpg")):
            lines = (p.with_suffix(".txt").read_text(encoding="utf-8").splitlines() + [""] * 4) \
                if p.with_suffix(".txt").exists() else [""] * 4
            artworks[p.stem] = {"file": f"examples/{p.name}", "title": lines[0], "artist": lines[1],
                                "year": lines[2], "place": lines[3]}
            classics.append(p.stem)
        cols = {"classics": {"name": "Default", "items": classics}}
        atomic_write(LIBRARY_FILE, dump_yaml({"artworks": artworks, "collections": cols}))

    def tidy(self) -> None:
        """Dashboards that only follow a template, unchanged, live on the buttons (or the
        schedule): taken off everywhere, they go. Anything you changed stays in the library."""
        used = set(self.settings.get("slots") or []) | set(self.day_dashboards())
        gone = False
        for did, raw in list(self.raw.items()):
            if raw.get("template") and did not in used and not any(k in raw for k in CUSTOM_KEYS):
                (DASH_DIR / f"{did}.yaml").unlink(missing_ok=True)
                gone = True
        if gone:
            self.reload(force=True)

    def split_on_this_day(self) -> None:
        """Until 1.13 "on this day" was a kind of photo list; now it has a template of its own and
        its settings a fixed place (ON_THIS_DAY). Converts the lists and the dashboards that
        play them, once; a list's old `fit` and `caption` move to its defaults."""
        try:
            data = read_yaml(PHOTO_LISTS_FILE) if PHOTO_LISTS_FILE.exists() else {}
        except Exception:
            return  # reload reports it
        lists = data.get("lists") or {}
        if data.get("split") or not lists:
            return
        for l in lists.values():
            if isinstance(l, dict):
                fit, caption = l.pop("fit", None), l.pop("caption", None)
                own = l.setdefault("defaults", {})
                if fit:
                    own.setdefault("fit", fit)
                if caption is False:
                    own.setdefault("caption", "none")
        old = [lid for lid, l in lists.items() if isinstance(l, dict) and l.get("source") == ON_THIS_DAY]
        if old:
            first = next(iter(lists))
            keep: dict[str, Any] = {"photos": {}, "hidden": []}
            for lid in old:
                l = lists.pop(lid)
                keep["photos"] = (l.get("photos") or {}) | keep["photos"]
                keep["hidden"] += [x for x in l.get("hidden") or [] if x not in keep["hidden"]]
                keep.setdefault("defaults", l["defaults"])
            for p in DASH_DIR.glob("*.yaml"):
                try:
                    raw = read_yaml(p)
                except Exception:
                    continue

                def plays(lid):  # a list that is gone means the first one
                    return lid in old or (lid not in lists and first in old)

                changed = False
                if raw.get("template") == "immich" and plays((raw.get("variables") or {}).get("list")):
                    raw["template"], changed = ON_THIS_DAY, True
                    raw.pop("variables", None)
                for w in raw.get("widgets") or []:
                    if isinstance(w, dict) and w.get("type") == "immich" and plays((w.get("options") or {}).get("list")):
                        w["type"], changed = "on_this_day", True
                        w.pop("options", None)
                if changed:
                    _backup(p)
                    atomic_write(p, dump_yaml(raw))
            lists[ON_THIS_DAY] = {k: v for k, v in keep.items() if v}
        _backup(PHOTO_LISTS_FILE)
        atomic_write(PHOTO_LISTS_FILE, dump_yaml({"split": True, "lists": lists}))

    @property
    def album_lists(self) -> dict[str, Any]:
        """The photo lists you make, without On this day."""
        return {k: v for k, v in (self.photo_lists or {}).items() if k != ON_THIS_DAY}

    # ---- reload -----------------------------------------------------------------
    def _signature(self) -> tuple:
        files = [SETTINGS_FILE, SECRETS_FILE, LIBRARY_FILE, HIGHLIGHT_LISTS_FILE, PHOTO_LISTS_FILE, *sorted(DASH_DIR.glob("*.yaml"))]
        return tuple((str(p), p.stat().st_mtime) for p in files if p.exists())

    def reload(self, force: bool = False) -> None:
        sig = self._signature()
        if not force and sig == self._sig:
            return
        with self._lock:
            errors = []
            try:
                s = _whole(read_yaml(SETTINGS_FILE))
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
                lib = read_yaml(LIBRARY_FILE)
                self.art = {"artworks": lib.get("artworks") or {}, "collections": lib.get("collections") or {}}
                c = self.art["collections"].get("classics")
                if isinstance(c, dict) and c.get("name") == "Public domain classics":  # renamed in 1.13
                    c["name"] = "Default"
            except Exception as e:
                errors.append(f"library.yaml: {e}")
            try:
                self.highlight_lists = read_yaml(HIGHLIGHT_LISTS_FILE).get("lists") or {} \
                    if HIGHLIGHT_LISTS_FILE.exists() else dict(DEFAULT_HIGHLIGHT_LISTS)
            except Exception as e:
                errors.append(f"highlight-lists.yaml: {e}")
            try:
                lists = read_yaml(PHOTO_LISTS_FILE).get("lists") or {} if PHOTO_LISTS_FILE.exists() else {}
                own = lists.pop(ON_THIS_DAY, None) or {}
                self.photo_lists = lists | {ON_THIS_DAY: own | {"name": "On this day", "source": ON_THIS_DAY}}
            except Exception as e:
                errors.append(f"photo-lists.yaml: {e}")
            try:
                self.secrets = read_yaml(SECRETS_FILE)
            except Exception as e:
                errors.append(f"secrets.yaml: {e}")
            self.error = "; ".join(errors) or None
            self._sig = sig

    # ---- writes -------------------------------------------------------------------
    def save_settings(self, data: dict) -> None:
        s = _whole(data)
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
        rot = copy.deepcopy(s.get("rotations") or {})
        for r in rot.values():
            r["dashboards"] = [x for x in r.get("dashboards") or [] if x != did]
            if isinstance(r.get("stay"), list):
                r["stay"] = [x for x in r["stay"] if x != did]
            if isinstance(r.get("minutes"), dict):
                r["minutes"] = {k: v for k, v in r["minutes"].items() if k != did}
        s["rotations"] = rot
        self.save_settings(s)

    @property
    def collections(self) -> dict:
        return self.art.get("collections") or {}

    def save_art(self, art: dict) -> None:
        validate_art(art)
        _backup(LIBRARY_FILE)
        atomic_write(LIBRARY_FILE, dump_yaml({"artworks": art["artworks"], "collections": art["collections"]}))
        self.reload(force=True)

    def save_highlight_lists(self, lists: dict) -> None:
        validate_highlight_lists(lists)
        if HIGHLIGHT_LISTS_FILE.exists():
            _backup(HIGHLIGHT_LISTS_FILE)
        atomic_write(HIGHLIGHT_LISTS_FILE, dump_yaml({"lists": lists}))
        self.reload(force=True)

    def save_photo_lists(self, lists: dict) -> None:
        validate_photo_lists(lists)
        for lid, l in lists.items():
            if (lid == ON_THIS_DAY) != (l.get("source") == ON_THIS_DAY):
                raise ConfigError(f"photo list '{lid}': '{ON_THIS_DAY}' is the one list that isn't albums")
        if ON_THIS_DAY not in lists:  # always there
            lists = lists | {ON_THIS_DAY: (self.photo_lists or {}).get(ON_THIS_DAY) or {}}
        if PHOTO_LISTS_FILE.exists():
            _backup(PHOTO_LISTS_FILE)
        atomic_write(PHOTO_LISTS_FILE, dump_yaml({"split": True, "lists": lists}))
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
    def rotations(self) -> dict[str, dict]:
        return {k: v for k, v in (self.settings.get("rotations") or {}).items() if isinstance(v, dict)}

    @property
    def day(self) -> list[dict]:
        """The day's parts, sorted by start time."""
        parts = [p for p in self.settings.get("day") or [] if isinstance(p, dict)]
        return sorted(parts, key=lambda p: _minutes(p.get("at", "00:00")))

    def day_dashboards(self) -> list[str]:
        """Dashboards in a rotation the day plays."""
        out: list[str] = []
        rot = self.rotations
        for p in self.day:
            for did in (rot.get(p.get("rotation") or "") or {}).get("dashboards") or []:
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


def _minutes(hhmm: str) -> int:
    h, m = str(hhmm).split(":")
    return int(h) * 60 + int(m)


def _whole(raw: dict) -> dict:
    """Settings with the defaults filled in; rotations and the day are taken as given."""
    raw = dict(raw or {})
    s = deep_merge({k: v for k, v in DEFAULT_SETTINGS.items() if k not in WHOLE_KEYS}, raw)
    for k in WHOLE_KEYS:
        s[k] = copy.deepcopy(raw[k] if k in raw else DEFAULT_SETTINGS[k])
    return s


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
    rot = s.get("rotations") or {}
    if not isinstance(rot, dict):
        raise ConfigError("rotations must be a mapping of id -> rotation")
    for rid, r in rot.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", str(rid)):
            raise ConfigError(f"rotation id '{rid}': lowercase letters, digits and dashes")
        if not isinstance(r, dict) or not isinstance(r.get("dashboards", []), list):
            raise ConfigError(f"rotation '{rid}': dashboards must be a list")
        if "stay" in r and not isinstance(r["stay"], list):
            raise ConfigError(f"rotation '{rid}': `stay` must be a list of dashboards")
        mins = r.get("minutes") or {}
        if not isinstance(mins, dict) or any(not 1 <= int(v or 0) <= 1440 for v in mins.values()):
            raise ConfigError(f"rotation '{rid}': each dashboard's minutes must be 1-1440")
    day = s.get("day") or []
    if not isinstance(day, list):
        raise ConfigError("day must be a list of parts")
    seen = set()
    for i, p in enumerate(day):
        if not isinstance(p, dict) or not _HHMM.match(str(p.get("at", ""))):
            raise ConfigError(f"day part {i + 1}: `at` must be HH:MM")
        if _minutes(p["at"]) in seen:
            raise ConfigError(f"day: two parts start at {p['at']}")
        seen.add(_minutes(p["at"]))
        if p.get("rotation") and p["rotation"] not in rot:
            raise ConfigError(f"day part at {p['at']}: no rotation '{p['rotation']}'")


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


def new_art_id(artworks: dict, base: str) -> str:
    base = slugify(base)[:40] or "artwork"
    aid, n = base, 2
    while aid in artworks:
        aid, n = f"{base}-{n}", n + 1
    return aid


def validate_art(art: dict) -> None:
    arts, cols = art.get("artworks"), art.get("collections")
    if not isinstance(arts, dict) or not isinstance(cols, dict):
        raise ConfigError("the art library needs artworks and collections")
    for aid, a in arts.items():
        if not isinstance(a, dict) or not a.get("file"):
            raise ConfigError(f"artwork '{aid}': needs a file")
    for cid, col in cols.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", str(cid)):
            raise ConfigError(f"collection id '{cid}': lowercase letters, digits and dashes")
        if not isinstance(col, dict) or not isinstance(col.get("items", []), list):
            raise ConfigError(f"collection '{cid}': needs an items list")
        col["items"] = [i for i in col.get("items") or [] if i in arts]  # artworks deleted since go


# Highlight lists: named rules a Readwise Highlights dashboard plays. New highlights that
# match join at the next sync.
DEFAULT_HIGHLIGHT_LISTS = {"favourites": {"name": "Favourites", "source": "favorites", "min_words": 6}}
LIST_KEYS = {"name", "source", "categories", "min_words", "max_words", "books", "exclude_books", "authors", "tags"}


ON_THIS_DAY = "on-this-day"  # the settings of the On this day photos, kept with the photo lists
PHOTO_KEYS = {"name", "albums", "order", "hidden", "defaults", "photos", "source"}


def validate_photo_lists(lists: dict) -> None:
    if not isinstance(lists, dict):
        raise ConfigError("photo lists: a mapping of id -> list")
    for lid, l in lists.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", str(lid)):
            raise ConfigError(f"photo list id '{lid}': lowercase letters, digits and dashes")
        if not isinstance(l, dict) or not isinstance(l.get("albums", []), list):
            raise ConfigError(f"photo list '{lid}': albums must be a list of Immich album ids")
        if l.get("source", "albums") not in ("albums", "on-this-day"):
            raise ConfigError(f"photo list '{lid}': source is albums or on-this-day")
        if l.get("order", "shuffle") not in ("shuffle", "newest", "oldest"):
            raise ConfigError(f"photo list '{lid}': order is shuffle, newest or oldest")
        unknown = set(l) - PHOTO_KEYS
        if unknown:
            raise ConfigError(f"photo list '{lid}': unknown {', '.join(sorted(unknown))}")


def validate_highlight_lists(lists: dict) -> None:
    if not isinstance(lists, dict):
        raise ConfigError("highlight lists: a mapping of id -> list")
    for lid, l in lists.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", str(lid)):
            raise ConfigError(f"highlight list id '{lid}': lowercase letters, digits and dashes")
        if not isinstance(l, dict) or l.get("source", "favorites") not in ("favorites", "all"):
            raise ConfigError(f"highlight list '{lid}': source must be favorites or all")
        unknown = set(l) - LIST_KEYS
        if unknown:
            raise ConfigError(f"highlight list '{lid}': unknown {', '.join(sorted(unknown))}")
