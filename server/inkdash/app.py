"""inkdash server: web UI + device API."""
from __future__ import annotations

import asyncio
import base64
import copy
import io
import logging
import os
import re
import secrets as pysecrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx
import yaml
from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse

from . import art as artlib
from . import firmware, plugins, render, schedule, sources, sync
from .config import (ART_DIR, CONFIG_DIR, DASH_DIR, ENV_SECRETS, FIRMWARE_DIR, SLOTS, Config, ConfigError,
                     dump_yaml, slugify, validate_dashboard)
from .store import Http, State
from .widgets import readwise as rw

VERSION = "1.9.3"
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


async def _background():
    last_fw_check = 0.0
    last_sig = None
    while True:
        try:
            cfg.reload()
            await render.warm(cfg, http, state)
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
        hist.append([int(time.time()), dev["battery"]])
        del hist[:-1000]
    dev.save()


@app.get("/api/device/firmware")
async def device_firmware():
    f = FIRMWARE_DIR / "firmware.bin"
    if not f.exists():
        raise HTTPException(404, "no firmware offered")
    return FileResponse(f, media_type="application/octet-stream")


def _hide_from_device(keys: list[str], manifest: dict) -> int:
    """Highlights hidden with a side button on the X4 (it sends their frame keys)."""
    st = state("highlights")
    hid = st.setdefault("hidden", {})
    n = 0
    for d in manifest.get("dashboards") or []:
        for key, hl_id in zip((d or {}).get("keys") or [], (d or {}).get("ids") or []):
            if key in keys and hl_id and hl_id not in hid:
                hid[hl_id] = {"at": time.time(), "from": "X4", "dashboard": d["id"]}
                n += 1
    if n:
        st.save()
        sync.mark_dirty()
        render.CACHE.entries.clear()
        log.info("hid %d highlight%s from the X4", n, "s" if n != 1 else "")
    return n


async def _review_done() -> None:
    """Every Daily Review highlight was looked at on the X4: mark the review done in Readwise."""
    st = state("highlights")
    today = _now().date().isoformat()
    if st.get("review_done") == today:
        return
    token = cfg.secret("readwise_token")
    if not token:
        return
    try:
        await http.json("https://readwise.io/api/v2/review/complete/", method="POST",
                        headers={"Authorization": f"Token {token}"})
        st["review_done"] = today
        st.save()
        log.info("Daily Review marked done in Readwise (finished on the X4)")
    except Exception as e:
        log.warning("couldn't mark the Daily Review done in Readwise: %s", e)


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
        return PlainTextResponse(f"building={p['done']}/{p['total']}\n", status_code=503,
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
             "orientation": cfg.orientation, "ui": state("server").get("ui_url", ""),
             "firmware": (fw or {}).get("version", "")}
    return _manifest_text(manifest, extra, plan_lines(now, manifest))


def _note_picks(picks: str, manifest: dict) -> None:
    """Where each dashboard was left on the X4, by frame key: a dashboard the timeline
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
            lines.append(f"s {d['n']}")  # stays where it's left on the X4 until the timeline moves it on
        lines += [f"v {d['n']} {k} {t} {key}" for k, t, key in d.get("variants") or []]
    return "\n".join(lines + plan) + "\n"


def plan_lines(now: datetime, manifest: dict) -> list[str]:
    """What the timeline shows until the plan runs out: `w epoch n` (from then on the X4
    shows dashboard n, -1: leave the screen as it is) and `c n epoch item` (dashboard n's
    current item from then on: what a front button shows, and what the timeline shows).
    A dashboard the timeline doesn't move on keeps the item it was left at on the X4."""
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


@app.post("/api/device/settings")
async def device_settings_set(request: Request):
    """Settings changed in the X4's own menu: orientation (form or query)."""
    q = dict(request.query_params)
    try:
        q |= dict(await request.form())
    except Exception:
        pass
    st = copy.deepcopy(cfg.settings)
    d = st["device"]
    if q.get("orientation") in ("landscape", "landscape_flipped", "portrait", "portrait_flipped"):
        d["orientation"] = q["orientation"]
    cfg.save_settings(st)
    render.CACHE.entries.clear()
    return await device_settings_get()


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
    return PlainTextResponse("ok\n")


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
    now = _now()
    dev = dict(state("device"))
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
                        "manual": manual, "manual_until": dev.get("manual_until"), "timeline": bool(tr)},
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
            "side": list(lead.side) if lead is not None and lead.side else [],
            "rotates": lead.rotates if lead is not None else None,
            "template_name": (tpl or {}).get("name"),
            "variables": d.get("_variables") or {}, "variable_specs": (tpl or {}).get("variables") or {},
            "sources": sources.dashboard_sources(d),
            "mtime": raw.get("_mtime", 0),
            "orientation": d.get("orientation", cfg.orientation),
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


