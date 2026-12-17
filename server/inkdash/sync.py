"""Everything the X4 can show, ready to download (firmware 1.7+).

The X4 keeps a copy of every dashboard it can reach, with all the items its side buttons
step through, on its SD card. A manual wake then shows and switches between them without
WiFi; the X4 only connects on its timed wakes (or when asked to in its menu) and then
downloads just the frames that changed.

This module keeps the manifest of those frames: for each dashboard on a button (0-3)
and each scheduled one (4+), its items in a stable order, which item is current, and a
key per item that changes only when what the item shows changes. Frames are rendered
once per key and kept compressed under data/frames/.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import zlib
from datetime import datetime
from typing import Any

from . import render
from .config import DATA_DIR, SLOTS, Config
from .store import Http, State

log = logging.getLogger("inkdash.sync")

FRAMES = DATA_DIR / "frames"
MAX_ITEMS = 1000  # per dashboard
# What a frame shows can depend on the date or the X4's battery for these widgets (a date
# line, "last read yesterday", the battery icon); for the others the data says it all.
DATED = {"header", "reading_session", "readwise_book", "reading_streak", "weather", "device_status"}
BATTERY = {"header", "device_status"}

_building = asyncio.Lock()
_dirty = True
_last_build = 0.0
_task: asyncio.Task | None = None
# while a build runs: frames done / frames in this build (for the X4's wait screen and the UI)
progress = {"done": 0, "total": 0, "running": False}


def mark_dirty() -> None:
    """Settings or dashboards changed: rebuild soon."""
    global _dirty
    _dirty = True


def device_dashboards(cfg: Config) -> list[str | None]:
    """Index -> dashboard id: the four buttons, then scheduled dashboards without one."""
    out: list[str | None] = list(cfg.slot_ids())
    for r in cfg.settings.get("schedule") or []:
        did = r.get("dashboard")
        if did and cfg.visible(did) and did not in out:
            out.append(did)
    return out


def _digest(obj: Any) -> Any:
    if isinstance(obj, (bytes, bytearray)):
        return "b:" + hashlib.sha1(obj).hexdigest()
    if isinstance(obj, dict):
        return {str(k): _digest(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_digest(v) for v in obj]
    return obj


def _key(dash: dict, k: int, items, ctx, levels) -> str:
    types = {spec.get("type") for spec, *_ in items}
    parts = [
        {x: v for x, v in dash.items() if not str(x).startswith("_")}, k, levels,
        [(spec, _digest(e.data) if e else None, e.error if e else None) for spec, _, _, e in items],
        ctx.now.date().isoformat() if types & DATED else None,
        ctx.device.get("battery") if types & BATTERY else None,
        render.STATUS_STRIP_H,
    ]
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _render_frame(dash: dict, items, ctx, levels, path) -> None:
    img = render.draw(dash, items, ctx, levels)
    panel = render.to_device(img, dash.get("orientation", "landscape"), levels)
    data = render.pack(panel, levels)
    if levels:
        data += render.quick_plane(panel, levels)
    FRAMES.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(zlib.compress(data, 6))
    tmp.replace(path)


async def _frame(cfg: Config, dash: dict, items, ctx, levels, key: str) -> None:
    path = FRAMES / f"{key}.z"
    if path.exists():
        path.touch()
        return
    # drawing is CPU work: off the event loop, so the web UI and the X4 stay answered
    await asyncio.to_thread(_render_frame, dash, items, ctx, levels, path)


async def build(cfg: Config, http: Http, state: State, force: bool = False) -> dict:
    """Brings the manifest up to date (renders only what changed). Cheap when nothing did."""
    global _dirty, _last_build
    if _building.locked():
        return state("sync").get("manifest") or {}
    async with _building:
      try:
        t0 = time.time()
        dashboards = []
        levels = render.tone_levels(cfg, {})
        # first what there is (so progress has a total), then the frames
        plan = []
        for n, did in enumerate(device_dashboards(cfg)):
            dash = cfg.get_dashboard(did) if did else None
            if not dash:
                plan.append(None)
                continue
            ctx0 = render.make_context(cfg, http, state, 0, dash, absolute=True)
            items0 = await render.fetch_all(dash, ctx0)
            plan.append((n, did, dash, ctx0, items0, min(MAX_ITEMS, render.page_count(items0) or 1)))
        progress.update(done=0, total=sum(p[5] for p in plan if p), running=True)
        for p in plan:
            if p is None:
                dashboards.append(None)
                continue
            n, did, dash, ctx0, items0, count = p
            current = 0
            for spec, _, w, e in items0:
                if w is not None and e is not None and e.data is not None and w.page_count(e.data):
                    current = w.current_item(e.data)
                    break
            keys = []
            for k in range(count):
                ctx = ctx0 if k == 0 else render.make_context(cfg, http, state, k, dash, absolute=True)
                items = items0 if k == 0 else await render.fetch_all(dash, ctx)
                key = _key(dash, k, items, ctx, levels)
                try:
                    await _frame(cfg, dash, items, ctx, levels, key)
                except Exception:
                    log.exception("rendering %s item %d failed", did, k)
                    if not keys:
                        continue
                    key = keys[-1]  # keep item numbers lined up with the widget's
                keys.append(key)
                progress["done"] += 1
            from .config import DEFAULT_SIDE

            side = DEFAULT_SIDE | (dash.get("side_buttons") or {})
            timeline = await _timeline(cfg, http, state, dash, items0, len(keys))
            dashboards.append({"n": n, "id": did, "name": dash.get("name", did), "keys": keys,
                               "current": min(current, max(0, len(keys) - 1)), "side": [side["left"], side["right"]],
                               "refresh": dash.get("refresh") or "", "minutes": dash.get("refresh_minutes"),
                               "timeline": timeline})
        manifest = {"built": time.time(), "dashboards": dashboards}
        st = state("sync")
        st["manifest"] = manifest
        st.save()
        _dirty, _last_build = False, time.time()
        _prune()
        took = time.time() - t0
        if took > 2:
            log.info("sync manifest: %d dashboards, %d frames, %.1f s", sum(1 for d in dashboards if d),
                     sum(len(d["keys"]) for d in dashboards if d), took)
        return manifest
      finally:
        progress["running"] = False


STEP = 5 * 60  # how finely the timeline looks ahead (rotations on any 5-minute multiple are on time)


def horizon_hours(cfg: Config) -> int:
    """How far ahead the X4 is told what to show: two sync intervals, so one failed sync
    doesn't leave it without a plan."""
    return min(26, 2 * sync_hours(cfg) + 1)


