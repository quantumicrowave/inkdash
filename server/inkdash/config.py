"""Configuration: /config/config.yaml (layout + settings) and /config/secrets.yaml.

Both are reloaded automatically when they change on disk, so editing them by
hand, from the web UI, or from a script all work the same way.
"""
from __future__ import annotations

import os
import secrets as pysecrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import yaml

CONFIG_DIR = Path(os.environ.get("INKDASH_CONFIG", "/config"))
CONFIG_FILE = CONFIG_DIR / "config.yaml"
SECRETS_FILE = CONFIG_DIR / "secrets.yaml"
DATA_DIR = CONFIG_DIR / "data"
PLUGIN_DIR = CONFIG_DIR / "plugins"
ART_DIR = CONFIG_DIR / "art"
FIRMWARE_DIR = CONFIG_DIR / "firmware"
BACKUP_DIR = DATA_DIR / "backups"

EXAMPLE_DIR = Path(__file__).parent / "example"

# secrets that may also come from environment variables (Unraid template fields)
ENV_SECRETS = {
    "device_token": "INKDASH_DEVICE_TOKEN",
    "readwise_token": "READWISE_TOKEN",
    "readwise_books_token": "READWISE_BOOKS_TOKEN",
    "home_assistant_url": "HA_URL",
    "home_assistant_token": "HA_TOKEN",
    "rijksmuseum_key": "RIJKSMUSEUM_KEY",
}

KNOWN_SECRETS = {
    "device_token": "Shared secret the X4 sends with every request. Generated on first start.",
    "readwise_token": "Readwise access token: https://readwise.io/access_token",
    "readwise_books_token": "Optional: only if the Readwise Books API needs a different token than readwise_token.",
    "home_assistant_url": "e.g. http://192.168.1.10:8123 (reachable from the container)",
    "home_assistant_token": "Home Assistant long-lived access token (Profile > Security)",
}

DEVICE_W, DEVICE_H = 800, 480
SLOTS = 4


class ConfigError(Exception):
    pass


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name}: top level must be a mapping")
    return data


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class Config:
    def __init__(self):
        self._lock = threading.Lock()
        self._mtimes: tuple[float, float] = (-1, -1)
        self.data: dict[str, Any] = {}
        self.secrets: dict[str, Any] = {}
        self.error: str | None = None
        self.bootstrap()
        self.reload(force=True)

    # ---- files ----------------------------------------------------------------
    def bootstrap(self) -> None:
        for d in (CONFIG_DIR, DATA_DIR, PLUGIN_DIR, ART_DIR, FIRMWARE_DIR, BACKUP_DIR):
            d.mkdir(parents=True, exist_ok=True)
        if not CONFIG_FILE.exists():
            shutil.copy(EXAMPLE_DIR / "config.yaml", CONFIG_FILE)
        example_plugin = PLUGIN_DIR / "_example_plugin.py"
        if not example_plugin.exists():
            shutil.copy(EXAMPLE_DIR / "example_plugin.py", example_plugin)
        sec = _read_yaml(SECRETS_FILE)
        if not sec.get("device_token") and not os.environ.get(ENV_SECRETS["device_token"]):
            sec["device_token"] = pysecrets.token_urlsafe(18)
            for k in KNOWN_SECRETS:
                sec.setdefault(k, "")
            _atomic_write(SECRETS_FILE, yaml.safe_dump(sec, sort_keys=False))
            os.chmod(SECRETS_FILE, 0o600)

    def reload(self, force: bool = False) -> None:
        try:
            m = (CONFIG_FILE.stat().st_mtime, SECRETS_FILE.stat().st_mtime if SECRETS_FILE.exists() else 0)
        except FileNotFoundError:
            self.bootstrap()
            m = (0, 0)
        if not force and m == self._mtimes:
            return
        with self._lock:
            try:
                data = _read_yaml(CONFIG_FILE)
                validate(data)
                self.data = data
                self.error = None
            except Exception as e:  # keep serving the last good config
                self.error = f"{type(e).__name__}: {e}"
            try:
                self.secrets = _read_yaml(SECRETS_FILE)
            except Exception as e:
                self.error = f"secrets.yaml: {e}"
            self._mtimes = m

    def raw_text(self) -> str:
        return CONFIG_FILE.read_text(encoding="utf-8")

    def save_text(self, text: str) -> None:
        data = yaml.safe_load(text) or {}
        if not isinstance(data, dict):
            raise ConfigError("top level must be a mapping")
        validate(data)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        if CONFIG_FILE.exists():
            shutil.copy(CONFIG_FILE, BACKUP_DIR / f"config-{stamp}.yaml")
            for old in sorted(BACKUP_DIR.glob("config-*.yaml"))[:-30]:
                old.unlink()
        _atomic_write(CONFIG_FILE, text)
        self.reload(force=True)

    def save_secrets(self, updates: dict[str, str]) -> None:
        sec = _read_yaml(SECRETS_FILE)
        for k, v in updates.items():
            if v is None:
                continue
            if v == "" and k not in KNOWN_SECRETS:
                sec.pop(k, None)
            else:
                sec[k] = v
        _atomic_write(SECRETS_FILE, yaml.safe_dump(sec, sort_keys=False))
        os.chmod(SECRETS_FILE, 0o600)
        self.reload(force=True)

    # ---- accessors ------------------------------------------------------------
    def secret(self, name: str, default: str = "") -> str:
        env = ENV_SECRETS.get(name) or f"INKDASH_{name.upper()}"
        if os.environ.get(env):
            return os.environ[env]
        v = self.secrets.get(name)
        return str(v) if v not in (None, "") else default

    def secret_status(self) -> list[dict[str, Any]]:
        names = list(KNOWN_SECRETS) + [k for k in self.secrets if k not in KNOWN_SECRETS]
        out = []
        for n in names:
            env = ENV_SECRETS.get(n) or f"INKDASH_{n.upper()}"
            out.append({
                "name": n,
                "help": KNOWN_SECRETS.get(n, ""),
                "set": bool(self.secret(n)),
                "from_env": bool(os.environ.get(env)),
                "env": env,
                "preview": (self.secret(n)[:4] + "…") if self.secret(n) and n != "device_token" else "",
            })
        return out

    @property
    def device(self) -> dict:
        return self.data.get("device") or {}

    @property
    def orientation(self) -> str:
        """How the X4 is held; also used for its own menus and button order."""
        return self.device.get("orientation", "landscape")

    @property
    def timezone(self) -> str:
        return self.device.get("timezone") or os.environ.get("TZ") or "UTC"

    @property
    def dashboards(self) -> list[dict]:
        return self.data.get("dashboards") or []

    def slot_dashboards(self) -> list[dict]:
        """Dashboards bound to the X4's four front buttons, in button order."""
        dashes = self.dashboards
        explicit = {d["button"]: d for d in dashes if isinstance(d.get("button"), int)}
        if explicit:
            return [explicit[b] for b in sorted(explicit) if 1 <= b <= SLOTS]
        return [d for d in dashes if not d.get("disabled")][:SLOTS]


