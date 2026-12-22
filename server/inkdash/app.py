"""inkdash server: web UI + device API."""
from __future__ import annotations

import asyncio
import base64
import copy
import io
import json
import logging
import os
import re
import secrets as pysecrets
import time
import unicodedata
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import httpx
import yaml
from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse

from . import VERSION
from . import art as artlib
from . import firmware, photos, plugins, render, schedule, sources, sync
from .config import (CONFIG_DIR, DASH_DIR, FIRMWARE_DIR, SLOTS, ON_THIS_DAY, Config, ConfigError,
                     dump_yaml, new_art_id, slugify, validate_dashboard)
from .store import Http, State
from .widgets import readwise as rw

log = logging.getLogger("inkdash")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class _Ring(logging.Handler):
    """The last log lines, for the web UI's Logs window."""
    def __init__(self, n=2000):
        super().__init__()
        self.lines: list[str] = []
        self.n = n
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"))

    def emit(self, record):
        try:
            self.lines.append(self.format(record))
            del self.lines[:-self.n]
        except Exception:
            pass


LOG_RING = _Ring()
logging.getLogger().addHandler(LOG_RING)

cfg: Config
http: Http
state: State
WEB = Path(__file__).parent / "web"
UI_PASSWORD = os.environ.get("INKDASH_UI_PASSWORD", "")
DEVICE_PORT = int(os.environ.get("INKDASH_DEVICE_PORT", "0") or 0)  # serve.py: the LAN port for the X4 only


_tasks: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    """Runs in the background (kept hold of until done, or it could be garbage-collected)."""
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


async def _background():
    last_fw_check = 0.0
    last_sig = None
    while True:
        try:
            cfg.reload()
            await render.warm(cfg, http, state)
            if cfg.secret("immich_key"):
                await photos.prefetch(cfg, http)  # new photos in the albums come down too
            if cfg._sig != last_sig:
                last_sig = cfg._sig
                sync.mark_dirty()
            # the X4 finds its frames ready: rebuilt after changes, shortly before each sync
            # time, and every 10 minutes otherwise
            if state("sync").get("active"):
                soon = 0 < (state("device").get("next_wake") or 0) - time.time() < 150
                if sync.due(600) or (soon and sync.due(120)):
                    sync.start(cfg, http, state)
            if cfg.device.get("firmware_auto_update") and time.time() - last_fw_check > 6 * 3600:
                last_fw_check = time.time()
                await firmware.auto_update(cfg, http)
        except Exception:
            log.exception("background refresh failed")
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app):
    global cfg, http, state
    cfg = Config()
    http = Http()
    state = State()
    plugins.load_builtins()
    task = asyncio.create_task(_background())
    log.info("inkdash %s ready; %d widgets, %d dashboards", VERSION, len(plugins.REGISTRY), len(cfg.dashboards))
    yield
    task.cancel()
    await http.close()


app = FastAPI(title="inkdash", version=VERSION, lifespan=lifespan, docs_url="/api/docs", redoc_url=None)


# ---------------------------------------------------------------------- auth
def _device_token_ok(request: Request) -> bool:
    expected = cfg.secret("device_token")
    got = request.headers.get("authorization", "").removeprefix("Bearer ").strip() or \
        request.query_params.get("token", "")
    return bool(expected) and pysecrets.compare_digest(got, expected)


@app.middleware("http")
async def auth(request: Request, call_next):
    path = request.url.path
    if DEVICE_PORT and (request.scope.get("server") or (None, None))[1] == DEVICE_PORT:
        # the LAN-only device port: nothing but the X4's endpoints
        if not (path.startswith("/api/device/") or path == "/healthz"):
            return JSONResponse({"error": "this port only serves the X4; open the web UI through your proxy"},
                                status_code=404)
    if path.startswith("/api/device/"):
        if not _device_token_ok(request):
            return JSONResponse({"error": "bad or missing device token"}, status_code=401)
    elif UI_PASSWORD and path not in ("/healthz", "/icon.png"):
        hdr = request.headers.get("authorization", "")
        ok = False
        if hdr.startswith("Basic "):
            try:
                _, _, pw = base64.b64decode(hdr[6:]).decode().partition(":")
                ok = pysecrets.compare_digest(pw, UI_PASSWORD)
            except Exception:
                ok = False
        if not ok:
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="inkdash"'})
    return await call_next(request)


@app.exception_handler(ConfigError)
async def config_error(_, exc: ConfigError):
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.exception_handler(httpx.HTTPError)
async def upstream_error(_, exc: httpx.HTTPError):
    """A museum, API or image host refused or failed: say which, instead of a bare 500."""
    if isinstance(exc, httpx.HTTPStatusError):
        host = exc.request.url.host
        code = exc.response.status_code
        hint = " (that server blocks this address; try again later or pick another source)" if code in (403, 429) else ""
        msg = f"{host} answered {code}{_reason(exc.response)}{hint}"
    else:
        msg = f"couldn't reach {getattr(getattr(exc, 'request', None), 'url', 'the server')}: {exc.__class__.__name__}"
    log.warning("upstream: %s", msg)
    return JSONResponse({"ok": False, "error": msg}, status_code=502)


def _reason(r) -> str:
    """What an error page says, briefly: its text, or its HTML title."""
    try:
        t = r.text[:2000]
    except Exception:
        return ""
    m = re.search(r"<title>(.*?)</title>", t, re.S | re.I)
    t = m.group(1) if m else ("" if "<" in t[:200] else t)
    t = re.sub(r"\s+", " ", t).strip()
    return f": {t[:120]}" if t else ""


@app.exception_handler(ValueError)
async def value_error(_, exc: ValueError):
    """An artwork, file or value that can't be used: say why instead of a bare 500."""
    log.warning("refused: %s", exc)
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.get("/healthz")
async def healthz():
    return {"ok": True}


def _now() -> datetime:
    return render.make_context(cfg, http, state).now


# ---------------------------------------------------------------------- device API
def _record_telemetry(request: Request, q: dict, now: datetime):
    dev = state("device")
    for k in ("bat", "mv", "rssi"):
        if q.get(k, "").lstrip("-").isdigit():
            dev[{"bat": "battery"}.get(k, k)] = int(q[k])
    dev.update({"fw": q.get("fw", "?"), "ip": request.client.host if request.client else "?",
                "last_seen": time.time(), "last_seen_local": now.strftime("%a ") + plugins.clock(now, cfg.clock12)})
    # SD card: inkdash's frames / the whole card, in MB ("12/30436")
    sd = q.get("sd", "")
    if "/" in sd and all(x.isdigit() for x in sd.split("/", 1)):
        dev["sd_used_mb"], dev["sd_total_mb"] = (int(x) for x in sd.split("/", 1))
    dev.pop("battery_empty", None)  # it's syncing again
    hist = dev.setdefault("battery_history", [])
    if "battery" in dev and (not hist or time.time() - hist[-1][0] > 600):
        hist.append([int(time.time()), dev["battery"], dev.get("mv")])
        del hist[:-1000]
    dev.save()


@app.get("/api/device/firmware")
async def device_firmware():
    f = FIRMWARE_DIR / "firmware.bin"
    if not f.exists():
        raise HTTPException(404, "no firmware offered")
    return FileResponse(f, media_type="application/octet-stream")


def _photo_list_of(did: str) -> str | None:
    """The photo list an Immich dashboard plays (the first list if its own is gone)."""
    dash = cfg.get_dashboard(did) or {}
    for w in dash.get("widgets") or []:
        if w.get("type") == "on_this_day":
            return ON_THIS_DAY
        if w.get("type") == "immich":
            lists = cfg.album_lists
            lid = str((w.get("options") or {}).get("list") or "")
            return lid if lid in lists else next(iter(lists), None)
    return None


