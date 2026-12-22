"""Everything the X4 can show, ready to download.

The X4 keeps a copy of every dashboard it can reach (the four buttons and the ones on
the rotations of the day), with all the items its side buttons step through, on its SD card. It
connects only at the sync times (or when asked to in its menu) and then downloads just
the frames that changed; in between it follows a plan (see schedule.py).

For each dashboard the manifest has its items in a stable order, a key per item that
changes only when what the item shows changes, frames drawn ahead for widgets whose
drawing depends on the time (the weather's hours, "today" turning into "yesterday"), and
for the Daily Review the screen shown after its last highlight. Frames are rendered once
per key and kept compressed under data/frames/.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import time
import zlib
from typing import Any

from . import render, schedule
from .canvas import Canvas
from .config import DATA_DIR, SLOTS, Config
from .store import Http, State

log = logging.getLogger("inkdash.sync")

FRAMES = DATA_DIR / "frames"
MAX_ITEMS = 500  # per dashboard
KEEP_FAILED = 24 * 3600  # how long a dashboard whose data can't be fetched keeps its last screens
BATTERY = {"header"}  # widgets that draw the X4's battery level
VOLATILE = ("count", "current")  # data fields that don't change what one item looks like

_building = asyncio.Lock()
_dirty = True
_last_build = 0.0
_task: asyncio.Task | None = None
# while a build runs: frames done / frames in this build (for the X4's wait screen and the UI)
progress = {"done": 0, "total": 0, "running": False}


_full_next = True  # the first build after starting, and after any change, redraws everything


def mark_dirty() -> None:
    """Settings or dashboards changed: rebuild soon, every dashboard."""
    global _dirty, _full_next
    _dirty = _full_next = True


def device_dashboards(cfg: Config) -> list[str | None]:
    """Index -> dashboard id: the four buttons, then the day's dashboards without one."""
    out: list[str | None] = list(cfg.slot_ids())
    for did in cfg.day_dashboards():
        if cfg.visible(did) and did not in out:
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


def _stable(data: Any) -> Any:
    return {k: v for k, v in data.items() if k not in VOLATILE} if isinstance(data, dict) else data


def lead_widget(items):
    """The widget the side buttons and the day go by: the first with items."""
    for _, _, w, e in items:
        if w is not None and e is not None and e.data is not None and w.page_count(e.data):
            return w, e
    for _, _, w, e in items:
        if w is not None:
            return w, e
    return None, None


def stamps(items, ctx) -> list[str]:
    return [w.stamp(ctx) if w is not None else "" for _, _, w, _ in items]


def _key(dash: dict, ref: str, items, ctx, levels, side) -> str:
    types = {spec.get("type") for spec, *_ in items}
    parts = [
        {x: v for x, v in dash.items() if not str(x).startswith("_")}, ref, levels, list(side),
        [(spec, _digest(_stable(e.data)) if e else None, e.error if e else None) for spec, _, _, e in items],
        stamps(items, ctx),
        ctx.device.get("battery") if types & BATTERY else None,
        render.STATUS_STRIP_H, render.SIDE_ICONS, ctx.clock12,
    ]
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _write(img, dash: dict, levels, path) -> None:
    panel = render.to_device(img, dash.get("orientation", "landscape"), levels)
    data = render.pack(panel, levels)
    if levels:
        data += render.quick_plane(panel, levels)
    FRAMES.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(zlib.compress(data, 6))
    tmp.replace(path)


async def _frame(dash: dict, items, ctx, levels, key: str, side) -> None:
    path = FRAMES / f"{key}.z"
    if path.exists():
        path.touch()
        return
    # drawing is CPU work: off the event loop, so the web UI and the X4 stay answered
    # no side-button icons: the X4 draws them itself while it's awake
    await asyncio.to_thread(lambda: _write(render.draw(dash, items, ctx, levels), dash, levels, path))