@app.get("/api/timeline/preview")
async def timeline_preview(day: str = ""):
    """What the timeline shows through one day, turn by turn (for the Schedule editor)."""
    now = _now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    out, last = [], None
    for t in [start] + schedule.changes(cfg, start, start + timedelta(days=1) - timedelta(seconds=1)):
        tr = schedule.turn_at(cfg, t)
        cur = (tr.dashboard, tr.block) if tr else None
        if cur != last or tr:
            out.append({"at": t.strftime("%H:%M"), "dashboard": tr.dashboard if tr else None,
                        "block": tr.block if tr else None})
            last = cur
    return {"turns": out, "syncs": cfg.device.get("sync_times") or []}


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
    """Change a dashboard's name, description or template variables without the YAML editor."""
    body = await request.json()
    d = yaml.safe_load(cfg.dashboard_text(did)) or {}
    for k in ("name", "description", "variables"):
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
    return [{k: t[k] for k in ("id", "source", "name", "description", "variables")} | {"dashboards": used.get(t["id"], [])}
            for t in sources.templates().values()]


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
    used: dict[str, list] = {}
    for did, d in cfg.dashboards.items():
        if d.get("_template"):
            used.setdefault(d["_template"], []).append(did)
    tpls = [t for t in sources.templates().values() if t["source"] == s["id"]]
    return {
        "id": s["id"], "name": s["name"], "icon": s["icon"], "description": s["description"], "panel": s.get("panel"),
        "fields": [f | {"value": sources.get_path(cfg.settings, f["key"])} for f in s["fields"]],
        "secrets": secrets_,
        "widgets": [w for w in plugins.describe() if w["name"] in s["widgets"]],
        "templates": [{"id": t["id"], "name": t["name"], "description": t["description"],
                       "variables": t["variables"], "dashboards": used.get(t["id"], [])} for t in tpls],
    }


@app.get("/api/sources")
async def list_sources():
    core = [w for w in plugins.describe() if w["name"] in sources.CORE_WIDGETS]
    return {"sources": [_source_view(s) for s in sources.all_sources()], "core_widgets": core}


@app.put("/api/sources/{sid}")
async def put_source(sid: str, request: Request):
    s = sources.SOURCES.get(sid)
    if not s:
        raise HTTPException(404, "no such data source")
    body = await request.json()
    settings = copy.deepcopy(cfg.settings)
    allowed = {f["key"]: f for f in s["fields"]}
    for k, v in (body.get("fields") or {}).items():
        if k in allowed:
            if allowed[k].get("type") == "number" and v not in (None, ""):
                v = float(v)
            sources.set_path(settings, k, v)
    cfg.save_settings(settings)
    allowed_secrets = {x["name"] for x in s["secrets"]}
    upd = {k: (str(v) if v is not None else None) for k, v in (body.get("secrets") or {}).items()
           if k in allowed_secrets}
    if upd:
        cfg.save_secrets(upd)
    render.CACHE.entries.clear()
    return {"ok": True}


# ---------------------------------------------------------------------- highlights
@app.get("/api/highlights")
async def highlights(dashboard: str = "", source: str = "", categories: str = "", max_words: int = -1,
                     min_words: int = -1):
    """The highlights a Readwise highlights dashboard goes through, in its order, with the
    hidden ones marked, and those its quality filter leaves out (with why): for the grid.
    Query values override the dashboard's settings (so the grid follows the form before it
    is saved)."""
    opts: dict = {"source": "favorites", "categories": [], "max_words": 0, "min_words": 0}
    d = cfg.get_dashboard(dashboard) if dashboard else None
    for w in (d or {}).get("widgets") or []:
        if w.get("type") == "readwise_highlight":
            opts |= w.get("options") or {}
            break
    if source:
        opts["source"] = source
    if categories or source:
        opts["categories"] = [c for c in categories.split(",") if c]
    if max_words >= 0:
        opts["max_words"] = max_words
    if min_words >= 0:
        opts["min_words"] = min_words
    ctx = render.make_context(cfg, http, state, 0, d or {})
    src, items = await rw.highlight_pool(ctx, opts, include_hidden=True, include_left_out=True)
    hid = rw.hidden(state)
    kept = [h for h in items if not h["left_out"]]
    shown = [h for h in kept if not h["hidden"]][:rw.MAX_POOL]
    return {"source": src, "count": len(shown), "hidden_here": sum(h["hidden"] for h in kept),
            "left_out": len(items) - len(kept), "hidden_total": len(hid),
            "items": [{"id": h.get("id"), "text": h["text"], "title": h.get("title"), "author": h.get("author"),
                       "category": h.get("category"), "words": rw.words(h["text"]), "hidden": h["hidden"],
                       "left_out": h["left_out"]} for h in items]}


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
        if d.get("template"):
            d = sources.resolve_dashboard(d, cfg.settings)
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
    lead = _lead(d)
    return Response(buf.getvalue(), media_type="image/png",
                    headers={"X-Page": str(norm), "X-Page-Count": str(n or 0), "Cache-Control": "no-store",
                             "X-Side": ",".join(lead.side) if lead is not None and lead.side else "",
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
    artlib.prune_saved(cfg.collections)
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