def _hide_from_device(keys: list[str], manifest: dict) -> int:
    """Highlights and photos hidden with a side button on the X4 (it sends their frame keys)."""
    st = state("highlights")
    hid = st.setdefault("hidden", {})
    n = 0
    photo_lists = None
    for d in manifest.get("dashboards") or []:
        lid = _photo_list_of(d["id"]) if d else None
        shown = [*zip((d or {}).get("keys") or [], (d or {}).get("ids") or []), *((d or {}).get("ahead_ids") or {}).items()]
        for key, item_id in shown:
            if key not in keys or not item_id:
                continue
            if lid:  # a photo: left out of its list
                photo_lists = photo_lists if photo_lists is not None else copy.deepcopy(cfg.photo_lists or {})
                lst = photo_lists.get(lid)
                if lst is not None and item_id not in (lst.get("hidden") or []):
                    lst["hidden"] = list(lst.get("hidden") or []) + [item_id]
                    n += 1
                continue
            hl_id = item_id
            if hl_id not in hid:
                hid[hl_id] = {"at": time.time(), "from": "X4", "dashboard": d["id"]}
                n += 1
    if photo_lists is not None:
        cfg.save_photo_lists(photo_lists)
    if n:
        st.save()
        sync.mark_dirty()
        render.CACHE.entries.clear()
        log.info("hid %d item%s from the X4", n, "s" if n != 1 else "")
    return n


async def _review_done() -> bool:
    """Every Daily Review highlight was looked at on the X4: mark the review done in Readwise.
    False if Readwise couldn't be told."""
    st = state("highlights")
    today = _now().date().isoformat()
    if st.get("review_done") == today:
        return True
    token = cfg.secret("readwise_token")
    if not token:
        return True  # nobody to tell
    try:
        await http.json("https://readwise.io/api/v2/review/complete/", method="POST",
                        headers={"Authorization": f"Token {token}"})
        st["review_done"] = today
        st.save()
        log.info("Daily Review marked done in Readwise (finished on the X4)")
        return True
    except Exception as e:
        log.warning("couldn't mark the Daily Review done in Readwise: %s", e)
        return False


@app.post("/api/device/review-done")
async def device_review_done():
    """The X4 says so as soon as the last highlight is passed, without a whole sync."""
    cfg.reload()
    if not await _review_done():
        raise HTTPException(502, "Readwise didn't take it")  # the X4 tells the next sync
    return PlainTextResponse("ok\n")


@app.get("/api/device/manifest", response_class=PlainTextResponse)
async def device_manifest(request: Request, chosen: int = -1, item: int = 0, ago: int = 10 ** 9,
                          hidden: str = "", review_done: int = 0, picks: str = ""):
    """What the X4 should have and the plan until its next sync. `chosen`/`item`/`ago`: the
    dashboard and item picked on the X4 and how many seconds ago; `hidden`: frame keys of
    highlights hidden with a side button; `review_done`: the Daily Review was finished;
    `picks`: n:key:ago for each dashboard moved on the X4 (where it was left)."""
    cfg.reload()
    now = _now()
    st = state("sync")
    if not st.get("active"):
        st["active"] = True
        st.save()
    old = st.get("manifest") or {}
    keys = [k for k in hidden.split(",") if re.fullmatch(r"[0-9a-f]{16}", k)]
    if keys and old:
        _hide_from_device(keys, old)
    if review_done:
        await _review_done()
    if picks and old:
        _note_picks(picks, old)
    # Never keep the X4 waiting long (it gives up after 30 s): a first build of hundreds
    # of frames runs in the background and the X4 is told to come back.
    manifest = await sync.ready(cfg, http, state, wait=15)
    if not manifest:
        p = sync.progress
        # a new firmware needn't wait for the frames
        fw = (firmware.local_info() or {}).get("version", "")
        return PlainTextResponse(f"building={p['done']}/{p['total']}\nfirmware={fw}\n", status_code=503,
                                 headers={"Retry-After": "10"})
    _record_telemetry(request, dict(request.query_params), now)
    hold = int(cfg.device.get("manual_hold_minutes", 5)) * 60
    dev = state("device")
    if 0 <= chosen and ago < hold:
        dev["manual_until"] = time.time() - ago + hold
        dev["manual_dashboard"] = (manifest["dashboards"][chosen] or {}).get("id") \
            if chosen < len(manifest["dashboards"]) else None
    nxt = schedule.next_sync(cfg, now)
    dev["next_wake"] = nxt.timestamp()
    dev.save()
    fw = firmware.local_info()
    extra = {"now": int(time.time()), "sync": int(nxt.timestamp()), "hold": hold,
             "orientation": cfg.orientation,
             "firmware": (fw or {}).get("version", "")}
    # what the X4 has after this sync, for the web UI's "next sync" preview
    if dev.get("sent"):  # the X4 sends its log after this; it's checked against the plan before
        dev["prev_sent"] = {k: dev["sent"].get(k) for k in ("at", "wakes")}
    plan = plan_lines(now, manifest)
    dev["sent"] = {"at": time.time(), "keys": sorted(_all_keys(manifest)), "settings": _device_settings(extra),
                   "dashboards": {d["id"]: d["name"] for d in manifest.get("dashboards") or [] if d and d["keys"]},
                   # the timed wakes this plan asks for, to check against the X4's log later
                   "wakes": _wakes(plan, now)}
    dev.save()
    return _manifest_text(manifest, extra, plan + day_lines(now))


def _wakes(plan: list[str], now: datetime) -> list[int]:
    """When the X4 wakes to follow these plan lines: another dashboard (w), or the next item
    of the one on screen (c)."""
    at = {int(x[1]) if x[0] == "w" else int(x[2]) for x in (line.split() for line in plan)}
    return sorted(t for t in at if t > now.timestamp())


def _all_keys(manifest: dict) -> set[str]:
    keys: set[str] = set()
    for d in manifest.get("dashboards") or []:
        if d and d["keys"]:
            keys |= set(d["keys"]) | {v[2] for v in d.get("variants") or []} | ({d["done"]} if d.get("done") else set())
    return keys


def _device_settings(extra: dict) -> dict:
    return {"orientation": extra["orientation"], "hold": extra["hold"] // 60, "firmware": extra["firmware"],
            "syncs": [t for t in cfg.device.get("sync_times") or []]}


def _x4_text(s: str) -> str:
    """Text the X4 draws itself: its fonts are plain ASCII, so accents go (é -> e)."""
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    return " ".join(s.replace("|", "/").split())


def day_lines(now: datetime) -> list[str]:
    """The day's parts for the Schedule in the X4's menu, from yesterday's last part to the end
    of tomorrow: `r start end day|span|rotation|dashboards`. The day and the times are written
    out, since the X4 knows no time zone. A line stays under the 320 bytes the X4 reads."""
    out = []
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for b in schedule.blocks(cfg):
        r = cfg.rotations.get(b.rotation or "") or {}
        names = [_x4_text((cfg.get_dashboard(d) or {}).get("name", d)) for d in b.dashboards]
        what = ", ".join(names)
        what = what if len(what) <= 180 else what[:178].rstrip(" ,") + ".."
        for k in (-1, 0, 1):
            a = day0 + timedelta(days=k, minutes=b.start)
            z = a + timedelta(minutes=b.length)
            if z > day0 and a < day0 + timedelta(days=2):
                span = "all day" if b.length >= 1440 else \
                    f"{plugins.clock(a.strftime('%H:%M'), cfg.clock12)}-{plugins.clock(z.strftime('%H:%M'), cfg.clock12)}"
                out.append(f"r {int(a.timestamp())} {int(z.timestamp())} {a:%A} {a.day} {a:%B}|{_x4_text(span)}|"
                           f"{_x4_text(r.get('name') or b.rotation)[:60]}|{what}")
    return sorted(out, key=lambda l: int(l.split()[1]))


@app.get("/api/at")
async def shown_at(minute: int):
    """What the day plays at a minute of today (0-1439): the dashboard and its screen."""
    now = _now()
    t = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(minutes=max(0, min(1439, minute)))
    tr = schedule.turn_at(cfg, t)
    if not tr:
        return {"dashboard": None, "page": 0, "time": t.isoformat()}
    manifest = state("sync").get("manifest") or {}
    d = next((x for x in manifest.get("dashboards") or [] if x and x["id"] == tr.dashboard), None)
    page = 0
    if d and d["keys"]:
        k = schedule.item_for(d.get("rotates"), tr, len(d["keys"]), d["current"])
        page = d["current"] if k is None else k
    return {"dashboard": tr.dashboard, "page": page, "time": t.isoformat(), "stays": not tr.advance}