async def _done_frame(dash: dict, w, e, ctx, levels) -> str | None:
    """The screen after the last Daily Review highlight."""
    key = hashlib.sha1(json.dumps(["done", 2, w.name, ctx.now.date().isoformat(), _digest(_stable(e.data)),
                                   dash.get("orientation"), levels], default=str).encode()).hexdigest()[:16]
    path = FRAMES / f"{key}.z"
    if not path.exists():
        def draw():
            W, H = render.logical_size(dash)
            c = Canvas(W, H, levels)
            w.draw_done(c, e.data, ctx)
            _write(c.img, dash, levels, path)

        await asyncio.to_thread(draw)
    return key


async def build(cfg: Config, http: Http, state: State, force: bool = False) -> dict:
    """Brings the manifest up to date (renders only what changed). Cheap when nothing did."""
    global _dirty, _last_build
    if _building.locked():
        return state("sync").get("manifest") or {}
    async with _building:
        try:
            return await _build(cfg, http, state)
        finally:
            progress["running"] = False


async def _build(cfg: Config, http: Http, state: State) -> dict:
    global _dirty, _last_build
    t0 = time.time()
    _dirty = False  # changes made while this runs mark it dirty again
    dashboards = []
    levels = render.tone_levels(cfg)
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
    prev = {d["id"]: d for d in (state("sync").get("manifest") or {}).get("dashboards") or [] if d}
    global _full_next
    full = _full_next or time.time() - state("sync").get("full_at", 0) > FULL_EVERY
    _full_next = False
    reused = 0
    for p in plan:
        if p is None:
            dashboards.append(None)
            continue
        n, did, dash, ctx0, items0, count = p
        lead, lead_e = lead_widget(items0)
        side = render.side_for(dash, lead) or ("", "")
        ahead = horizon_changes(cfg, dash, items0, ctx0)
        # Nothing that draws it changed since the last build (its settings, the data of its
        # first screen, how many screens, the times it changes): keep last build's frames.
        sig = _key(dash, f"sig:{count}", items0, ctx0, levels, side) + ":" + hashlib.sha1(
            json.dumps([str(t) for t in ahead] + [ctx0.now.date().isoformat()]).encode()).hexdigest()[:8]
        old = prev.get(did)
        if not full and old and old.get("sig") == sig and old.get("n") == n and _all_there(old):
            for k in _keys_of(old):
                frame_path(k).touch()
            dashboards.append(old)
            progress["done"] += count
            reused += 1
            continue
        # Its data can't be had at all (Immich or Readwise restarting): the X4 keeps the screens
        # it has instead of trading them for an error and downloading them again later.
        layout = _key(dash, "layout", [], ctx0, levels, side)
        if (lead_e is not None and lead_e.data is None and lead_e.error and old and old.get("layout") == layout
                and _all_there(old) and time.time() - old.get("drawn", 0) < KEEP_FAILED):
            for k in _keys_of(old):
                frame_path(k).touch()
            dashboards.append(old | {"n": n, "sig": ""})
            progress["done"] += count
            log.warning("%s: %s; the X4 keeps its last screens", did, lead_e.error)
            continue
        keys, ids, variants = [], [], []
        ahead_ids: dict[str, str] = {}  # frames drawn ahead that show another item than now
        for k in range(count):
            ctx = ctx0 if k == 0 else render.make_context(cfg, http, state, k, dash, absolute=True)
            items = items0 if k == 0 else await render.fetch_all(dash, ctx)
            lw, le = lead_widget(items)
            if k and le is not None and le.data is None and le.error and old and len(old["keys"]) == count \
                    and old.get("layout") == layout and frame_path(old["keys"][k]).exists():
                keys.append(old["keys"][k])  # this one item failed: its last screen
                ids.append(old["ids"][k])
                progress["done"] += 1
                continue
            ref = (lw.item_id(le.data) if lw is not None and le is not None and le.data is not None else "") or ""
            key = _key(dash, ref or str(k), items, ctx, levels, side)
            try:
                await _frame(dash, items, ctx, levels, key, side)
            except Exception:
                log.exception("rendering %s item %d failed", did, k)
                if not keys:
                    continue
                key = keys[-1]  # keep item numbers lined up with the widget's
            keys.append(key)
            ids.append(ref)
            # drawn ahead: the same item as the hours go by (weather) or after midnight
            last = stamps(items, ctx)
            for t in ahead:
                c2 = copy.copy(ctx)
                c2.now = t
                if stamps(items, c2) == last:
                    continue
                last = stamps(items, c2)
                then = items
                if any(w is not None and w.ahead_fetch for _, _, w, _ in items):
                    then = await render.fetch_all(dash, c2)
                    if any(e is not None and e.data is None and e.error for _, _, _, e in then):
                        continue  # not to be had yet: today's stays, and the next build tries again
                tw, te = lead_widget(then)
                tref = (tw.item_id(te.data) if tw is not None and te is not None and te.data is not None else "") or ""
                vkey = _key(dash, tref or ref or str(k), then, c2, levels, side)
                try:
                    await _frame(dash, then, c2, levels, vkey, side)
                    variants.append([k, int(t.timestamp()), vkey])
                    if tref and tref != ref:
                        ahead_ids[vkey] = tref
                except Exception:
                    log.exception("rendering %s item %d for %s failed", did, k, t)
            progress["done"] += 1
        current = 0
        if lead is not None and lead_e is not None and lead_e.data is not None and not lead.rotates:
            current = int(lead.current_item(lead_e.data))
        done = None
        if lead is not None and side == ("previous", "review") and lead_e is not None and lead_e.data is not None:
            try:
                done = await _done_frame(dash, lead, lead_e, ctx0, levels)
            except Exception:
                log.exception("rendering the review's last screen failed")
        dashboards.append({"n": n, "id": did, "name": dash.get("name", did), "keys": keys, "ids": ids,
                           "current": min(current, max(0, len(keys) - 1)), "side": list(side),
                           "rotates": lead.rotates if lead is not None else None,
                           "refresh": dash.get("refresh") or "", "variants": variants, "ahead_ids": ahead_ids, "done": done, "sig": sig,
                           "layout": layout, "drawn": 0 if lead_e is not None and lead_e.data is None else time.time()})
    manifest = {"built": time.time(), "dashboards": dashboards}
    st = state("sync")
    st["manifest"] = manifest
    if full:
        st["full_at"] = time.time()
    st.save()
    _last_build = time.time()
    _prune()
    progress["reused"] = reused
    took = time.time() - t0
    if took > 2:
        log.info("sync manifest: %d dashboards (%d unchanged), %d frames, %.1f s", sum(1 for d in dashboards if d),
                 reused, sum(len(d["keys"]) + len(d["variants"]) for d in dashboards if d), took)
    return manifest


