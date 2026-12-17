"""inkdash server: web UI + device API."""
from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import io
import logging
import os
import random
import re
import secrets as pysecrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlparse
from zoneinfo import available_timezones

import httpx
import yaml
from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse

from . import art as artlib
from . import firmware, plugins, render, sources, sync
from .config import CONFIG_DIR, PLUGIN_DIR, slugify
from .config import (ART_DIR, DASH_DIR, DAYS, DEFAULT_SIDE, ENV_SECRETS, FIRMWARE_DIR, SLOTS, Config, ConfigError,
                     dump_yaml,
                     validate_dashboard)
from .store import Http, State

VERSION = "1.8.1"
log = logging.getLogger("inkdash")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")

class _Ring(logging.Handler):
    """The last log lines, for the web UI's Logs window."""
    def __init__(self, n=800):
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


async def _background():
    last_fw_check = 0.0
    last_sig = None
    while True:
        try:
            cfg.reload()
            plugins.sync_plugins_cached(0)
            await render.warm(cfg, http, state)
            if cfg._sig != last_sig:
                last_sig = cfg._sig
                sync.mark_dirty()
            # an X4 that syncs (1.7+) finds its frames ready: rebuild after changes, a little
            # before it is due back, and every 10 minutes otherwise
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
    plugins.sync_plugins_cached(0)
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


@app.exception_handler(artlib.HostPaused)
async def host_paused(_, exc):
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=503)


@app.exception_handler(httpx.HTTPError)
async def upstream_error(_, exc: httpx.HTTPError):
    """A museum, API or image host refused or failed: say which, instead of a bare 500."""
    if isinstance(exc, httpx.HTTPStatusError):
        host = exc.request.url.host
        code = exc.response.status_code
        hint = " (that server blocks this address; try again later or pick another source)" if code in (403, 429) else ""
        msg = f"{host} answered {code}{hint}"
    else:
        msg = f"couldn't reach {getattr(getattr(exc, 'request', None), 'url', 'the server')}: {exc.__class__.__name__}"
    log.warning("upstream: %s", msg)
    return JSONResponse({"ok": False, "error": msg}, status_code=502)


@app.get("/healthz")
async def healthz():
    return {"ok": True}


# ---------------------------------------------------------------------- scheduling
def _parse_hhmm(s: str) -> int:
    h, m = str(s).strip().split(":")
    return int(h) * 60 + int(m)


def _in_range(now: datetime, a: int, b: int) -> bool:
    m = now.hour * 60 + now.minute
    return (a <= m < b) if a < b else (m >= a or m < b)