@app.get("/api/next-sync")
async def next_sync_preview():
    """What changes on the X4 at its next sync: frames to download and to delete, dashboards,
    settings, firmware, and what it will show until the sync after."""
    manifest = await sync.ready(cfg, http, state, wait=20)
    if not manifest:
        return {"building": True, **sync.progress}
    dev = state("device")
    sent = dev.get("sent") or {}
    now = _now()
    have, want = set(sent.get("keys") or []), _all_keys(manifest)
    new, gone = want - have, have - want
    packed = sum(sync.frame_path(k).stat().st_size for k in new if sync.frame_path(k).exists())
    per = []
    for d in manifest.get("dashboards") or []:
        if d and d["keys"]:
            mine = set(d["keys"]) | {v[2] for v in d.get("variants") or []} | ({d["done"]} if d.get("done") else set())
            n = len(mine & new)
            per.append({"id": d["id"], "name": d["name"], "new": n, "screens": len(d["keys"]),
                        "added": d["id"] not in (sent.get("dashboards") or {})})
    removed = [name for did, name in (sent.get("dashboards") or {}).items()
               if did not in {d["id"] for d in manifest.get("dashboards") or [] if d and d["keys"]}]
    hold = int(cfg.device.get("manual_hold_minutes", 5)) * 60
    fw = firmware.local_info()
    now_set = _device_settings({"orientation": cfg.orientation, "hold": hold, "firmware": (fw or {}).get("version", "")})
    changes = [{"what": k, "from": (sent.get("settings") or {}).get(k), "to": v} for k, v in now_set.items()
               if sent and (sent.get("settings") or {}).get(k) != v]
    nxt = schedule.next_sync(cfg, now)
    after = schedule.next_sync(cfg, nxt + timedelta(minutes=2))
    plan = []
    for b in schedule.blocks(cfg):
        r = cfg.rotations.get(b.rotation or "") or {}
        for k in (0, 1, 2):
            a = nxt.replace(hour=0, minute=0) + timedelta(days=k - 1, minutes=b.start)
            z = a + timedelta(minutes=b.length)
            if z > nxt and a < after:
                plan.append({"from": max(a, nxt).isoformat(), "to": min(z, after).isoformat(), "rotation": r.get("name") or b.rotation,
                             "dashboards": [(cfg.get_dashboard(d) or {}).get("name", d) for d in b.dashboards]})
    plan.sort(key=lambda x: x["from"])
    device_fw = dev.get("fw") or ""
    return {"next_sync": nxt.isoformat(), "following": after.isoformat(), "last_sync": sent.get("at"),
            "first": not sent, "download": {"frames": len(new), "bytes": packed}, "delete": len(gone),
            "kept": len(want & have), "dashboards": per, "removed": removed, "settings": changes,
            "firmware": {"offered": now_set["firmware"], "device": device_fw,
                         "installs": bool(now_set["firmware"] and device_fw and now_set["firmware"] != device_fw)},
            "plan": plan}


def _note_picks(picks: str, manifest: dict) -> None:
    """Where each dashboard was left on the X4, by frame key: a dashboard the day
    doesn't move on (the Daily Review) carries on from there after the sync."""
    by_n = {d["n"]: d["id"] for d in manifest.get("dashboards") or [] if d}
    dev = state("device")
    kept = dev.setdefault("picks", {})
    for p in picks.split(","):
        try:
            n, key, ago = p.split(":")
            did = by_n.get(int(n))
            if did and re.fullmatch(r"[0-9a-f]{16}", key):
                kept[did] = {"key": key, "at": time.time() - max(0, int(ago))}
        except ValueError:
            continue
    for did in list(kept):
        if not cfg.visible(did):
            del kept[did]
    dev.save()


def _manifest_text(manifest: dict, extra: dict, plan: list[str]) -> str:
    """What the X4 reads: key=value lines; per dashboard a `d` line (number, items, current
    item, side buttons, refresh mode, name), its `i` lines (item -> frame key), `e` (the
    screen after the last Daily Review highlight) and `v` lines (frames drawn ahead); then
    the plan (`w`, `c`). Names are %-escaped (no spaces in a field)."""
    lines = [f"{k}={v}" for k, v in extra.items()]
    for d in manifest.get("dashboards") or []:
        if not d or not d["keys"]:
            continue
        left, right = (d.get("side") or ["", ""])[:2]
        lines.append(f"d {d['n']} {len(d['keys'])} {d['current']} {left or '-'} {right or '-'} "
                     f"{d['refresh'] or '-'} {quote(d['name'], safe='')}")
        lines += [f"i {d['n']} {k} {key}" for k, key in enumerate(d["keys"])]
        if d.get("done"):
            lines.append(f"e {d['n']} {d['done']}")
        if d.get("rotates"):
            lines.append(f"s {d['n']}")  # stays where it's left on the X4 until the plan moves it on
        lines += [f"v {d['n']} {k} {t} {key}" for k, t, key in d.get("variants") or []]
    return "\n".join(lines + plan) + "\n"


def plan_lines(now: datetime, manifest: dict) -> list[str]:
    """What the day shows until the plan runs out: `w epoch n` (from then on the X4
    shows dashboard n, -1: leave the screen as it is) and `c n epoch item` (dashboard n's
    current item from then on: what a front button shows, and what the day shows).
    A dashboard the day doesn't move on keeps the item it was left at on the X4."""
    dashes = [d for d in manifest.get("dashboards") or [] if d and d["keys"]]
    by_id = {d["id"]: d for d in dashes}
    bl = schedule.blocks(cfg)
    cur = {d["n"]: d["current"] for d in dashes}
    moved: dict[int, float] = {}
    # where each rotating dashboard got to on its most recent turn (up to two days back)
    for t in schedule.changes(cfg, now - timedelta(hours=48), now) + [now]:
        tr = schedule.turn_at(cfg, t, bl)
        if tr and tr.dashboard in by_id:
            d = by_id[tr.dashboard]
            k = schedule.item_for(d.get("rotates"), tr, len(d["keys"]), d["current"])
            if k is not None:
                cur[d["n"]], moved[d["n"]] = k, t.timestamp()
    # ...unless it was moved on the X4 after that
    for did, p in (state("device").get("picks") or {}).items():
        d = by_id.get(did)
        if not d or not d.get("rotates") or p["at"] <= moved.get(d["n"], 0):
            continue
        if p["key"] in d["keys"]:
            cur[d["n"]] = d["keys"].index(p["key"])
        elif p["key"] == d.get("done"):
            cur[d["n"]] = len(d["keys"])
    lines = [f"c {n} {int(now.timestamp())} {k}" for n, k in cur.items()]
    last_w = None
    for t in [now] + schedule.changes(cfg, now, schedule.horizon(cfg, now)):
        tr = schedule.turn_at(cfg, t, bl)
        d = by_id.get(tr.dashboard) if tr else None
        n = d["n"] if d else -1
        if n != last_w:
            lines.append(f"w {int(t.timestamp())} {n}")
            last_w = n
        if d:
            k = schedule.item_for(d.get("rotates"), tr, len(d["keys"]), d["current"])
            if k is not None and k != cur[n]:
                lines.append(f"c {n} {int(t.timestamp())} {k}")
                cur[n] = k
    return lines


@app.get("/api/sync/summary")
async def sync_summary():
    """What the X4 keeps on its SD card: frames, their size there, and per dashboard."""
    st = state("sync")
    manifest = st.get("manifest")
    if not manifest or sync.due(600):
        sync.start(cfg, http, state)
        if not manifest:
            return {"building": True, **sync.progress}
    frame = 4 * 48000
    keys, per = set(), []
    for d in manifest.get("dashboards") or []:
        if not d:
            continue
        mine = set(d["keys"]) | {v[2] for v in d.get("variants") or []} | ({d["done"]} if d.get("done") else set())
        keys |= mine
        per.append({"n": d["n"], "id": d["id"], "screens": len(d["keys"]), "ahead": len(d.get("variants") or []),
                    "bytes": len(mine) * frame})
    packed = sum(sync.frame_path(k).stat().st_size for k in keys if sync.frame_path(k).exists())
    return {"frames": len(keys), "bytes": len(keys) * frame, "download": packed, "dashboards": per,
            "built": manifest.get("built"), "synced": state("device").get("last_seen") if st.get("active") else None}