def sync_hours(cfg: Config) -> int:
    return max(1, min(24, int(cfg.device.get("sync_hours", 3) or 3)))


async def _timeline(cfg: Config, http: Http, state: State, dash: dict, items0, count: int) -> list[list[int]]:
    """When the dashboard's current item changes over the next hours ([[epoch, item], ...]),
    so the X4 can move on (next highlight, today's artwork) without WiFi. Only widgets that
    pick a current item themselves (highlights, art) have one."""
    from .plugins import Widget

    w = next((w for _, _, w, e in items0 if w is not None and e is not None and e.data is not None
              and w.page_count(e.data) and type(w).current_item is not Widget.current_item), None)
    if w is None or count <= 1:
        return []
    ctx = render.make_context(cfg, http, state, 0, dash, absolute=True)
    start = int(ctx.now.timestamp()) // STEP * STEP + STEP
    out: list[list[int]] = []
    for t in range(start, start + horizon_hours(cfg) * 3600, STEP):
        ctx.now = datetime.fromtimestamp(t, ctx.now.tzinfo)
        e = await render.CACHE.get(w, ctx)
        if e.data is None:
            continue
        cur = min(max(0, int(w.current_item(e.data))), count - 1)
        if not out or out[-1][1] != cur:
            out.append([t, cur])
    return out


def start(cfg: Config, http: Http, state: State) -> asyncio.Task:
    """Starts a build in the background unless one is running; returns it."""
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(build(cfg, http, state))
    return _task


async def ready(cfg: Config, http: Http, state: State, wait: float) -> dict | None:
    """The manifest after waiting up to `wait` s for a due build; the previous one if it
    takes longer (it carries on in the background), None if there has never been one."""
    # wait only after a change, or when the last build is old; else the background keeps it fresh
    task = start(cfg, http, state) if due(900) else _task
    if task is not None and not task.done():
        try:
            await asyncio.wait_for(asyncio.shield(task), wait)
        except asyncio.TimeoutError:
            pass
        except Exception:
            log.exception("sync build failed")
    return state("sync").get("manifest")


def _prune(keep_days: int = 7, limit: int = 4000) -> None:
    """Frames nobody has asked for in a while go (the X4 keeps its own copies)."""
    if not FRAMES.exists():
        return
    files = sorted(FRAMES.glob("*.z"), key=lambda p: p.stat().st_mtime)
    cutoff = time.time() - keep_days * 86400
    for i, p in enumerate(files):
        if p.stat().st_mtime < cutoff or i < len(files) - limit:
            p.unlink(missing_ok=True)


def due(every: float = 300) -> bool:
    return _dirty or time.time() - _last_build > every


def frame_path(key: str):
    return FRAMES / f"{key}.z"


def manifest_text(manifest: dict, show: tuple[int, int], extra: dict[str, Any]) -> str:
    """What the X4 reads: key=value lines, then one `d` line per dashboard and one `i`
    line per item. Names are %-escaped (no spaces in a field)."""
    from urllib.parse import quote

    lines = [f"{k}={v}" for k, v in extra.items()]
    lines.append(f"show={show[0]} {show[1]}")
    for d in manifest.get("dashboards") or []:
        if not d:
            continue
        lines.append(f"d {d['n']} {len(d['keys'])} {d['current']} {d['side'][0]} {d['side'][1]} "
                     f"{d['refresh'] or '-'} {quote(d['name'], safe='')}")
        lines += [f"i {d['n']} {k} {key}" for k, key in enumerate(d["keys"])]
    return "\n".join(lines) + "\n"


__all__ = ["build", "due", "mark_dirty", "device_dashboards", "frame_path", "manifest_text", "SLOTS"]