def _quiet_until(now: datetime, spec: str | None) -> datetime | None:
    if not spec:
        return None
    try:
        a, b = (_parse_hhmm(p) for p in spec.split("-"))
    except Exception:
        return None
    if not _in_range(now, a, b):
        return None
    end = now.replace(hour=b // 60, minute=b % 60, second=0, microsecond=0)
    if end <= now:
        end += timedelta(days=1)
    return end


def scheduled_dashboard(now: datetime) -> str | None:
    """First schedule rule matching now (day + time window), if any."""
    for r in cfg.settings.get("schedule") or []:
        days = r.get("days") or list(DAYS)
        try:
            a, b = _parse_hhmm(r["from"]), _parse_hhmm(r["to"])
        except Exception:
            continue
        # a window that crosses midnight belongs to the day it started on
        day = now if not (a > b and now.hour * 60 + now.minute < b) else now - timedelta(days=1)
        if DAYS[day.weekday()] in days and _in_range(now, a, b) and cfg.visible(r.get("dashboard")):
            return r["dashboard"]
    return None


def _next_wake(now: datetime, minutes: int, quiet: str | None) -> int:
    minutes = max(1, int(minutes))
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elapsed = (now - midnight).total_seconds()
    nxt = midnight + timedelta(seconds=(elapsed // (minutes * 60) + 1) * minutes * 60 + 20)
    # wake at the start of the next schedule rule too, so a schedule switch is on time
    for r in cfg.settings.get("schedule") or []:
        try:
            a = _parse_hhmm(r["from"])
        except Exception:
            continue
        start = midnight + timedelta(minutes=a, seconds=20)
        if start <= now:
            start += timedelta(days=1)
        nxt = min(nxt, start)
    q = _quiet_until(nxt, quiet)
    if q:
        nxt = q + timedelta(seconds=20)
    return max(60, int((nxt - now).total_seconds()))


def side_action(did: str | None, delta: int) -> str:
    d = cfg.dashboards.get(did or "") or {}
    sb = DEFAULT_SIDE | (d.get("side_buttons") or {})
    return sb["left"] if delta < 0 else sb["right"]


def resolve(slot: int, delta: int, wake: str, now: datetime) -> tuple[str | None, int, int]:
    """Which dashboard the X4 shows: (dashboard id, slot reported back, item offset).

    A button press shows that button's dashboard and holds it for
    manual_hold_minutes. The X4 reports side-button presses as a page delta
    (-1 / +1); what they do (previous, next, random, first) is set per dashboard.
    Timed wakes after the hold follow the schedule, and every dashboard goes
    back to its automatic selection (offset 0)."""
    slots = cfg.slot_ids()
    dev = state("device")
    nav = dev.setdefault("nav", {})
    hold = int(cfg.device.get("manual_hold_minutes", 30)) * 60
    if wake == "button":
        dev["manual_until"] = time.time() + hold
        dev["manual_slot"] = slot
        did = slots[slot] if 0 <= slot < SLOTS else dev.get("dashboard") if slot == SLOTS else None
        dev["manual_dashboard"] = did
        if did and delta:
            action = side_action(did, delta)
            cur = int(nav.get(did, 0))
            # the X4 sends side presses made while a download ran as one delta (e.g. +3)
            nav[did] = {"previous": cur - abs(delta), "next": cur + abs(delta),
                        "random": random.randint(1, 10 ** 6), "first": 0}.get(action, cur)
        return did, slot, int(nav.get(did or "", 0))
    if time.time() < dev.get("manual_until", 0):
        s = int(dev.get("manual_slot", slot))
        did = slots[s] if 0 <= s < SLOTS else dev.get("manual_dashboard")
        return did, s, int(nav.get(did or "", 0))
    dev["nav"] = {}
    sched = scheduled_dashboard(now)
    if sched:
        s = slots.index(sched) if sched in slots else SLOTS
        return sched, s, 0
    if 0 <= slot < SLOTS and slots[slot]:
        return slots[slot], slot, 0
    first = next((i for i, d in enumerate(slots) if d), None)
    return (slots[first], first, 0) if first is not None else (None, slot, 0)


# ---------------------------------------------------------------------- device API
def _record_telemetry(request: Request, q: dict, slot: int, page: int, did: str | None, now: datetime):
    dev = state("device")
    for k in ("bat", "mv", "rssi"):
        if q.get(k, "").lstrip("-").isdigit():
            dev[{"bat": "battery"}.get(k, k)] = int(q[k])
    dev.update({"fw": q.get("fw", "?"), "wake": q.get("wake", "?"), "slot": slot, "page": page, "dashboard": did,
                "ip": request.client.host if request.client else "?", "last_seen": time.time(),
                "last_seen_local": now.strftime("%a %H:%M")})
    # SD card: inkdash's frames / the whole card, in MB ("12/30436")
    sd = q.get("sd", "")
    if "/" in sd and all(x.isdigit() for x in sd.split("/", 1)):
        dev["sd_used_mb"], dev["sd_total_mb"] = (int(x) for x in sd.split("/", 1))
    dev.pop("battery_empty", None)  # it's syncing again
    hist = dev.setdefault("battery_history", [])
    if "battery" in dev and (not hist or time.time() - hist[-1][0] > 600):
        hist.append([int(time.time()), dev["battery"]])
        del hist[:-1000]
    dev.save()


def _slot_names() -> str:
    names = []
    for did in cfg.slot_ids():
        d = cfg.dashboards.get(did) if did else None
        names.append(quote((d or {}).get("name") or did or "", safe=""))
    return "|".join(names)


@app.get("/api/device/frame")
async def device_frame(request: Request, slot: int = 0, page: int = 0, wake: str = "timer", fmt: str = "bw"):
    cfg.reload()
    now = render.make_context(cfg, http, state).now
    did, slot_out, page = resolve(slot, page, wake, now)
    dash = cfg.get_dashboard(did)
    _record_telemetry(request, dict(request.query_params), slot_out, page, did, now)

    minutes = int((dash or {}).get("refresh_minutes") or cfg.device.get("refresh_minutes", 30))
    quiet = cfg.device.get("quiet_hours")
    headers = {
        "X-Sleep": str(_next_wake(now, minutes, quiet)),
        "X-Slot": str(slot_out),
        "X-Slot-Count": str(SLOTS),
        "X-Slot-Names": _slot_names(),
        "X-Orientation": cfg.orientation,
        "X-UI-URL": state("server").get("ui_url", ""),
        # seconds without a press before a quickly-shown black-and-white frame turns 4-gray (0: always gray)
        "X-Gray-Delay": str(int(cfg.device.get("quick_browse_seconds", 3) or 0)),
        "Cache-Control": "no-store",
    }
    fw = firmware.local_info()
    if fw:
        headers["X-Firmware"] = fw["version"]
    if dash and dash.get("refresh") in ("full", "half", "fast"):
        headers["X-Refresh"] = dash["refresh"]
    if dash is None:
        dash = _empty_dashboard(slot_out)

    inm = request.headers.get("if-none-match")
    if wake == "timer" and _quiet_until(now, quiet) and inm:
        headers["X-Page"] = "0"
        return Response(status_code=304, headers=headers)

    _, panel, _, _, levels = await render.render(cfg, http, state, dash, page, allow_gray=fmt in ("gray4", "gray4q"))
    data = render.pack(panel, levels)
    if levels and fmt == "gray4q":  # firmware 1.6+: a dithered 1-bit plane for quick browsing
        data += render.quick_plane(panel, levels)
    etag = hashlib.sha1(data).hexdigest()[:20]
    # X-Page 0: the X4 counts side-button presses from zero again (they are deltas)
    headers |= {"ETag": etag, "X-Page": "0", "X-Format": "gray4" if levels else "bw"}
    if inm and inm.strip('"') == etag:
        return Response(status_code=304, headers=headers)
    return Response(content=data, media_type="application/octet-stream", headers=headers)


def _empty_dashboard(slot: int) -> dict:
    return {"name": "Empty", "orientation": cfg.orientation, "grid": [1, 1], "widgets": [{
        "type": "text", "options": {"text": f"No dashboard on button {slot + 1}.\nPick one on the Dashboards tab.",
                                    "align": "center", "max_size": 28}}]}


@app.get("/api/device/firmware")
async def device_firmware():
    f = FIRMWARE_DIR / "firmware.bin"
    if not f.exists():
        raise HTTPException(404, "no firmware offered")
    return FileResponse(f, media_type="application/octet-stream")


@app.get("/api/device/manifest", response_class=PlainTextResponse)
async def device_manifest(request: Request, chosen: int = -1, item: int = 0, ago: int = 10 ** 9,
                          wake: str = "timer"):
    """What the X4 (1.7+) should have, and what to show now. `chosen`/`item`/`ago`: the
    dashboard and item picked on the X4 itself (offline) and how many seconds ago."""
    cfg.reload()
    now = render.make_context(cfg, http, state).now
    st = state("sync")
    if not st.get("active"):
        st["active"] = True
        st.save()
    # Never keep the X4 waiting long (it gives up after 30 s): a first build of hundreds
    # of frames runs in the background and the X4 is told to come back.
    manifest = await sync.ready(cfg, http, state, wait=15)
    if not manifest:
        p = sync.progress
        return PlainTextResponse(f"building={p['done']}/{p['total']}\n", status_code=503,
                                 headers={"Retry-After": "10"})
    dashes = manifest.get("dashboards") or []
    valid = [d for d in dashes if d and d["keys"]]
    by_id = {d["id"]: d for d in valid}

    dev = state("device")
    hold = int(cfg.device.get("manual_hold_minutes", 30)) * 60
    show = None
    if 0 <= chosen < len(dashes) and dashes[chosen] and ago < hold:
        show = (chosen, min(max(0, item), len(dashes[chosen]["keys"]) - 1))  # your choice, for the hold
        dev["manual_until"] = time.time() - ago + hold
    else:
        sched = scheduled_dashboard(now)
        if sched in by_id:
            show = (by_id[sched]["n"], by_id[sched]["current"])
        elif 0 <= chosen < len(dashes) and dashes[chosen]:
            show = (chosen, dashes[chosen]["current"])
        elif valid:
            show = (valid[0]["n"], valid[0]["current"])
    show = show or (0, 0)
    shown = dashes[show[0]] if show[0] < len(dashes) else None
    _record_telemetry(request, dict(request.query_params), show[0], show[1], shown["id"] if shown else None, now)
    minutes = int((shown or {}).get("minutes") or cfg.device.get("refresh_minutes", 30))
    fw = firmware.local_info()
    extra = {"now": int(time.time()), "sleep": _next_wake(now, minutes, cfg.device.get("quiet_hours")),
             "orientation": cfg.orientation, "gray": int(cfg.device.get("quick_browse_seconds", 3) or 0),
             "ui": state("server").get("ui_url", ""), "firmware": (fw or {}).get("version", ""),
             "colors": cfg.device.get("colors", 4)}
    # 1.8+: the X4 moves through the plan below on its own, without WiFi, and connects
    # again at `sync`
    sync_at, plan = _offline_plan(now, manifest)
    extra |= {"sync": sync_at, "every": sync.sync_hours(cfg) * 3600, "hold": hold}
    dev = state("device")
    old_fw = str(request.query_params.get("fw", "")).startswith("1.7")
    dev["next_wake"] = time.time() + extra["sleep"] if old_fw else sync_at
    dev.save()
    return sync.manifest_text(manifest, show, extra) + "".join(f"{line}\n" for line in plan)


def _offline_plan(now: datetime, manifest: dict) -> tuple[int, list[str]]:
    """When the X4 should sync next, and what it needs until then: `c n epoch item` (a
    dashboard's current item from then on), `s epoch n` (the schedule's dashboard from then
    on, -1 for none) and `q from to` (quiet hours: no wakes)."""
    hours = sync.sync_hours(cfg)
    end = now + timedelta(hours=sync.horizon_hours(cfg))
    quiet = cfg.device.get("quiet_hours")
    lines: list[str] = []
    dashes = [d for d in manifest.get("dashboards") or [] if d and d["keys"]]
    by_id = {d["id"]: d["n"] for d in dashes}
    built = int(manifest.get("built") or now.timestamp())
    for d in dashes:
        lines.append(f"c {d['n']} {built} {d['current']}")
        lines += [f"c {d['n']} {t} {k}" for t, k in d.get("timeline") or []]
    # the schedule, sampled every 5 minutes (rules start and end on the minute)
    t, last = now, None
    while t < end:
        n = by_id.get(scheduled_dashboard(t) or "", -1)
        if n != last:
            lines.append(f"s {int(t.timestamp())} {n}")
            last = n
        t = (t + timedelta(minutes=5)).replace(second=0, microsecond=0)
        t -= timedelta(minutes=t.minute % 5)
    # quiet hours
    t = now
    while t < end:
        q = _quiet_until(t, quiet)
        if q:
            lines.append(f"q {int(t.timestamp())} {int(q.timestamp())}")
            t = q
        t += timedelta(minutes=10)
    nxt = now + timedelta(hours=hours)
    # a new day changes dates, "yesterday" and the forecast: sync just after midnight
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
    if midnight < nxt and any(_has_dated(d["id"]) for d in dashes):
        nxt = midnight
    q = _quiet_until(nxt, quiet)
    if q:
        nxt = q + timedelta(seconds=20)
    return int(nxt.timestamp()), lines


def _has_dated(did: str) -> bool:
    try:
        dash = cfg.get_dashboard(did)
    except Exception:
        return False
    return any(w.get("type") in sync.DATED for w in (dash or {}).get("widgets") or [])


@app.get("/api/sync/summary")
async def sync_summary():
    """What the X4 keeps on its SD card: frames, their size there, and per dashboard."""
    st = state("sync")
    manifest = st.get("manifest")
    if not manifest or sync.due(600):
        sync.start(cfg, http, state)
        if not manifest:
            return {"building": True, **sync.progress}
    frame = 4 * 48000 if int(cfg.device.get("colors", 4)) == 4 else 48000
    keys, per = set(), []
    for d in manifest.get("dashboards") or []:
        if not d:
            continue
        keys |= set(d["keys"])
        per.append({"n": d["n"], "id": d["id"], "screens": len(d["keys"]), "bytes": len(set(d["keys"])) * frame})
    packed = sum(sync.frame_path(k).stat().st_size for k in keys if sync.frame_path(k).exists())
    return {"frames": len(keys), "bytes": len(keys) * frame, "download": packed, "dashboards": per,
            "built": manifest.get("built"), "synced": state("device").get("last_seen") if st.get("active") else None}


@app.get("/api/device/item/{key}")
async def device_item(key: str):
    """One frame of the manifest, zlib-compressed (the X4 inflates it onto its SD card)."""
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
    return _kv({"orientation": d.get("orientation"), "colors": d.get("colors", 4),
                "refresh": d.get("refresh_minutes", 30), "sync": d.get("sync_hours", 3),
                "quiet": d.get("quiet_hours") or "off",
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
    """The X4's own record of its recent wakes (kept on its SD card, sent with each sync)."""
    body = (await request.body())[-16000:].decode("utf-8", "replace")
    st = state("device_log")
    st["text"], st["at"] = body, time.time()
    st.save()
    return PlainTextResponse("ok\n")


@app.get("/api/device-log")
async def device_log():
    st = state("device_log")
    tz = render.make_context(cfg, http, state).now.tzinfo
    lines = []
    for line in (st.get("text") or "").splitlines():
        stamp, _, rest = line.partition(" ")
        if stamp.isdigit():
            t = int(stamp)
            stamp = datetime.fromtimestamp(t, tz).strftime("%a %d %b %H:%M") if t > 1_600_000_000 else "(clock not set)"
        lines.append(f"{stamp}  {rest}")
    return {"text": "\n".join(lines), "at": st.get("at")}


@app.post("/api/device/settings")
async def device_settings_set(request: Request):
    """Settings changed in the X4's own menu: orientation, colors, refresh (form or query)."""
    q = dict(request.query_params)
    try:
        q |= dict(await request.form())
    except Exception:
        pass
    st = copy.deepcopy(cfg.settings)
    d = st["device"]
    if q.get("orientation") in ("landscape", "landscape_flipped", "portrait", "portrait_flipped"):
        d["orientation"] = q["orientation"]
    if q.get("colors") in ("2", "4"):
        d["colors"] = int(q["colors"])
    if str(q.get("refresh", "")).isdigit():
        d["refresh_minutes"] = max(5, min(1440, int(q["refresh"])))
    if str(q.get("sync", "")).isdigit():
        d["sync_hours"] = max(1, min(24, int(q["sync"])))
    cfg.save_settings(st)
    render.CACHE.entries.clear()
    return await device_settings_get()


@app.post("/api/device/update")
async def device_update():
    """'Check for updates' on the X4: fetch the newest release from GitHub if it's newer
    than what is offered, then tell the X4 which version it can install."""
    rel = await firmware.latest_release(cfg, http)
    msg = rel.get("error", "")
    if rel.get("url") and rel.get("newer"):
        try:
            firmware.store(await http.bytes(rel["url"], ttl=60))
        except Exception as e:
            msg = f"download failed: {e}"
    fw = firmware.local_info()
    return _kv({"offered": (fw or {}).get("version", ""), "latest": rel.get("version", ""), "error": msg})


# ---------------------------------------------------------------------- UI: general
@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    # remember where the web UI is opened from, so the X4's menu can show it as a QR code
    srv = state("server")
    url = str(request.base_url)
    if srv.get("ui_url") != url and not url.startswith(("http://127.", "http://localhost")):
        srv["ui_url"] = url
        srv.save()
    return (WEB / "index.html").read_text(encoding="utf-8")


@app.get("/icon.png")
async def icon():
    return FileResponse(WEB / "icon.png", media_type="image/png")


@app.get("/api/status")
async def status():
    cfg.reload()
    plugins.sync_plugins_cached()
    now = render.make_context(cfg, http, state).now
    dev = dict(state("device"))
    manual = dev.get("manual_until", 0) > time.time()
    return {
        "version": VERSION,
        "config_error": cfg.error,
        "dashboard_errors": cfg.dash_errors,
        "plugin_errors": plugins.PLUGIN_ERRORS,
        "device": dev,
        "slots": cfg.slot_ids(),
        "dashboards": [_dash_view(k, v) for k, v in cfg.dashboards.items()],
        "now_showing": {"dashboard": dev.get("dashboard"), "manual": manual,
                        "manual_until": dev.get("manual_until"), "scheduled": scheduled_dashboard(now)},
        "firmware": firmware.local_info(),
        "orientation": cfg.orientation,
    }


def _dash_view(did: str, d: dict) -> dict:
    raw = cfg.raw.get(did, {})
    tid = d.get("_template")
    tpl = sources.templates(cfg.settings).get(tid) if tid else None
    blocked = sources.blocked_by(d, cfg.settings)
    names = {s["id"]: s["name"] for s in sources.all_sources(cfg.settings)}
    return {"id": did, "name": d.get("name", did), "description": d.get("description", ""),
            "kind": "template" if tid else "personal", "template": tid,
            "customized": bool(not tid or any(k in raw for k in ("variables", "name", "description", "side_buttons",
                                                                    "refresh_minutes", "refresh"))),
            "side_help": [w.side_buttons for w in (plugins.REGISTRY.get(x.get("type")) for x in d.get("widgets") or [])
                          if w is not None and getattr(w, "side_buttons", "")],
            "template_name": (tpl or {}).get("name"), "template_source": d.get("_template_source"),
            "variables": d.get("_variables") or {}, "variable_specs": (tpl or {}).get("variables") or {},
            "sources": sources.dashboard_sources(d, cfg.settings),
            "hidden_by": [names.get(x, x) for x in blocked],
            "mtime": raw.get("_mtime", 0),
            "orientation": d.get("orientation", cfg.orientation),
            "side_buttons": DEFAULT_SIDE | (d.get("side_buttons") or {}),
            "refresh_minutes": d.get("refresh_minutes"),
            "widgets": [w.get("type") for w in d.get("widgets") or []]}


@app.post("/api/refresh-data")
async def refresh_data():
    render.CACHE.entries.clear()
    http._cache.clear()
    asyncio.create_task(render.warm(cfg, http, state))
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


@app.get("/api/timezones")
async def timezones():
    return sorted(z for z in available_timezones() if "/" in z and not z.startswith(("Etc/", "SystemV/")))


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
    """Change a dashboard's top-level settings (name, side buttons, colours…) without the YAML editor."""
    body = await request.json()
    d = yaml.safe_load(cfg.dashboard_text(did)) or {}
    for k in ("name", "description", "side_buttons", "refresh_minutes", "refresh", "variables"):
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
        tpls = sources.templates(cfg.settings)
        tid = body["template"]
        if tid not in tpls:
            raise HTTPException(404, "no such template")
        data, base = {"template": tid}, tid
        if body.get("own"):  # a copy of the layout to change freely: yours from the start
            d = sources.resolve_dashboard({"template": tid}, cfg.settings)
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
    out = []
    used = {}
    for did, d in cfg.dashboards.items():
        if d.get("_template"):
            used.setdefault(d["_template"], []).append(did)
    for t in sources.templates(cfg.settings).values():
        out.append({k: t[k] for k in ("id", "source", "origin", "name", "description", "variables")}
                   | {"dashboards": used.get(t["id"], []), "enabled": sources.enabled(cfg.settings, t["source"])})
    return out


@app.get("/api/templates/{tid}", response_class=PlainTextResponse)
async def template(tid: str, resolved: bool = False):
    """The template file; resolved=1 fills in the variables' defaults (for previews)."""
    if resolved:
        t = sources.templates(cfg.settings).get(tid)
        if not t:
            raise HTTPException(404, "no such template")
        d = sources.resolve_dashboard({"template": tid}, cfg.settings)
        return dump_yaml({k: v for k, v in d.items() if not k.startswith("_")})
    text = sources.template_text(tid, cfg.settings)
    if text is None:
        raise HTTPException(404, "no such template")
    return text


@app.put("/api/templates/{tid}")
async def put_template(tid: str, request: Request):
    sources.save_user_template(tid, (await request.body()).decode("utf-8"), cfg.settings)
    cfg.reload(force=True)
    return {"ok": True, "id": tid}


@app.post("/api/templates")
async def template_from_dashboard(request: Request):
    """{dashboard: id, source: id, name}: save a dashboard's layout as your own template."""
    body = await request.json()
    d = cfg.dashboards.get(body.get("dashboard") or "")
    if not d:
        raise HTTPException(404, "no such dashboard")
    if not sources.get_source(cfg.settings, body.get("source") or ""):
        raise HTTPException(400, "pick a data source for the template")
    name = (body.get("name") or d.get("name") or "Template").strip()
    data = {"name": name, "description": body.get("description", ""), "source": body["source"]}
    data |= {k: v for k, v in d.items() if not k.startswith("_") and k not in ("id", "name", "description")}
    tid, n = slugify(name), 2
    while tid in sources.templates(cfg.settings):
        tid, n = f"{slugify(name)}-{n}", n + 1
    sources.save_user_template(tid, dump_yaml(data), cfg.settings)
    cfg.reload(force=True)
    return {"ok": True, "id": tid}


@app.delete("/api/templates/{tid}")
async def delete_template(tid: str):
    t = sources.templates(cfg.settings).get(tid)
    if not t or t["origin"] != "user":
        raise HTTPException(400, "only your own templates can be deleted")
    _detach_template(tid)
    sources.delete_user_template(tid)
    cfg.reload(force=True)
    return {"ok": True}


def _detach_template(tid: str) -> None:
    """Dashboards following a template that goes away keep its layout as their own."""
    for did, d in list(cfg.dashboards.items()):
        if d.get("_template") == tid:
            own = {k: v for k, v in d.items() if not k.startswith("_") and k != "id"}
            cfg.save_dashboard(did, dump_yaml(own))


# ---------------------------------------------------------------------- data sources
def _source_view(s: dict) -> dict:
    secrets_ = []
    for x in s["secrets"]:
        is_secret = x.get("secret", True)
        val = cfg.secret(x["name"])
        env = os.environ.get(ENV_SECRETS.get(x["name"]) or f"INKDASH_{x['name'].upper()}")
        secrets_.append({"name": x["name"], "label": x.get("label", x["name"]), "help": x.get("help", ""),
                         "secret": is_secret, "set": bool(val), "value": "" if is_secret else val,
                         "from_env": bool(env)})
    widgets_ = [w for w in plugins.describe() if sources.source_of_widget(w["name"], cfg.settings) == s["id"]]
    tpls = [t for t in sources.templates(cfg.settings).values() if t["source"] == s["id"]]
    used: dict[str, list] = {}
    for did, d in cfg.dashboards.items():
        if d.get("_template"):
            used.setdefault(d["_template"], []).append(did)
    hidden = [did for did, d in cfg.dashboards.items() if s["id"] in sources.blocked_by(d, cfg.settings)]
    return {
        "id": s["id"], "name": s["name"], "icon": s["icon"], "description": s["description"], "origin": s["origin"],
        "enabled": sources.enabled(cfg.settings, s["id"]), "panel": s.get("panel"),
        "fields": [f | {"value": sources.get_path(cfg.settings, f["key"])} for f in s["fields"]],
        "secrets": secrets_, "widgets": widgets_, "hidden_dashboards": hidden,
        "templates": [{"id": t["id"], "name": t["name"], "description": t["description"], "origin": t["origin"],
                       "variables": t["variables"], "dashboards": used.get(t["id"], [])} for t in tpls],
    }


@app.get("/api/sources")
async def list_sources():
    plugins.sync_plugins_cached()
    free = [w for w in plugins.describe()
            if w["origin"] != "builtin" and not sources.source_of_widget(w["name"], cfg.settings)]
    core = [w for w in plugins.describe() if w["name"] in sources.CORE_WIDGETS or
            (w["origin"] != "builtin" and not sources.source_of_widget(w["name"], cfg.settings))]
    return {"sources": [_source_view(s) for s in sources.all_sources(cfg.settings)],
            "unassigned_widgets": free, "core_widgets": core}


@app.post("/api/sources")
async def new_source(request: Request):
    """Your own data source: {name}."""
    body = await request.json()
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "give the source a name")
    st = copy.deepcopy(cfg.settings)
    cs = st.setdefault("custom_sources", {})
    sid, n = slugify(name).replace("-", "_"), 2
    while sid in cs or sid in sources.SOURCES:
        sid, n = f"{slugify(name).replace('-', '_')}_{n}", n + 1
    cs[sid] = {"name": name, "description": "", "icon": "puzzle-outline", "keys": [], "widgets": []}
    cfg.save_settings(st)
    return {"ok": True, "id": sid}


@app.put("/api/sources/{sid}")
async def put_source(sid: str, request: Request):
    s = sources.get_source(cfg.settings, sid)
    if not s:
        raise HTTPException(404, "no such data source")
    body = await request.json()
    settings = copy.deepcopy(cfg.settings)
    if "enabled" in body:
        sources.set_path(settings, f"sources.{sid}.enabled", bool(body["enabled"]))
    allowed = {f["key"]: f for f in s["fields"]}
    for k, v in (body.get("fields") or {}).items():
        if k in allowed:
            if allowed[k].get("type") == "number" and v not in (None, ""):
                v = float(v)
            sources.set_path(settings, k, v)
    removed_keys = []
    if s["origin"] == "custom":
        c = settings["custom_sources"][sid]
        for k in ("name", "description", "icon"):
            if body.get(k) is not None:
                c[k] = str(body[k]).strip() or c.get(k)
        if body.get("keys") is not None:
            keys = [str(k).strip().lower() for k in body["keys"] if str(k).strip()]
            removed_keys = [k for k in c.get("keys") or [] if k not in keys]
            c["keys"] = list(dict.fromkeys(keys))
        if body.get("widgets") is not None:
            c["widgets"] = [str(w) for w in body["widgets"]]
    cfg.save_settings(settings)
    allowed_secrets = {x["name"] for x in sources.get_source(cfg.settings, sid)["secrets"]}
    upd = {k: (str(v) if v is not None else None) for k, v in (body.get("secrets") or {}).items()
           if k in allowed_secrets}
    upd |= {k: "" for k in removed_keys}
    if upd:
        cfg.save_secrets(upd)
    render.CACHE.entries.clear()
    return {"ok": True}


@app.delete("/api/sources/{sid}")
async def delete_source(sid: str):
    """Remove one of your own sources: its keys and templates go; dashboards made from
    its templates keep their layout as your own."""
    s = sources.get_source(cfg.settings, sid)
    if not s or s["origin"] != "custom":
        raise HTTPException(400, "only sources you made can be removed")
    for t in [t for t in sources.templates(cfg.settings).values() if t["source"] == sid]:
        _detach_template(t["id"])
        sources.delete_user_template(t["id"])
    st = copy.deepcopy(cfg.settings)
    keys = st["custom_sources"].pop(sid, {}).get("keys") or []
    st.get("sources", {}).pop(sid, None)
    cfg.save_settings(st)
    if keys:
        cfg.save_secrets({k: "" for k in keys})
    render.CACHE.entries.clear()
    return {"ok": True}


@app.get("/api/ha/entities")
async def ha_entities():
    """Home Assistant entities for the entity pickers in dashboard settings."""
    url, token = cfg.secret("home_assistant_url"), cfg.secret("home_assistant_token")
    if not url or not token:
        return {"entities": [], "error": "Add the Home Assistant URL and token on the Data sources tab."}
    states = await http.json(url.rstrip("/") + "/api/states", headers={"Authorization": f"Bearer {token}"}, ttl=60)
    return {"entities": sorted(({"id": x["entity_id"], "name": x.get("attributes", {}).get("friendly_name", ""),
                                 "unit": x.get("attributes", {}).get("unit_of_measurement", "")}
                                for x in states or []), key=lambda e: e["id"])}


@app.get("/api/icon/{name}.png")
async def icon_png(name: str, size: int = 48):
    """Any Material Design Icon as a PNG, for the web UI."""
    from PIL import Image, ImageDraw

    from .canvas import _mdi_font, _mdi_map

    cp = _mdi_map().get(name) or _mdi_map()["help-circle-outline"]
    size = max(12, min(256, size))
    im = Image.new("LA", (size, size), (0, 0))
    ImageDraw.Draw(im).text((size / 2, size / 2), chr(cp), font=_mdi_font(size), anchor="mm", fill=(40, 255))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "max-age=604800"})


# ---------------------------------------------------------------------- previews
@app.post("/api/preview.png")
async def preview_draft(request: Request, page: int = 0, mode: str = "logical", scale: float = 1.0):
    """Render a dashboard from YAML that may not be saved (editor and templates)."""
    text = (await request.body()).decode("utf-8")
    try:
        d = yaml.safe_load(text) or {}
        if not isinstance(d, dict):
            raise ConfigError("top level must be a mapping")
        validate_dashboard(d, cfg.settings)
    except (ConfigError, yaml.YAMLError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return await _preview(d, page, mode, scale)


@app.get("/api/preview/{did}.png")
async def preview_saved(did: str, page: int = 0, mode: str = "logical", scale: float = 1.0):
    d = cfg.get_dashboard(did)
    if not d:
        raise HTTPException(404, "no such dashboard")
    return await _preview(d, page, mode, scale)


async def _preview(d: dict, page: int, mode: str, scale: float):
    logical, panel, norm, n, _ = await render.render(cfg, http, state, d, page, preview=True)
    img = panel if mode == "device" else logical
    img = img.convert("L")
    if scale < 1:
        img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png",
                    headers={"X-Page": str(norm), "X-Page-Count": str(n or 0), "Cache-Control": "no-store",
                             "X-Side-Buttons": ",".join((DEFAULT_SIDE | (d.get("side_buttons") or {})).values()),
                             "X-Side-Help": quote(" · ".join(dict.fromkeys(
                                 w.side_buttons for w in (plugins.REGISTRY.get(x.get("type")) for x in d.get("widgets") or [])
                                 if w is not None and getattr(w, "side_buttons", "")))),
                             "X-Boxes": ";".join(f"{w.get('type')},{x},{y},{bw},{bh}"
                                                 for w, (x, y, bw, bh) in render.layout(d))})


# ---------------------------------------------------------------------- logs, about, plugins
@app.get("/api/logs", response_class=PlainTextResponse)
async def logs(lines: int = 300, level: str = ""):
    out = LOG_RING.lines
    if level:
        out = [x for x in out if f" {level.upper()} " in x]
    return "\n".join(out[-max(1, min(lines, 800)):])


@app.get("/api/about")
async def about():
    import platform

    return {"version": VERSION, "python": platform.python_version(), "repo": cfg.device.get("firmware_repo"),
            "config_dir": str(CONFIG_DIR), "widgets": len(plugins.REGISTRY), "dashboards": len(cfg.dashboards),
            "firmware_offered": (firmware.local_info() or {}).get("version"),
            "device_firmware": state("device").get("fw")}


@app.get("/api/plugins")
async def list_plugins():
    plugins.sync_plugins_cached(0)
    out = []
    for p in sorted(PLUGIN_DIR.glob("*.py")):
        if p.name.startswith("_"):
            continue
        out.append({"file": p.name, "widgets": [n for n, o in plugins._ORIGIN.items() if o == str(p)],
                    "sources": [k for k, v in sources.SOURCES.items() if v.get("_file") == str(p)],
                    "error": plugins.PLUGIN_ERRORS.get(str(p))})
    return out


@app.post("/api/plugins")
async def upload_plugin(file: UploadFile = File(...), source: str = ""):
    """A widget plugin (.py) from the browser. With ?source=<your source>, its widgets
    are added to that source."""
    name = Path(file.filename or "").name
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,60}\.py", name):
        raise HTTPException(400, "a plugin is a .py file named with letters, digits, - and _")
    data = await file.read()
    try:
        compile(data, name, "exec")
    except SyntaxError as e:
        raise HTTPException(400, f"{name} line {e.lineno}: {e.msg}")
    dest = PLUGIN_DIR / name
    dest.write_bytes(data)
    plugins.sync_plugins(PLUGIN_DIR)
    widgets_ = [n for n, o in plugins._ORIGIN.items() if o == str(dest)]
    err = plugins.PLUGIN_ERRORS.get(str(dest))
    if source and not err and widgets_:
        st = copy.deepcopy(cfg.settings)
        c = (st.get("custom_sources") or {}).get(source)
        if c is not None:
            c["widgets"] = list(dict.fromkeys((c.get("widgets") or []) + widgets_))
            cfg.save_settings(st)
    log.info("plugin %s uploaded: widgets %s", name, ", ".join(widgets_) or "none")
    return {"ok": not err, "file": name, "widgets": widgets_, "error": err}


@app.delete("/api/plugins/{name}")
async def delete_plugin(name: str):
    p = PLUGIN_DIR / Path(name).name
    if p.suffix != ".py" or not p.exists():
        raise HTTPException(404, "no such plugin")
    _backup_plugin(p)
    p.unlink()
    plugins.sync_plugins(PLUGIN_DIR)
    return {"ok": True}


def _backup_plugin(p: Path) -> None:
    from .config import BACKUP_DIR

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    (BACKUP_DIR / f"{p.stem}-{time.strftime('%Y%m%d-%H%M%S')}.py").write_bytes(p.read_bytes())


# ---------------------------------------------------------------------- widgets & secrets
@app.get("/api/widgets")
async def widgets():
    plugins.sync_plugins_cached()
    return {"widgets": plugins.describe(), "errors": plugins.PLUGIN_ERRORS}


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
    return {"ok": True}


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
@app.get("/api/art/collections")
async def art_collections():
    return {"collections": cfg.collections, "files": artlib.folder_files()}


@app.put("/api/art/collections")
async def put_art_collections(request: Request):
    body = await request.json()
    cfg.save_collections(body.get("collections", body))
    return {"ok": True}


@app.get("/api/art/search")
async def art_search(q: str, source: str = "aic", fresh: bool = False):
    """Searches are kept on the server (a week, the last 40), so going back to a source or
    repeating a search doesn't ask the museum again."""
    st = state("art_searches")
    key = f"{source}|{q.strip().lower()}"
    hist = st.setdefault("queries", {})
    hit = hist.get(key)
    if hit and not fresh and time.time() - hit["at"] < 7 * 86400:
        results = hit["results"]
    else:
        try:
            results = await artlib.search(http, source, q)
        except artlib.HostPaused as e:
            return JSONResponse({"error": str(e)}, status_code=503)
        except Exception as e:
            return JSONResponse({"error": f"{source} search failed: {e}"}, status_code=502)
        hist[key] = {"q": q.strip(), "results": results, "at": time.time()}
        for k in sorted(hist, key=lambda k: hist[k]["at"])[:-40]:
            hist.pop(k)
    st.setdefault("last", {})[source] = key
    st.save()
    return {"q": q.strip(), "results": results}


@app.get("/api/art/last")
async def art_last(source: str):
    """The last search made on a source, from the server's cache (nothing is fetched)."""
    st = state("art_searches")
    hit = (st.get("queries") or {}).get((st.get("last") or {}).get(source, ""))
    return {"q": hit["q"], "results": hit["results"]} if hit else {"q": "", "results": None}


@app.get("/api/art/thumb")
async def art_thumb(url: str):
    if urlparse(url).scheme != "https" or urlparse(url).hostname not in artlib.IMAGE_HOSTS:
        raise HTTPException(400, "not a museum image URL")
    data = await artlib.fetch_image(http, url)
    return Response(artlib.thumbnail(data), media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@app.get("/api/art/source.jpg")
async def art_source(ref: str):
    """The original picture for an item (for the crop editor), as JPEG."""
    meta, raw = await artlib.resolve_image(http, ref)
    return Response(artlib.as_jpeg(raw, 1200), media_type="image/jpeg",
                    headers={"Cache-Control": "max-age=3600", "X-Art-Meta": quote(str(meta.get("title") or ""))})


@app.post("/api/art/render.png")
async def art_render(request: Request, w: int = 776, h: int = 436, scale: float = 1.0):
    """How one collection item will look on the X4, at the art widget's size."""
    body = await request.json()
    item = body.get("item", body)
    levels = render.tone_levels(cfg, {})
    meta, raw = await artlib.resolve_image(http, item["ref"])
    img = artlib.render_item(raw, meta, item, int(w), int(h), levels, caption=body.get("caption", True))
    if scale < 1:
        img = img.resize((int(img.width * scale), int(img.height * scale)))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})


@app.post("/api/art/upload")
async def art_upload(file: UploadFile = File(...)):
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(file.filename or "image").name)[:80]
    data = await file.read()
    artlib.check_image(data)
    dest = ART_DIR / "uploads" / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return {"ok": True, "ref": f"file:uploads/{name}"}