@app.get("/api/device/item/{key}")
async def device_item(key: str):
    """One frame, zlib-compressed (the X4 inflates it onto its SD card)."""
    if not re.fullmatch(r"[0-9a-f]{16}", key):
        raise HTTPException(400, "bad key")
    p = sync.frame_path(key)
    if not p.exists():
        raise HTTPException(404, "not rendered (any more); sync again")
    return FileResponse(p, media_type="application/octet-stream", headers={"X-Encoding": "zlib"})


def _kv(d: dict) -> PlainTextResponse:
    """The X4 reads simple key=value lines (no JSON parser on the device)."""
    return PlainTextResponse("".join(f"{k}={'' if v is None else v}\n" for k, v in d.items()))


@app.get("/api/device/settings")
async def device_settings_get():
    d = cfg.device
    fw = firmware.local_info()
    return _kv({"orientation": d.get("orientation"),
                "syncs": " ".join(plugins.clock(t, cfg.clock12) for t in d.get("sync_times") or []),
                "offered": (fw or {}).get("version", ""), "server": VERSION})


@app.post("/api/device/battery-empty")
async def device_battery_empty(request: Request):
    """The X4's last word before it stops syncing on a flat battery."""
    q = dict(request.query_params)
    dev = state("device")
    if q.get("bat", "").isdigit():
        dev["battery"] = int(q["bat"])
    if q.get("mv", "").isdigit():
        dev["mv"] = int(q["mv"])
    dev["battery_empty"] = time.time()
    dev["next_wake"] = 0
    dev.save()
    log.warning("the X4's battery is empty (%s%%): it stops syncing until it is charged", q.get("bat", "?"))
    return PlainTextResponse("ok\n")


@app.post("/api/device/log")
async def device_log_upload(request: Request):
    """The X4's own record of its recent wakes (kept in its flash, sent with each sync)."""
    body = (await request.body())[-16000:].decode("utf-8", "replace")
    st = state("device_log")
    st["text"], st["at"] = body, time.time()
    st.save()
    _check_card(body)
    _check_wakes(body)
    return PlainTextResponse("ok\n")


def _check_card(text: str) -> None:
    """Whether the X4 couldn't write to its SD card in the sync this log came with."""
    dev = state("device")
    since = (dev.get("sent") or {}).get("at", 0) - 120
    dev["sd_problem"] = ""
    for line in text.splitlines():
        stamp, _, rest = line.partition(" ")
        m = re.search(r"SD card (full|error)", rest)
        if m and stamp.isdigit() and int(stamp) >= since:
            dev["sd_problem"] = m.group(1)
    dev.save()
    if dev["sd_problem"]:
        log.warning("the X4 couldn't save on its SD card (%s)", dev["sd_problem"])


def _check_wakes(text: str) -> None:
    """Compare the wakes the last plan asked for with the ones the X4 logged: a planned wake
    with no log line within 5 minutes of it was missed (asleep too long, a restart, no battery).
    The X4 keeps only its latest lines, so wakes from before the first one aren't judged."""
    dev = state("device")
    prev, cur = dev.get("prev_sent") or {}, dev.get("sent") or {}
    since, until = prev.get("at") or 0, (cur.get("at") or time.time()) - 120
    entries = []
    for line in text.splitlines():
        stamp, _, rest = line.partition(" ")
        if stamp.isdigit() and int(stamp) > 1_600_000_000:
            entries.append((int(stamp), rest))
    if not entries:
        return
    since = max(since, min(t for t, _ in entries) - 300)
    due = [w for w in prev.get("wakes") or [] if since + 60 < w < until - 180]
    if not due:
        return
    missed = [w for w in due if not any(abs(t - w) <= 300 for t, _ in entries)]
    dev["wake_check"] = {"at": time.time(), "planned": len(due), "missed": len(missed),
                         "first_missed": missed[0] if missed else None,
                         "restarts": [rest for t, rest in entries if since < t < until + 120 and rest.startswith("started: ")
                                      and "power on" not in rest]}
    dev.save()
    if missed:
        log.warning("the X4 missed %d of %d planned wakes since its last sync", len(missed), len(due))


def _device_log_text() -> str:
    st = state("device_log")
    tz = _now().tzinfo
    lines = []
    for line in (st.get("text") or "").splitlines():
        stamp, _, rest = line.partition(" ")
        if stamp.isdigit():
            t = int(stamp)
            dt = datetime.fromtimestamp(t, tz)
            stamp = dt.strftime("%a %d %b ") + plugins.clock(dt, cfg.clock12) if t > 1_600_000_000 \
                else "(clock not set)"
        lines.append(f"{stamp}  {rest}")
    return "\n".join(lines)


@app.get("/api/device-log")
async def device_log(download: bool = False):
    if download:
        return PlainTextResponse(_device_log_text() + "\n", headers=_attachment("inkdash-x4-log"))
    return {"text": _device_log_text(), "at": state("device_log").get("at")}


def _attachment(name: str) -> dict:
    return {"Content-Disposition": f'attachment; filename="{name}-{time.strftime("%Y%m%d-%H%M")}.txt"'}


# ---------------------------------------------------------------------- backup and restore
BACKUP_FILES = ("settings.yaml", "highlight-lists.yaml", "photo-lists.yaml", "art/library.yaml")


@app.get("/api/backup")
async def backup():
    """Everything you've set up, as a zip: settings, dashboards, highlight and photo lists, the
    art library with your own pictures, and the highlights you hid. Not the keys and tokens
    (secrets.yaml), nor caches and frames, which come back by themselves."""
    from .config import CONFIG_DIR
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in BACKUP_FILES:
            p = CONFIG_DIR / name
            if p.exists():
                z.write(p, name)
        for p in sorted((CONFIG_DIR / "dashboards").glob("*.yaml")):
            z.write(p, f"dashboards/{p.name}")
        for p in sorted(artlib.UPLOADS.glob("*")) if artlib.UPLOADS.exists() else []:
            if p.is_file():
                z.write(p, f"art/uploads/{p.name}")
        z.writestr("hidden-highlights.json", json.dumps(state("highlights").get("hidden") or {}))
        z.writestr("inkdash-backup.json", json.dumps({"version": VERSION, "at": time.time()}))
    name = f"inkdash-backup-{time.strftime('%Y%m%d-%H%M')}.zip"
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/api/restore")
async def restore(file: UploadFile = File(...)):
    """A backup from /api/backup put back. Everything is checked before anything is written;
    the files it replaces are kept in /config/data/backups."""
    from .config import CONFIG_DIR, _backup, atomic_write, _whole, validate_settings, validate_highlight_lists, \
        validate_photo_lists, validate_art
    try:
        z = zipfile.ZipFile(io.BytesIO(await file.read()))
        names = set(z.namelist())
    except zipfile.BadZipFile:
        raise HTTPException(400, "that isn't an inkdash backup (not a zip file)")
    if "inkdash-backup.json" not in names:
        raise HTTPException(400, "that isn't an inkdash backup")
    texts: dict[str, str] = {}
    try:
        for name in names:
            if name in BACKUP_FILES or re.fullmatch(r"dashboards/[a-z0-9][a-z0-9_-]{0,39}\.yaml", name):
                texts[name] = z.read(name).decode("utf-8")
        if "settings.yaml" in texts:
            validate_settings(_whole(yaml.safe_load(texts["settings.yaml"]) or {}))
        if "highlight-lists.yaml" in texts:
            validate_highlight_lists((yaml.safe_load(texts["highlight-lists.yaml"]) or {}).get("lists") or {})
        if "photo-lists.yaml" in texts:
            validate_photo_lists((yaml.safe_load(texts["photo-lists.yaml"]) or {}).get("lists") or {})
        if "art/library.yaml" in texts:
            lib = yaml.safe_load(texts["art/library.yaml"]) or {}
            validate_art({"artworks": lib.get("artworks") or {}, "collections": lib.get("collections") or {}})
        for name, text in texts.items():
            if name.startswith("dashboards/") and not isinstance(yaml.safe_load(text), dict):
                raise ValueError(f"{name}: not a dashboard")
    except Exception as e:
        raise HTTPException(400, f"the backup doesn't check out, nothing was changed: {e}")
    for name, text in texts.items():
        p = CONFIG_DIR / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            _backup(p)
        atomic_write(p, text)
    pics = 0
    for name in names:
        m = re.fullmatch(r"art/uploads/([^/\\]+)", name)
        if m and not m.group(1).startswith("."):
            artlib.UPLOADS.mkdir(parents=True, exist_ok=True)
            (artlib.UPLOADS / m.group(1)).write_bytes(z.read(name))
            pics += 1
    if "hidden-highlights.json" in names:
        st = state("highlights")
        st["hidden"] = (st.get("hidden") or {}) | json.loads(z.read("hidden-highlights.json"))
        st.save()
    cfg.split_on_this_day()  # a backup from 1.13 or earlier
    cfg.reload(force=True)
    render.CACHE.entries.clear()
    sync.mark_dirty()
    return {"ok": True, "files": len(texts), "pictures": pics,
            "dashboards": sum(1 for n in texts if n.startswith("dashboards/"))}


