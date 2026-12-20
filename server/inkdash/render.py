"""Turns a dashboard definition into a frame for the X4."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from PIL import Image

from . import plugins
from .canvas import GRAY4, Canvas, nearest
from .config import DEVICE_H, DEVICE_W, Config
from .store import Http, State

log = logging.getLogger("inkdash.render")

FETCH_TIMEOUT = 20
STATUS_STRIP_H = 28  # top margin kept clear for the status badge and the side-button hints
SIDE_ICONS = 2  # 2: frames carry no side-button icons (the X4 draws them while awake); part of every key


@dataclass
class Context:
    """Everything a widget may need besides its options."""
    cfg: Config
    http: Http
    state: State
    now: datetime
    page: int = 0
    dashboard: dict = field(default_factory=dict)
    device: dict = field(default_factory=dict)  # last telemetry from the X4
    preview: bool = False
    # Synced to the X4 (inkdash 1.7+): `page` is an item number in a stable order
    # (0..count-1) instead of an offset from the automatic choice, so a saved frame
    # keeps showing the same item; widgets report which item is current themselves.
    absolute: bool = False

    @property
    def tz(self) -> ZoneInfo:
        return self.now.tzinfo  # type: ignore[return-value]

    @property
    def location(self) -> dict:
        return self.cfg.data.get("location") or {}

    @property
    def clock12(self) -> bool:
        return self.cfg.clock12

    @property
    def units(self) -> str:
        return self.cfg.data.get("units", "metric")

    def secret(self, name: str, default: str = "") -> str:
        return self.cfg.secret(name, default)

    def require(self, *names: str) -> list[str]:
        missing = [n for n in names if not self.secret(n)]
        if missing:
            raise MissingSecret(", ".join(missing))
        return [self.secret(n) for n in names]

    def page_index(self, n: int) -> int:
        return self.page % n if n > 0 else 0


class MissingSecret(Exception):
    pass


@dataclass
class CacheEntry:
    data: Any = None
    fetched: float = 0
    expires: float = 0
    error: str | None = None


class DataCache:
    """Widget data, keyed by widget type + options. Stale data is kept and used
    when a refresh fails, so a flaky API never blanks the screen."""

    def __init__(self):
        self.entries: dict[str, CacheEntry] = {}
        self.locks: dict[str, asyncio.Lock] = {}

    @staticmethod
    def key(widget: plugins.Widget, ctx: Context) -> str:
        # global settings that change what fetch() returns are part of the key
        glob = [ctx.units, ctx.location, ctx.cfg.timezone, ctx.absolute]
        raw = json.dumps([widget.name, widget.opts, widget.cache_key(ctx), glob], sort_keys=True, default=str)
        return hashlib.sha1(raw.encode()).hexdigest()

    async def get(self, widget: plugins.Widget, ctx: Context, force: bool = False) -> CacheEntry:
        k = self.key(widget, ctx)
        e = self.entries.get(k)
        if e and not force and e.expires > time.time():
            return e
        lock = self.locks.setdefault(k, asyncio.Lock())
        async with lock:
            e = self.entries.get(k) or CacheEntry()
            if not force and e.expires > time.time():
                return e
            try:
                data = await asyncio.wait_for(widget.fetch(ctx), FETCH_TIMEOUT)
                e = CacheEntry(data=data, fetched=time.time(), expires=time.time() + max(5, widget.ttl))
            except MissingSecret as ex:
                e.error = f"Missing secret: {ex}. Add it on the Data sources tab."
                e.expires = time.time() + 30
            except Exception as ex:  # keep stale data, retry soon
                e.error = f"{type(ex).__name__}: {ex}" if str(ex) else type(ex).__name__
                e.expires = time.time() + min(300, max(30, widget.ttl // 4))
                log.warning("%s fetch failed: %s", widget.name, e.error)
            self.entries[k] = e
            if len(self.entries) > 600:  # rotating items make new keys every hour: drop the stale ones
                cutoff = time.time() - 3600
                for old in [x for x, v in self.entries.items() if v.expires < cutoff]:
                    self.entries.pop(old, None)
                    self.locks.pop(old, None)
            return e


def make_context(cfg: Config, http: Http, state: State, page: int = 0, dashboard: dict | None = None,
                 preview: bool = False, absolute: bool = False) -> Context:
    try:
        tz = ZoneInfo(cfg.timezone)
    except Exception:
        tz = ZoneInfo("UTC")
    return Context(cfg=cfg, http=http, state=state, now=datetime.now(tz), page=page, dashboard=dashboard or {},
                   device=dict(state("device")), preview=preview, absolute=absolute)


def logical_size(dash: dict) -> tuple[int, int]:
    return (DEVICE_H, DEVICE_W) if dash.get("orientation", "landscape").startswith("portrait") else (DEVICE_W, DEVICE_H)


def layout(dash: dict) -> list[tuple[dict, tuple[int, int, int, int]]]:
    W, H = logical_size(dash)
    style = dash.get("style") or {}
    pad = int(style.get("padding", 14))
    # the X4 draws its status (asleep / awake / loading) in the top margin
    # full_bleed: the whole screen, edge to edge (pictures); the X4's status icon then sits
    # over the top-right corner instead of in a strip of its own
    if style.get("full_bleed"):
        pad = 0
    pad_top = pad if style.get("full_bleed") else max(pad, STATUS_STRIP_H)
    pad_bottom = pad
    gap = int(style.get("gap", 10))
    cols, rows = dash.get("grid", [4, 8])
    cw = (W - 2 * pad - (cols - 1) * gap) / cols
    rh = (H - pad_bottom - pad_top - (rows - 1) * gap) / rows
    out = []
    for w in dash.get("widgets") or []:
        c, r, sw, sh = w.get("area", [0, 0, cols, rows])
        x = pad + c * (cw + gap)
        y = pad_top + r * (rh + gap)
        out.append((w, (round(x), round(y), round(sw * cw + (sw - 1) * gap), round(sh * rh + (sh - 1) * gap))))
    return out


def instantiate(spec: dict) -> plugins.Widget | None:
    cls = plugins.REGISTRY.get(spec.get("type"))
    return cls(spec.get("options") or {}) if cls else None


async def fetch_all(dash: dict, ctx: Context, wait: bool = True) -> list[tuple[dict, tuple, Any, CacheEntry | None]]:
    items = []
    for spec, box in layout(dash):
        items.append((spec, box, instantiate(spec)))
    entries = await asyncio.gather(*[
        CACHE.get(w, ctx) if w else _none() for _, _, w in items
    ]) if wait else [CACHE.entries.get(DataCache.key(w, ctx)) if w else None for _, _, w in items]
    return [(s, b, w, e) for (s, b, w), e in zip(items, entries)]


async def _none():
    return None


def page_count(items) -> int | None:
    counts = []
    for _, _, w, e in items:
        if w and e and e.data is not None:
            try:
                n = w.page_count(e.data)
            except Exception:
                n = None
            if n:
                counts.append(int(n))
    return max(counts) if counts else None


def tone_levels(cfg: Config, dash: dict) -> tuple | None:
    """The panel tones every dashboard renders with: 4 grays. (Browsing on the X4 uses each
    frame's quick black-and-white plane, so there is no black-and-white setting any more.)"""
    lv = cfg.device.get("gray_levels") or GRAY4
    return tuple(int(v) for v in lv)


def draw(dash: dict, items, ctx: Context, levels=GRAY4, side=()) -> Image.Image:
    W, H = logical_size(dash)
    page = Canvas(W, H, levels)
    style = dash.get("style") or {}
    for spec, (x, y, w, h), widget, entry in items:
        c = Canvas(w, h, levels)
        title = spec.get("title")
        inner_y = 0
        try:
            if spec.get("border", style.get("borders", False)):
                c.rect((0, 0, w, h), radius=int(style.get("radius", 8)), width=1)
            if title:
                size = int(style.get("title_size", 13))
                c.text((8 if spec.get("border") else 0, 2), str(title).upper(), size=size, weight="bold")
                inner_y = size + 10
                c.hline(inner_y - 4, 8 if spec.get("border") else 0, w - (8 if spec.get("border") else 0),
                        dotted=True)
            inner = Canvas(w - (16 if spec.get("border") else 0), h - inner_y - (8 if spec.get("border") else 0),
                           levels)
            if widget is None:
                inner.error(f"Unknown widget '{spec.get('type')}'", "inkdash has no widget by that name.")
            elif entry is None:
                inner.error(widget.title or widget.name, "No data yet.")
            elif entry.data is None and entry.error:
                inner.error(widget.title or widget.name, entry.error)
            else:
                widget.draw(inner, entry.data, ctx)
            c.paste(inner, (8 if spec.get("border") else 0, inner_y + (4 if spec.get("border") else 0)))
        except Exception as ex:
            log.error("draw %s failed:\n%s", spec.get("type"), traceback.format_exc(limit=5))
            c = Canvas(w, h, levels)
            c.error(f"{spec.get('type')} crashed", f"{type(ex).__name__}: {ex}")
        page.paste(c, (x, y))
    if style.get("dividers"):
        _dividers(page, items)
    if side and any(side):
        side_hints(page, dash.get("orientation", "landscape"), side)
    return page.img


SIDE_GLYPHS = {"previous": ("chevron-left", "chevron-up"), "next": ("chevron-right", "chevron-down"),
               "review": ("chevron-right", "chevron-down"), "hide": ("eye-off-outline", "eye-off-outline"),
               "random": ("shuffle-variant", "shuffle-variant")}
# what a dashboard's side buttons can be set to (`side: [left, right]` in its file)
SIDE_LEFT = ("previous", "hide", "random", "")
SIDE_RIGHT = ("next", "random", "")


def side_for(dash: dict, lead) -> tuple:
    """The side buttons' actions: the dashboard's own choice, else its widget's. The Daily
    Review's are fixed; hiding is for highlights and photos."""
    base = tuple(lead.side) if lead is not None and lead.side else ()
    want = dash.get("side")
    if not base or base == ("previous", "review") or not isinstance(want, list) or len(want) != 2:
        return base
    left, right = (str(x or "") for x in want)
    can_hide = "hide" in base or getattr(lead, "can_hide", False)
    if left not in SIDE_LEFT or right not in SIDE_RIGHT or (left == "hide" and not can_hide):
        return base
    return (left, right)


def side_hints(page: Canvas, orientation: str, side) -> None:
    """Small icons by the X4's side buttons saying what each does on this screen. The
    buttons sit on the top edge (landscape), the bottom (landscape, flipped) or the right
    or left edge (portrait); the "left" one is the one nearer the top or left as held."""
    W, H = page.w, page.h
    size, gap = 21, 40
    r = size / 2 + 3
    portrait = orientation.startswith("portrait")
    if portrait:
        x = W - r - 1 if orientation == "portrait" else r + 1
        spots = [(x, H / 2 - gap), (x, H / 2 + gap)]
    else:
        y = r if orientation == "landscape" else H - r
        spots = [(W / 2 - gap, y), (W / 2 + gap, y)]
    for action, (x, y) in zip(side, spots):
        glyphs = SIDE_GLYPHS.get(action)
        if not glyphs:
            continue
        page.rect((x - r, y - r, 2 * r, 2 * r), outline=None, fill=255, radius=int(r))
        page.icon(glyphs[1] if portrait else glyphs[0], (x, y), size=size, anchor="mm")


def _dividers(page: Canvas, items):
    for _, (x, y, w, h), _, _ in items:
        if y > 20:
            page.hline(y - 6, x, x + w, dotted=True)


def snap(img: Image.Image, levels) -> Image.Image:
    """Every pixel onto a panel tone: 4 grays (mode L) or black/white (mode 1)."""
    if levels:
        return nearest(img, levels)
    return img.point(lambda v: 255 if v >= 128 else 0).convert("1")


def to_device(img: Image.Image, orientation: str, levels=None) -> Image.Image:
    """Logical image -> 800x480 panel image in the X4's native orientation."""
    rot = {"portrait": 90, "portrait_flipped": -90, "landscape": 0, "landscape_flipped": 180}[orientation]
    out = img.rotate(rot, expand=True) if rot else img
    assert out.size == (DEVICE_W, DEVICE_H), out.size
    return snap(out, levels)


def pack(panel: Image.Image, levels=None) -> bytes:
    """FreeInk framebuffer format: 1 bit per pixel, MSB = leftmost, 1 = white.

    1-bit frames are that one plane (48,000 bytes). 4-gray frames are three planes
    (144,000 bytes): the black/white image (used as the base and after the gray
    pass), then the absolute LSB and MSB planes, where black = 00, dark gray = 01,
    light gray = 10, white = 11 as (MSB, LSB), i.e. bit = tone index bits."""
    if panel.mode == "1":
        data = panel.tobytes()
        assert len(data) == DEVICE_W * DEVICE_H // 8
        return data
    lv = sorted(levels or GRAY4)
    index = {v: i for i, v in enumerate(lv)}
    idx = panel.point([index.get(v, 0) * 85 for v in range(256)])  # 0,85,170,255 = tone index 0..3
    bw = idx.point(lambda v: 255 if v >= 170 else 0).convert("1")
    lsb = idx.point(lambda v: 255 if v in (85, 255) else 0).convert("1")
    msb = idx.point(lambda v: 255 if v >= 170 else 0).convert("1")
    return bw.tobytes() + lsb.tobytes() + msb.tobytes()


def quick_image(panel: Image.Image, levels=None) -> Image.Image:
    """A 1-bit version of a 4-gray frame for the X4's quick black-and-white refresh while
    you browse. Flat black and white (text, lines) stay exactly as they are; everything
    else is smoothed back to continuous tone and error-diffused, so photos keep their
    shading instead of being cut to black or white."""
    import numpy as np
    from PIL import ImageFilter

    im = panel.convert("L")
    a = np.asarray(im)
    soft = im.filter(ImageFilter.GaussianBlur(0.9)).convert("1")  # Floyd-Steinberg
    lo = np.asarray(im.filter(ImageFilter.MinFilter(3)))
    hi = np.asarray(im.filter(ImageFilter.MaxFilter(3)))
    lv = sorted(levels or GRAY4)
    flat = ((a == lv[0]) | (a == lv[-1])) & ~((lo > lv[0]) & (hi < lv[-1]))
    white = np.where(flat, a >= 128, np.asarray(soft) > 0)
    return Image.fromarray((white * 255).astype("uint8")).convert("1")


def quick_plane(panel: Image.Image, levels=None) -> bytes:
    """The quick frame's bytes (see quick_image)."""
    return quick_image(panel, levels).tobytes()


CACHE = DataCache()


async def render(cfg: Config, http: Http, state: State, dash: dict, page: int = 0, preview: bool = False,
                 allow_gray: bool = True, show_side: bool = True):
    """Returns (logical image snapped to panel tones, panel image, normalised page, page count, levels)."""
    ctx = make_context(cfg, http, state, page, dash, preview, absolute=True)
    items = await fetch_all(dash, ctx)
    n = page_count(items)
    if n:
        ctx.page = page % n
        if ctx.page != page:
            items = await fetch_all(dash, ctx)
    levels = tone_levels(cfg, dash) if allow_gray else None
    lead = next((w for _, _, w, e in items if w is not None and e is not None and e.data is not None
                 and w.page_count(e.data)), None) or next((w for _, _, w, _ in items if w is not None), None)
    img = draw(dash, items, ctx, levels, side=side_for(dash, lead) if show_side else ())
    return snap(img, levels), to_device(img, dash.get("orientation", "landscape"), levels), ctx.page, n, levels


async def warm(cfg: Config, http: Http, state: State) -> None:
    """Refresh every widget's data in the background so device requests are fast."""
    used = set(cfg.slot_ids()) | set(cfg.timeline_dashboards())
    for did in [d for d in used if d]:
        dash = cfg.get_dashboard(did)
        if not dash:
            continue
        ctx = make_context(cfg, http, state, 0, dash)
        try:
            await fetch_all(dash, ctx)
        except Exception:
            log.exception("warming %s failed", dash.get("name"))
