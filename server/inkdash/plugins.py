"""The widget base class and the registry of built-in widgets."""
from __future__ import annotations

import importlib
import logging
import pkgutil
import traceback
from datetime import datetime, timedelta
from typing import Any

log = logging.getLogger("inkdash.widgets")

REGISTRY: dict[str, type["Widget"]] = {}
LOAD_ERRORS: dict[str, str] = {}


class Widget:
    """A built-in widget: set `name`, implement `fetch` and/or `draw`.

    Class attributes:
      name         unique id used as `type:` in the dashboard YAML
      title        human name shown in the web UI
      description  one or two sentences for the UI
      options      {option: {"default": .., "help": "..", "type": "str|int|float|bool|list|dict"}}
      ttl          seconds fetched data stays fresh
      secrets      names of secrets this widget needs
      side         what the X4's side buttons do on a dashboard led by this widget, (left, right):
                   "previous", "next", "hide" (a highlight never shows again) or "review"
                   (next, and past the last one the review is done); () if they do nothing
      side_help    the same in words, for the web UI
      rotates      how the day moves its items on: "continuous" (each turn shows the
                   next item, carrying on from day to day), "daily" (from the first item each
                   day) or None (always its own current item, e.g. today's weather)
      ahead_fetch  frames drawn ahead need other data, not only another stamp (tomorrow's photos):
                   fetch() is asked again with that time in ctx.now
    """

    name: str = ""
    title: str = ""
    description: str = ""
    options: dict[str, dict[str, Any]] = {}
    ttl: int = 900
    secrets: list[str] = []
    side: tuple[str, str] | tuple = ()
    side_help: str = ""
    rotates: str | None = None
    ahead_fetch: bool = False

    def __init__(self, opts: dict[str, Any] | None = None):
        self.opts = {k: v.get("default") for k, v in self.options.items()}
        self.opts.update(opts or {})

    async def fetch(self, ctx) -> Any:
        """Get data from the network. The result is cached for `ttl`."""
        return None

    def cache_key(self, ctx) -> str:
        """Override if fetched data depends on more than the options (e.g. the item)."""
        return ""

    def page_count(self, data) -> int | None:
        """How many items the side buttons step through, or None."""
        return None

    def current_item(self, data) -> int:
        """For widgets that don't rotate: which item is the one to show (e.g. the latest)."""
        return 0

    def item_id(self, data) -> str:
        """A stable id for the item drawn (a highlight's id), so the X4 can hide it."""
        return ""

    def stamp(self, ctx) -> str:
        """What else besides the data changes the drawing: the date for "today" and
        "yesterday", the hour for the weather. Frames are drawn ahead for each stamp."""
        return ""

    def changes(self, start: datetime, end: datetime) -> list[datetime]:
        """When `stamp` changes between start and end (the X4 is given those frames ahead)."""
        return []

    def draw(self, c, data, ctx) -> None:
        raise NotImplementedError

    def draw_done(self, c, data, ctx) -> None:
        """For side == ("previous", "review"): the screen after the last item."""


def register(cls: type[Widget]) -> type[Widget]:
    """Class decorator: @register"""
    if not cls.name:
        raise ValueError(f"{cls.__name__} has no `name`")
    REGISTRY[cls.name] = cls
    return cls


def load_builtins() -> None:
    from . import widgets

    for mod in pkgutil.iter_modules(widgets.__path__):
        try:
            importlib.import_module(f"{widgets.__name__}.{mod.name}")
        except Exception:
            LOAD_ERRORS[mod.name] = traceback.format_exc(limit=4)
            log.exception("widget module %s failed", mod.name)


def describe() -> list[dict[str, Any]]:
    return [{"name": name, "title": cls.title or name, "description": cls.description, "options": cls.options,
             "secrets": cls.secrets, "side_help": cls.side_help}
            for name, cls in sorted(REGISTRY.items())]


def clock(t, twelve: bool, hour_only: bool = False) -> str:
    """A time of day in the clock the settings ask for: 17:52 / 5:52pm (17:00 / 5pm with
    hour_only). `t` is a datetime or an "HH:MM" string."""
    if isinstance(t, str):
        try:
            h, m = (int(x) for x in t.strip()[:5].split(":"))
        except ValueError:
            return t
    else:
        h, m = t.hour, t.minute
    if not twelve:
        return f"{h:02d}:00" if hour_only else f"{h:02d}:{m:02d}"
    suffix = "am" if h < 12 else "pm"
    return f"{h % 12 or 12}{suffix}" if hour_only else f"{h % 12 or 12}:{m:02d}{suffix}"


def midnights(start: datetime, end: datetime) -> list[datetime]:
    """Each midnight after start, up to end (local time)."""
    out = []
    t = (start + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    while t <= end:
        out.append(t)
        t = (t + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return out