@app.post("/api/device/update")
async def device_update():
    """'Check for updates' on the X4: fetch the newest release from GitHub if it's newer
    than what is offered, then tell the X4 which version it can install."""
    rel = await firmware.latest_release(cfg, http)
    msg = rel.get("error") or (f"{rel['held']} needs the server updated" if rel.get("held") else "")
    if rel.get("url") and rel.get("newer"):
        try:
            firmware.store(await http.bytes(rel["url"], ttl=60))
        except Exception as e:
            msg = f"download failed: {e}"
    fw = firmware.local_info()
    return _kv({"offered": (fw or {}).get("version", ""), "latest": rel.get("version", ""), "error": msg})


# ---------------------------------------------------------------------- UI: general
@app.get("/", response_class=HTMLResponse)
async def index():
    return (WEB / "index.html").read_text(encoding="utf-8").replace("@V@", VERSION)


@app.get("/web/{name:path}")
async def web_file(name: str):
    """The web UI's style sheet and scripts."""
    p = (WEB / name).resolve()
    if not p.is_relative_to(WEB.resolve()) or not p.is_file() or p.suffix not in (".css", ".js"):
        raise HTTPException(404, "no such file")
    return FileResponse(p, media_type="text/css" if p.suffix == ".css" else "text/javascript",
                        headers={"Cache-Control": "max-age=86400"})


@app.get("/icon.png")
async def icon():
    return FileResponse(WEB / "icon.png", media_type="image/png")


@app.get("/api/status")
async def status():
    cfg.reload()
    now = _now()
    dev = {k: v for k, v in state("device").items() if k not in ("sent", "prev_sent")}
    manual = dev.get("manual_until", 0) > time.time()
    tr = schedule.turn_at(cfg, now)
    return {
        "version": VERSION,
        "config_error": cfg.error,
        "dashboard_errors": cfg.dash_errors,
        "device": dev,
        "slots": cfg.slot_ids(),
        "dashboards": [_dash_view(k, v) for k, v in cfg.dashboards.items()],
        "now_showing": {"dashboard": dev.get("manual_dashboard") if manual else (tr.dashboard if tr else None),
                        "manual": manual, "manual_until": dev.get("manual_until"), "planned": bool(tr)},
        "next_sync": schedule.next_sync(cfg, now).timestamp(),
        "firmware": firmware.local_info(),
        "orientation": cfg.orientation,
    }


def _lead(d: dict):
    for w in d.get("widgets") or []:
        cls = plugins.REGISTRY.get(w.get("type"))
        if cls is not None and (cls.side or cls.rotates or w.get("type") == "readwise_highlight"):
            return cls(w.get("options") or {})
    return None


def _dash_view(did: str, d: dict) -> dict:
    raw = cfg.raw.get(did, {})
    tid = d.get("_template")
    tpl = sources.templates().get(tid) if tid else None
    lead = _lead(d)
    return {"id": did, "name": d.get("name", did), "description": d.get("description", ""),
            "kind": "template" if tid else "personal", "template": tid,
            "customized": bool(not tid or any(k in raw for k in ("variables", "name", "description"))),
            "side_help": lead.side_help if lead is not None else "",
            "side": list(render.side_for(d, lead)),
            "widget_side": list(lead.side) if lead is not None and lead.side else [],
            "can_hide": bool(lead is not None and (getattr(lead, "can_hide", False) or "hide" in (lead.side or ()))),
            "rotates": lead.rotates if lead is not None else None,
            "template_name": (tpl or {}).get("name"),
            "variables": d.get("_variables") or {}, "variable_specs": (tpl or {}).get("variables") or {},
            "sources": sources.dashboard_sources(d),
            "color": sources.SOURCES[tpl["source"]]["color"] if tpl else
            next((sources.SOURCES[x]["color"] for x in sources.dashboard_sources(d)), "slate"),
            "mtime": raw.get("_mtime", 0),
            "orientation": d.get("orientation", cfg.orientation),
            "widgets": [w.get("type") for w in d.get("widgets") or []]}


@app.post("/api/refresh-data")
async def refresh_data():
    render.CACHE.entries.clear()
    http._cache.clear()
    photos.forget()
    sync.mark_dirty()
    _spawn(render.warm(cfg, http, state))
    return {"ok": True}


# ---------------------------------------------------------------------- settings
@app.get("/api/settings")
async def get_settings():
    return cfg.settings


@app.put("/api/settings")
async def put_settings(request: Request):
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "expected an object")
    cfg.save_settings(body)
    render.CACHE.entries.clear()
    return {"ok": True, "settings": cfg.settings}


@app.get("/api/geocode")
async def geocode(q: str):
    r = await http.json("https://geocoding-api.open-meteo.com/v1/search",
                        params={"name": q, "count": 8, "language": "en", "format": "json"}, ttl=86400)
    return [{"name": x.get("name"), "admin": x.get("admin1"), "country": x.get("country"),
             "latitude": x.get("latitude"), "longitude": x.get("longitude"), "timezone": x.get("timezone")}
            for x in (r or {}).get("results", [])]


# ---------------------------------------------------------------------- dashboards
@app.get("/api/dashboards/{did}", response_class=PlainTextResponse)
async def get_dashboard(did: str, resolved: bool = False):
    """The file as written, or (resolved=1) with a template's layout filled in, which is
    what the layout editor shows for a dashboard that follows a template."""
    try:
        text = cfg.dashboard_text(did)
    except KeyError:
        raise HTTPException(404, "no such dashboard")
    if resolved and did in cfg.dashboards and cfg.dashboards[did].get("_template"):
        d = {k: v for k, v in cfg.dashboards[did].items() if not k.startswith("_") and k != "id"}
        return dump_yaml(d)
    return text


@app.put("/api/dashboards/{did}")
async def put_dashboard(did: str, request: Request):
    cfg.save_dashboard(did, (await request.body()).decode("utf-8"))
    return {"ok": True, "id": did}


@app.delete("/api/dashboards/{did}")
async def delete_dashboard(did: str):
    if did not in cfg.dashboards and not (DASH_DIR / f"{did}.yaml").exists():
        raise HTTPException(404, "no such dashboard")
    cfg.delete_dashboard(did)
    return {"ok": True}