ORIENTATIONS = ("landscape", "landscape_flipped", "portrait", "portrait_flipped")


def validate(data: dict) -> None:
    """Checks the config and fills defaults in place (dashboard orientation)."""
    device = data.get("device") or {}
    default_or = device.get("orientation", "landscape")
    if default_or not in ORIENTATIONS:
        raise ConfigError("device.orientation must be landscape, landscape_flipped, portrait or portrait_flipped")
    dashes = data.get("dashboards")
    if dashes is None:
        raise ConfigError("missing `dashboards:` list")
    if not isinstance(dashes, list) or not dashes:
        raise ConfigError("`dashboards:` must be a non-empty list")
    seen = set()
    for i, d in enumerate(dashes):
        where = f"dashboards[{i}]"
        if not isinstance(d, dict):
            raise ConfigError(f"{where} must be a mapping")
        name = d.get("name") or f"#{i + 1}"
        where = f"dashboard '{name}'"
        if name in seen:
            raise ConfigError(f"{where}: duplicate name")
        seen.add(name)
        d.setdefault("orientation", default_or)
        if d["orientation"] not in ORIENTATIONS:
            raise ConfigError(f"{where}: orientation must be one of {', '.join(ORIENTATIONS)}")
        grid = d.get("grid", [4, 8])
        if not (isinstance(grid, list) and len(grid) == 2 and all(isinstance(v, int) and v > 0 for v in grid)):
            raise ConfigError(f"{where}: grid must be [columns, rows]")
        if "button" in d and d["button"] not in (1, 2, 3, 4):
            raise ConfigError(f"{where}: button must be 1-4")
        widgets = d.get("widgets") or []
        if not isinstance(widgets, list):
            raise ConfigError(f"{where}: widgets must be a list")
        for j, w in enumerate(widgets):
            if not isinstance(w, dict) or not w.get("type"):
                raise ConfigError(f"{where} widget {j + 1}: needs a `type`")
            area = w.get("area", [0, 0, grid[0], grid[1]])
            if not (isinstance(area, list) and len(area) == 4 and all(isinstance(v, int) for v in area)):
                raise ConfigError(f"{where} widget {j + 1} ({w['type']}): area must be [col, row, width, height]")
            c, r, cw, rh = area
            if c < 0 or r < 0 or cw < 1 or rh < 1 or c + cw > grid[0] or r + rh > grid[1]:
                raise ConfigError(
                    f"{where} widget {j + 1} ({w['type']}): area {area} falls outside the {grid[0]}x{grid[1]} grid")
            if w.get("options") is not None and not isinstance(w["options"], dict):
                raise ConfigError(f"{where} widget {j + 1} ({w['type']}): options must be a mapping")
