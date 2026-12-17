"""Widget base class, registry and the hot loader for /config/plugins.

A widget is a Python class with a unique `name`. Drop a .py file that defines
one into /config/plugins and it is picked up on the next render: no rebuild,
no container restart. Editing the file reloads it; deleting it unloads it.
Import errors are shown in the web UI instead of crashing the server.
"""
from __future__ import annotations

import importlib
import importlib.util
import logging
import pkgutil
import sys
import traceback
from pathlib import Path
from typing import Any

log = logging.getLogger("inkdash.plugins")

REGISTRY: dict[str, type["Widget"]] = {}
_ORIGIN: dict[str, str] = {}  # widget name -> "builtin" | plugin file path
_FILE_STATE: dict[str, float] = {}  # plugin path -> mtime loaded
PLUGIN_ERRORS: dict[str, str] = {}
_current_origin = "builtin"


class Widget:
    """Subclass this, set `name`, implement `fetch` and/or `draw`.

    Class attributes:
      name         unique id used as `type:` in the dashboard YAML
      title        human name shown in the web UI
      description  one or two sentences for the UI
      options      {option: {"default": .., "help": "..", "type": "str|int|float|bool|list|dict"}}
      ttl          seconds fetched data stays fresh (the scheduler refetches in the background)
      secrets      names of secrets this widget needs (shown in the UI)
      source       id of the data source it belongs to (optional; you can also assign it
                   to one of your sources on the Data sources tab)
      side_buttons what the side buttons do (it reads ctx.page), e.g. "earlier / later items";
                   leave empty if they do nothing, and the UI hides that setting
    """

    name: str = ""
    title: str = ""
    description: str = ""
    options: dict[str, dict[str, Any]] = {}
    ttl: int = 900
    secrets: list[str] = []
    source: str | None = None
    side_buttons: str = ""  # what the side buttons do with this widget, e.g. "previous / next highlight"

    def __init__(self, opts: dict[str, Any] | None = None):
        self.opts = {k: v.get("default") for k, v in self.options.items()}
        self.opts.update(opts or {})

    async def fetch(self, ctx) -> Any:
        """Get data from the network. Runs in the background; result is cached for `ttl`."""
        return None

    def cache_key(self, ctx) -> str:
        """Override if fetched data depends on more than the options (e.g. the page)."""
        return ""

    def page_count(self, data) -> int | None:
        """Return how many pages this widget has (side buttons cycle them), or None."""
        return None

    def current_item(self, data) -> int:
        """In absolute mode (ctx.absolute, synced to the X4): which item number is the one to
        show now, e.g. today's artwork. Item numbers run 0..page_count-1 in a stable order."""
        return 0

    def draw(self, c, data, ctx) -> None:
        raise NotImplementedError


def register(cls: type[Widget]) -> type[Widget]:
    """Class decorator: @register"""
    if not cls.name:
        raise ValueError(f"{cls.__name__} has no `name`")
    prev = _ORIGIN.get(cls.name)
    if prev and prev != _current_origin and prev == "builtin":
        log.info("plugin %s overrides builtin widget %s", _current_origin, cls.name)
    REGISTRY[cls.name] = cls
    _ORIGIN[cls.name] = _current_origin
    return cls


def load_builtins() -> None:
    global _current_origin
    from . import widgets

    _current_origin = "builtin"
    for mod in pkgutil.iter_modules(widgets.__path__):
        try:
            importlib.import_module(f"{widgets.__name__}.{mod.name}")
        except Exception:
            PLUGIN_ERRORS[f"builtin:{mod.name}"] = traceback.format_exc(limit=4)
            log.exception("builtin widget %s failed", mod.name)


def sync_plugins(plugin_dir: Path) -> None:
    """Load new/changed plugin files and unload deleted ones. Cheap; call often."""
    global _current_origin
    plugin_dir.mkdir(parents=True, exist_ok=True)
    present = {str(p): p.stat().st_mtime for p in sorted(plugin_dir.glob("*.py")) if not p.name.startswith("_")}

    for path in list(_FILE_STATE):
        if path not in present:
            _unload(path)

    for path, mtime in present.items():
        if _FILE_STATE.get(path) == mtime:
            continue
        _unload(path)
        _current_origin = path
        modname = f"inkdash_plugin_{Path(path).stem}"
        try:
            spec = importlib.util.spec_from_file_location(modname, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[modname] = module
            spec.loader.exec_module(module)
            PLUGIN_ERRORS.pop(path, None)
            log.info("loaded plugin %s", path)
        except Exception:
            PLUGIN_ERRORS[path] = traceback.format_exc(limit=6)
            log.error("plugin %s failed:\n%s", path, PLUGIN_ERRORS[path])
        finally:
            _FILE_STATE[path] = mtime
            _current_origin = "builtin"


def _unload(path: str) -> None:
    for name, origin in list(_ORIGIN.items()):
        if origin == path:
            REGISTRY.pop(name, None)
            _ORIGIN.pop(name, None)
    _FILE_STATE.pop(path, None)
    PLUGIN_ERRORS.pop(path, None)
    sys.modules.pop(f"inkdash_plugin_{Path(path).stem}", None)
    from . import sources

    sources.forget_file(path)
    # a builtin that the plugin had overridden comes back
    load_builtins_if_missing()


def load_builtins_if_missing() -> None:
    from . import widgets

    for mod in pkgutil.iter_modules(widgets.__path__):
        full = f"{widgets.__name__}.{mod.name}"
        if full in sys.modules:
            m = sys.modules[full]
            for obj in vars(m).values():
                if isinstance(obj, type) and issubclass(obj, Widget) and obj.name and obj.name not in REGISTRY:
                    REGISTRY[obj.name] = obj
                    _ORIGIN[obj.name] = "builtin"


def describe() -> list[dict[str, Any]]:
    out = []
    for name, cls in sorted(REGISTRY.items()):
        out.append({
            "name": name,
            "title": cls.title or name,
            "description": cls.description,
            "options": cls.options,
            "secrets": cls.secrets,
            "ttl": cls.ttl if isinstance(cls.ttl, int) else None,
            "origin": _ORIGIN.get(name, "builtin"),
            "side_buttons": getattr(cls, "side_buttons", "") or "",
        })
    return out


_last_sync = 0.0


def sync_plugins_cached(min_interval: float = 2.0) -> None:
    """sync_plugins() at most every `min_interval` seconds."""
    import time

    from .config import PLUGIN_DIR

    global _last_sync
    if time.time() - _last_sync >= min_interval:
        _last_sync = time.time()
        sync_plugins(PLUGIN_DIR)