@app.patch("/api/dashboards/{did}")
async def patch_dashboard(did: str, request: Request):
    """Change a dashboard's name, description, template variables or side buttons without the
    YAML editor (null or "": back to the default)."""
    body = await request.json()
    d = yaml.safe_load(cfg.dashboard_text(did)) or {}
    if isinstance(body.get("side"), list) and len(body["side"]) == 2:
        left, right = (str(x or "") for x in body["side"])
        if left not in render.SIDE_LEFT or right not in render.SIDE_RIGHT:
            raise HTTPException(400, "side buttons: left previous|hide|random|nothing, right next|random|nothing")
    for k in ("name", "description", "variables", "side"):
        if k in body:
            if body[k] in (None, ""):
                d.pop(k, None)
            else:
                d[k] = body[k]
    cfg.save_dashboard(did, dump_yaml(d))
    return {"ok": True}


@app.post("/api/dashboards")
async def new_dashboard(request: Request):
    """{template: id} follows a template; {blank: true} starts an empty layout;
    {copy: id} duplicates a dashboard. Optional name and slot (0-3)."""
    body = await request.json()
    if body.get("template"):
        tid = body["template"]
        if tid not in sources.templates():
            raise HTTPException(404, "no such template")
        data, base = {"template": tid}, tid
        if body.get("variables"):
            data["variables"] = body["variables"]
        if body.get("own"):  # a copy of the layout to change freely: yours from the start
            d = sources.resolve_dashboard(data, cfg.settings)
            data = {k: v for k, v in d.items() if not k.startswith("_") and k not in ("orientation",)}
    elif body.get("copy"):
        data = yaml.safe_load(cfg.dashboard_text(body["copy"])) or {}
        data["name"] = f"{data.get('name') or cfg.dashboards.get(body['copy'], {}).get('name', body['copy'])} (copy)"
        base = body["copy"] + "-copy"
    else:
        data = yaml.safe_load((Path(__file__).parent / "example" / "blank.yaml").read_text(encoding="utf-8"))
        base = "my-dashboard"
    if body.get("name"):
        data["name"] = str(body["name"])
        base = slugify(body["name"])
    did, n = base, 2
    while (DASH_DIR / f"{did}.yaml").exists():
        did, n = f"{base}-{n}", n + 1
    cfg.save_dashboard(did, dump_yaml(data))
    if body.get("slot") not in (None, ""):
        st = copy.deepcopy(cfg.settings)
        slots = (list(st.get("slots") or []) + [None] * SLOTS)[:SLOTS]
        slots[int(body["slot"])] = did
        st["slots"] = slots
        cfg.save_settings(st)
    return {"ok": True, "id": did}


# ---------------------------------------------------------------------- templates
@app.get("/api/templates")
async def list_templates():
    used: dict[str, list] = {}
    for did, d in cfg.dashboards.items():
        if d.get("_template"):
            used.setdefault(d["_template"], []).append(did)
    out = []
    conn = await _connections()
    for t in sources.templates().values():
        src = sources.SOURCES[t["source"]]
        needs = [x for x in src["secrets"] if not cfg.secret(x)]
        c = conn.get(src["id"]) or {}
        # a refused key blocks; Readwise merely unreachable for a moment doesn't
        broken = c.get("error", "") if not needs and src["secrets"] and not c.get("ok") and (
            src["id"] == "immich" or "refused" in c.get("error", "")) else ""
        if not broken and t["id"] == "immich" and not cfg.album_lists:
            broken = "make a photo list on the Photos tab first"
        out.append({k: t[k] for k in ("id", "source", "name", "description", "variables")}
                   | {"dashboards": used.get(t["id"], []), "color": src["color"], "needs": needs, "broken": broken})
    return out


@app.get("/api/templates/{tid}", response_class=PlainTextResponse)
async def template(tid: str, resolved: bool = False):
    """The template file; resolved=1 fills in the variables' defaults (for previews)."""
    if resolved:
        if tid not in sources.templates():
            raise HTTPException(404, "no such template")
        d = sources.resolve_dashboard({"template": tid}, cfg.settings)
        return dump_yaml({k: v for k, v in d.items() if not k.startswith("_")})
    text = sources.template_text(tid)
    if text is None:
        raise HTTPException(404, "no such template")
    return text


# ---------------------------------------------------------------------- connections
async def _connections(force: bool = False) -> dict:
    """Whether Readwise and Immich answer with the keys given (checked at most every 10 min,
    and whenever a key changes)."""
    st = state("connections")
    if not force and time.time() - st.get("at", 0) < 600:
        return st.get("result") or {}
    out = {}
    token = cfg.secret("readwise_token")
    if token:
        try:
            r = await http.client.get("https://readwise.io/api/v2/auth/", headers={"Authorization": f"Token {token}"})
            out["readwise"] = {"ok": r.status_code == 204, "set": True,
                               "error": "" if r.status_code == 204 else
                               ("Readwise refused the token" if r.status_code == 401 else f"Readwise answered HTTP {r.status_code}")}
        except Exception as e:
            out["readwise"] = {"ok": False, "set": True, "error": f"can't reach Readwise ({type(e).__name__})"}
    else:
        out["readwise"] = {"ok": False, "set": False, "error": "no token yet"}
    out["immich"] = await photos.check(cfg, http)
    st["at"], st["result"] = time.time(), out
    st.save()
    return out


@app.get("/api/connections")
async def connections(force: int = 0):
    return await _connections(bool(force))


# ---------------------------------------------------------------------- photos (Immich)
@app.get("/api/photos")
async def photo_lists():
    """The photo lists, and the Immich albums they can play."""
    out = {"lists": cfg.photo_lists, "albums": [], "error": ""}
    try:
        out["albums"] = await photos.albums(cfg, http)
    except ValueError as e:
        out["error"] = str(e)
    return out


@app.put("/api/photos/lists")
async def put_photo_lists(request: Request):
    body = await request.json()
    cfg.save_photo_lists(body.get("lists", body))
    render.CACHE.entries.clear()
    sync.mark_dirty()
    _spawn(photos.prefetch(cfg, http))  # every photo onto the server now
    return {"ok": True, "lists": cfg.photo_lists}


@app.get("/api/photos/assets")
async def photo_assets(list: str = "", rules: str = ""):
    """The photos a list plays, in its order, with the hidden ones marked. `rules` (JSON): a
    list's unsaved settings; else the saved list `list`."""
    lst = json.loads(rules) if rules else (cfg.photo_lists or {}).get(list)
    if lst is None:
        raise HTTPException(404, "no such photo list")
    items = await photos.list_assets(cfg, http, lst, include_hidden=True)
    return {"count": sum(not x["_hidden"] for x in items), "hidden": sum(x["_hidden"] for x in items),
            "items": [{"id": x["id"], "hidden": x["_hidden"], "label": photos.meta_for(lst, x), "taken": photos.taken(x)[:10],
                       "stored": photos.stored(x["id"]), "changed": x["id"] in (lst.get("photos") or {}),
                       "item": photos.item_for(lst, x["id"])}
                      for x in items],
            "defaults": photos.defaults(lst), "progress": photos.progress}


@app.post("/api/photos/assets")
async def photo_assets_draft(request: Request):
    """The same for a list's unsaved settings, sent whole: with its hidden and edited photos a
    list is too long for a web address (nginx takes 8 KB)."""
    return await photo_assets(rules=json.dumps(await request.json()))


@app.get("/api/photos/thumb/{asset}.jpg")
async def photo_thumb(asset: str):
    if not re.fullmatch(r"[0-9a-f-]{36}", asset):
        raise HTTPException(400, "bad asset id")
    raw = await photos.picture(cfg, http, asset)
    return Response(artlib.as_jpeg(raw, 360), media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


def _asset_id(asset: str) -> str:
    if not re.fullmatch(r"[0-9a-f-]{36}", asset):
        raise HTTPException(400, "bad asset id")
    return asset


async def _photo_png(lst: dict, asset: str, item: dict | None, w: int, h: int, scale: float) -> Response:
    raw = await photos.picture(cfg, http, asset)
    try:
        found = next((x for x in await photos.list_assets(cfg, http, lst, include_hidden=True) if x["id"] == asset), None)
    except ValueError:
        found = None
    meta = photos.meta_for(lst, found or {"id": asset})
    it = photos.item_for(lst, asset) | (item or {})
    meta |= {k: it[k] for k in ("title", "date") if it.get(k)}
    img = artlib.render_item(raw, meta, it, int(w), int(h), render.tone_levels(cfg), caption=True)
    if scale < 1:
        img = img.resize((int(img.width * scale), int(img.height * scale)))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})