FULL_EVERY = 3 * 3600  # every dashboard redrawn at least this often, whatever the signatures say


def _keys_of(d: dict) -> list[str]:
    return list(d.get("keys") or []) + [v[2] for v in d.get("variants") or []] + ([d["done"]] if d.get("done") else [])


def _all_there(d: dict) -> bool:
    return all(frame_path(k).exists() for k in _keys_of(d))


def horizon_changes(cfg: Config, dash: dict, items, ctx) -> list:
    """When the drawing of this dashboard's widgets changes before the plan runs out."""
    end = schedule.horizon(cfg, ctx.now)
    out = set()
    for _, _, w, _ in items:
        if w is not None:
            out.update(w.changes(ctx.now, end))
    return sorted(out)


def start(cfg: Config, http: Http, state: State) -> asyncio.Task:
    """Starts a build in the background unless one is running; returns it."""
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(build(cfg, http, state))
    return _task


async def ready(cfg: Config, http: Http, state: State, wait: float) -> dict | None:
    """The manifest after waiting up to `wait` s for a due build; the previous one if it
    takes longer (it carries on in the background), None if there has never been one."""
    task = start(cfg, http, state) if due(900) else _task
    if task is not None and not task.done():
        try:
            await asyncio.wait_for(asyncio.shield(task), wait)
        except asyncio.TimeoutError:
            pass
        except Exception:
            log.exception("sync build failed")
    return state("sync").get("manifest")


def _prune(keep_days: int = 7, limit: int = 6000) -> None:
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


__all__ = ["build", "due", "mark_dirty", "device_dashboards", "frame_path", "SLOTS"]