@app.get("/api/photos/render/{asset}.png")
async def photo_render(asset: str, list: str = "", rules: str = "", w: int = 800, h: int = 480, scale: float = 1.0):
    """How a photo looks on the X4, as list `list` shows it (or with its unsaved `rules`)."""
    lst = json.loads(rules) if rules else (cfg.photo_lists or {}).get(list) or {}
    return await _photo_png(lst, _asset_id(asset), None, w, h, scale)


@app.post("/api/photos/render.png")
async def photo_render_draft(request: Request, w: int = 800, h: int = 480):
    """{list, asset, item}: a photo with unsaved changes, for the editor."""
    body = await request.json()
    lst = (cfg.photo_lists or {}).get(str(body.get("list"))) or {}
    return await _photo_png(lst, _asset_id(str(body.get("asset"))), body.get("item") or {}, w, h, 1.0)


@app.get("/api/photos/source/{asset}.jpg")
async def photo_source(asset: str):
    raw = await photos.picture(cfg, http, _asset_id(asset))
    return Response(artlib.as_jpeg(raw, 1200), media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@app.put("/api/photos/item")
async def photo_item(request: Request):
    """{list, asset, item}: how one photo is shown (what differs from the list's defaults)."""
    body = await request.json()
    lists = copy.deepcopy(cfg.photo_lists or {})
    lst = lists.get(str(body.get("list")))
    if lst is None:
        raise HTTPException(404, "no such photo list")
    aid = _asset_id(str(body.get("asset")))
    base = photos.defaults(lst)
    own = {k: v for k, v in (body.get("item") or {}).items() if k in photos.TUNING and v not in (None, "")
           and base.get(k) != v}
    ph = lst.setdefault("photos", {})
    if own:
        ph[aid] = own
    else:
        ph.pop(aid, None)
    if "hidden" in body:
        lst["hidden"] = [x for x in lst.get("hidden") or [] if x != aid] + ([aid] if body["hidden"] else [])
    cfg.save_photo_lists(lists)
    render.CACHE.entries.clear()
    sync.mark_dirty()
    return {"ok": True, "item": photos.item_for(lst, aid), "list": cfg.photo_lists.get(str(body.get("list")))}


@app.get("/api/photos/progress")
async def photo_progress():
    return photos.progress


# ---------------------------------------------------------------------- highlights
@app.post("/api/highlights")
async def highlights_draft(request: Request):
    """The highlights that a list's unsaved rules (the body) pick."""
    return await highlights(rules=json.dumps(await request.json()))


@app.get("/api/highlights")
async def highlights(list: str = "", rules: str = ""):
    """The highlights a list plays, in its order, with the hidden ones marked and those the
    quality filter leaves out (with why): for the Highlights tab. `rules` (JSON) are a list's
    unsaved rules; else the saved list `list`."""
    if rules:
        try:
            opts = json.loads(rules)
        except ValueError:
            raise HTTPException(400, "rules: not JSON")
    else:
        opts = dict((cfg.highlight_lists or {}).get(list) or {})
        if not opts:
            raise HTTPException(404, "no such highlight list")
    opts.pop("list", None)
    ctx = render.make_context(cfg, http, state, 0, {})
    src, items = await rw.highlight_pool(ctx, opts, include_hidden=True, include_left_out=True)
    hid = rw.hidden(state)
    kept = [h for h in items if not h["left_out"]]
    shown = [h for h in kept if not h["hidden"]][:rw.MAX_POOL]
    return {"source": src, "count": len(shown), "hidden_here": sum(h["hidden"] for h in kept),
            "left_out": len(items) - len(kept), "hidden_total": len(hid),
            "items": [{"id": h.get("id"), "text": h["text"], "title": h.get("title"), "author": h.get("author"),
                       "category": h.get("category"), "words": rw.words(h["text"]), "hidden": h["hidden"],
                       "left_out": h["left_out"]} for h in items]}


@app.get("/api/highlight-lists")
async def highlight_lists():
    """The lists, and what their rules can pick from: your books (with authors) and tags."""
    ctx = render.make_context(cfg, http, state, 0, {})
    books: dict = {}
    tags: dict = {}
    try:
        st = await rw.sync_mirror(ctx)
        for h in rw.all_highlights(st):
            b = books.setdefault(h.get("title") or "", {"title": h.get("title") or "", "author": h.get("author") or "",
                                                         "category": h.get("category") or "", "count": 0})
            b["count"] += 1
            for t in h.get("tags") or []:
                if t and not str(t).startswith("."):
                    tags[t] = tags.get(t, 0) + 1
    except Exception as e:
        log.info("highlight lists: no Readwise library yet (%s)", e)
    return {"lists": cfg.highlight_lists,
            "books": sorted((b for b in books.values() if b["title"]), key=lambda b: -b["count"]),
            "tags": sorted(tags, key=lambda t: -tags[t])}


@app.put("/api/highlight-lists")
async def put_highlight_lists(request: Request):
    body = await request.json()
    cfg.save_highlight_lists(body.get("lists", body))
    render.CACHE.entries.clear()
    sync.mark_dirty()
    return {"ok": True, "lists": cfg.highlight_lists}


@app.put("/api/highlights/{hid}")
async def hide_highlight(hid: str, request: Request):
    """{hidden: true|false}: hide a highlight from inkdash for good, or bring it back."""
    body = await request.json()
    st = state("highlights")
    hidden = st.setdefault("hidden", {})
    if body.get("hidden"):
        hidden[hid] = {"at": time.time(), "from": "web"}
    else:
        hidden.pop(hid, None)
    st.save()
    sync.mark_dirty()
    render.CACHE.entries.clear()
    return {"ok": True, "hidden_total": len(hidden)}


# ---------------------------------------------------------------------- previews
@app.post("/api/preview.png")
async def preview_draft(request: Request, page: int = 0, mode: str = "logical", scale: float = 1.0, bw: bool = False,
                        side: bool = False):
    """Render a dashboard from YAML that may not be saved (editor and templates)."""
    text = (await request.body()).decode("utf-8")
    try:
        d = yaml.safe_load(text) or {}
        if not isinstance(d, dict):
            raise ConfigError("top level must be a mapping")
        if d.get("template"):
            d = sources.resolve_dashboard(d, cfg.settings)
        validate_dashboard(d, cfg.settings)
    except (ConfigError, yaml.YAMLError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return await _preview(d, page, mode, scale, bw, side)


@app.get("/api/preview/{did}.png")
async def preview_saved(did: str, page: int = 0, mode: str = "logical", scale: float = 1.0, bw: bool = False,
                        side: bool = False):
    d = cfg.get_dashboard(did)
    if not d:
        raise HTTPException(404, "no such dashboard")
    return await _preview(d, page, mode, scale, bw, side)


async def _preview(d: dict, page: int, mode: str, scale: float, bw: bool = False, side: bool = False):
    """bw: as the X4 shows it while you browse (its quick black-and-white frame); side: with
    the icons the X4 draws by its side buttons while it's awake."""
    logical, panel, norm, n, levels = await render.render(cfg, http, state, d, page, preview=True, show_side=side)
    img = panel if mode == "device" else logical
    img = img.convert("L")
    if bw:
        img = render.quick_image(img, levels).convert("L")
    if scale < 1:
        img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    lead = _lead(d)
    return Response(buf.getvalue(), media_type="image/png",
                    headers={"X-Page": str(norm), "X-Page-Count": str(n or 0), "Cache-Control": "no-store",
                             "X-Side": ",".join(render.side_for(d, lead)),
                             "X-Side-Help": quote(lead.side_help if lead is not None else ""),
                             "X-Boxes": ";".join(f"{w.get('type')},{x},{y},{bw},{bh}"
                                                 for w, (x, y, bw, bh) in render.layout(d))})


# ---------------------------------------------------------------------- logs, about
@app.get("/api/logs", response_class=PlainTextResponse)
async def logs(lines: int = 300, level: str = "", download: bool = False):
    out = LOG_RING.lines
    if level:
        out = [x for x in out if f" {level.upper()} " in x]
    if download:
        return PlainTextResponse("\n".join(out) + "\n", headers=_attachment("inkdash-server-log"))
    return "\n".join(out[-max(1, min(lines, 2000)):])


@app.get("/api/about")
async def about():
    import platform

    return {"version": VERSION, "python": platform.python_version(), "repo": cfg.device.get("firmware_repo"),
            "config_dir": str(CONFIG_DIR), "widgets": len(plugins.REGISTRY), "dashboards": len(cfg.dashboards),
            "firmware_offered": (firmware.local_info() or {}).get("version"),
            "device_firmware": state("device").get("fw")}


# ---------------------------------------------------------------------- widgets & secrets
@app.get("/api/widgets")
async def widgets():
    return {"widgets": plugins.describe(), "errors": plugins.LOAD_ERRORS}


@app.get("/api/secrets")
async def get_secrets():
    return {"secrets": cfg.secret_status(), "device_token": cfg.secret("device_token")}


@app.put("/api/secrets")
async def put_secrets(request: Request):
    body = await request.json()
    if not isinstance(body, dict) or not all(re.fullmatch(r"[a-z0-9_]+", k) for k in body):
        raise HTTPException(400, "expected {name: value} with lowercase names")
    cfg.save_secrets({k: (str(v) if v is not None else None) for k, v in body.items()})
    render.CACHE.entries.clear()
    return {"ok": True, "connections": await _connections(force=True)}


# ---------------------------------------------------------------------- firmware
@app.post("/api/firmware")
async def upload_firmware(file: UploadFile = File(...)):
    version = firmware.store(await file.read())
    return {"ok": True, "version": version}


@app.delete("/api/firmware")
async def delete_firmware():
    firmware.remove()
    return {"ok": True}


@app.get("/api/firmware/latest")
async def firmware_latest():
    return await firmware.latest_release(cfg, http)


@app.post("/api/firmware/fetch")
async def firmware_fetch():
    rel = await firmware.latest_release(cfg, http)
    if not rel.get("url"):
        raise HTTPException(404, rel.get("error") or "no firmware release found")
    version = firmware.store(await http.bytes(rel["url"], ttl=60))
    return {"ok": True, "version": version}


# ---------------------------------------------------------------------- art
@app.get("/api/art")
async def art_library():
    """The art library: every artwork (picture, label, tuning) and the collections."""
    return {"artworks": cfg.art.get("artworks") or {}, "collections": cfg.collections}


@app.put("/api/art/collections")
async def put_art_collections(request: Request):
    """{collections}: their names and the order of their artworks."""
    body = await request.json()
    cfg.save_art({"artworks": dict(cfg.art.get("artworks") or {}), "collections": body.get("collections", body)})
    return {"ok": True, "collections": cfg.collections}


def _add_artwork(file: str, collection: str = "") -> str:
    art = copy.deepcopy(cfg.art)
    aid = new_art_id(art["artworks"], Path(file).stem)
    art["artworks"][aid] = {"file": file}
    if collection and collection in art["collections"]:
        art["collections"][collection].setdefault("items", []).append(aid)
    cfg.save_art(art)
    return aid


@app.post("/api/art/upload")
async def art_upload(file: UploadFile = File(...), collection: str = ""):
    """A picture from your computer becomes an artwork (in `collection` too, if given)."""
    data = await file.read()
    if len(data) > artlib.MAX_DOWNLOAD:
        raise HTTPException(413, "that picture is over 40 MB")
    return {"ok": True, "id": _add_artwork(artlib.store_upload(file.filename or "picture.jpg", data), collection)}


@app.post("/api/art/import")
async def art_import(file: UploadFile = File(...), collection: str = ""):
    """A CSV of artworks (title, artist, year, location, image link): each picture is downloaded
    once and labelled; ones already in the pool (same title and artist) are skipped."""
    try:
        rows = artlib.parse_csv(artlib.csv_text(await file.read()))
    except ValueError as e:
        raise HTTPException(400, str(e))
    no_link = sum(not r["image"] for r in rows)
    rows = [r for r in rows if r["image"]]
    have = {((a.get("title") or "").lower(), (a.get("artist") or "").lower()) for a in (cfg.art.get("artworks") or {}).values()}
    todo = [r for r in rows if (r["title"].lower(), r["artist"].lower()) not in have or not r["title"]]
    skipped = len(rows) - len(todo)
    sem = asyncio.Semaphore(3)

    async def one(r):
        async with sem:
            try:
                return r, await artlib.download(http.client, artlib.fix_link(r["image"])), ""
            except Exception as e:
                return r, None, str(e) or type(e).__name__

    results = await asyncio.gather(*(one(r) for r in todo))
    art = copy.deepcopy(cfg.art)
    added, failed = [], []
    for r, f, err in results:
        if not f:
            failed.append({"title": r["title"] or r["image"], "error": err})
            continue
        aid = new_art_id(art["artworks"], r["title"] or Path(f).stem)
        art["artworks"][aid] = {"file": f} | {k: r[k] for k in ("title", "artist", "year", "place") if r[k]}
        if collection in art["collections"]:
            art["collections"][collection].setdefault("items", []).append(aid)
        added.append(aid)
    if added:
        cfg.save_art(art)
        sync.mark_dirty()
    return {"ok": True, "added": len(added), "skipped": skipped, "no_link": no_link, "failed": failed, "ids": added}


@app.post("/api/art/fetch")
async def art_fetch(request: Request):
    """{url, collection}: the server downloads the picture at a direct link once."""
    body = await request.json()
    f = await artlib.download(http.client, str(body.get("url") or ""))
    return {"ok": True, "id": _add_artwork(f, str(body.get("collection") or ""))}


@app.put("/api/art/artworks/{aid}")
async def put_artwork(aid: str, request: Request):
    """An artwork's label and tuning (its picture stays)."""
    body = await request.json()
    art = copy.deepcopy(cfg.art)
    if aid not in art["artworks"]:
        raise HTTPException(404, "no such artwork")
    keep = {"file": art["artworks"][aid]["file"]}
    art["artworks"][aid] = keep | {k: v for k, v in body.items()
                                   if k in ("title", "artist", "year", "place", "crop", "rotate", "fit", "dither",
                                            "adjust", "caption") and v not in (None, "")}
    cfg.save_art(art)
    return {"ok": True, "artwork": art["artworks"][aid]}


@app.delete("/api/art/artworks/{aid}")
async def delete_artwork(aid: str):
    """Out of the library and every collection; an uploaded picture is deleted too."""
    art = copy.deepcopy(cfg.art)
    art["artworks"].pop(aid, None)
    cfg.save_art(art)
    artlib.prune_uploads(cfg.art["artworks"])
    return {"ok": True}


@app.get("/api/art/source.jpg")
async def art_source(id: str):
    """An artwork's picture, as it is (for the crop editor), as JPEG."""
    a = (cfg.art.get("artworks") or {}).get(id)
    if not a:
        raise HTTPException(404, "no such artwork")
    _, raw = artlib.load(a)
    return Response(artlib.as_jpeg(raw, 1200), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/api/art/render.png")
async def art_render(request: Request, w: int = 800, h: int = 480, scale: float = 1.0):
    """How an artwork will look on the X4: {id} or {artwork: {...unsaved changes, id}}."""
    body = await request.json()
    arts = cfg.art.get("artworks") or {}
    a = dict(arts.get(body.get("id") or (body.get("artwork") or {}).get("id")) or {}) | (body.get("artwork") or {})
    if not a.get("file"):
        raise HTTPException(404, "no such artwork")
    meta, raw = artlib.load(a)
    img = artlib.render_item(raw, meta, a, int(w), int(h), render.tone_levels(cfg),
                             caption=body.get("caption", True))
    if scale < 1:
        img = img.resize((int(img.width * scale), int(img.height * scale)))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})
