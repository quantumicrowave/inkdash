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
from . import firmware, plugins, render, sources
from .config import (ART_DIR, DASH_DIR, DAYS, DEFAULT_SIDE, ENV_SECRETS, FIRMWARE_DIR, SLOTS, Config, ConfigError,
                     dump_yaml,
                     validate_dashboard)
from .store import Http, State

VERSION = "1.3.0"
log = logging.getLogger("inkdash")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")

cfg: Config
http: Http
state: State
WEB = Path(__file__).parent / "web"
UI_PASSWORD = os.environ.get("INKDASH_UI_PASSWORD", "")


async def _background():
    last_fw_check = 0.0
    while True:
        try:
            cfg.reload()
            plugins.sync_plugins_cached(0)
            await render.warm(cfg, http, state)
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
    if path.startswith("/api/device/") or path.startswith("/api/ingest/"):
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
        if DAYS[day.weekday()] in days and _in_range(now, a, b) and r.get("dashboard") in cfg.dashboards:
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
            nav[did] = {"previous": cur - 1, "next": cur + 1, "random": random.randint(1, 10 ** 6),
                        "first": 0}.get(action, cur)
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

    _, panel, _, _, levels = await render.render(cfg, http, state, dash, page, allow_gray=fmt == "gray4")
    data = render.pack(panel, levels)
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


@app.post("/api/ingest/reading")
async def ingest_reading(request: Request):
    """{"words": 1200, "date": "2026-12-16", "mode": "add"|"set"}"""
    body = await request.json()
    from .widgets.readwise import add_words

    day = body.get("date") or render.make_context(cfg, http, state).now.date().isoformat()
    add_words(state, day, int(body["words"]), body.get("mode", "add"))
    return {"ok": True, "date": day, "total": state("reading")["days"][day]}


# ---------------------------------------------------------------------- UI: general
@app.get("/", response_class=HTMLResponse)
async def index():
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
        "dashboards": [{"id": k, "name": v.get("name", k), "description": v.get("description", ""),
                        "orientation": v.get("orientation", cfg.orientation),
                        "side_buttons": DEFAULT_SIDE | (v.get("side_buttons") or {}),
                        "colors": int(v.get("colors") or cfg.device.get("colors", 4)),
                        "refresh_minutes": v.get("refresh_minutes"),
                        "widgets": [w.get("type") for w in v.get("widgets") or []]}
                       for k, v in sorted(cfg.dashboards.items())],
        "now_showing": {"dashboard": dev.get("dashboard"), "manual": manual,
                        "manual_until": dev.get("manual_until"), "scheduled": scheduled_dashboard(now)},
        "firmware": firmware.local_info(),
        "orientation": cfg.orientation,
    }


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
async def get_dashboard(did: str):
    try:
        return cfg.dashboard_text(did)
    except KeyError:
        raise HTTPException(404, "no such dashboard")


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
    for k in ("name", "description", "side_buttons", "colors", "refresh_minutes", "refresh", "orientation"):
        if k in body:
            if body[k] in (None, ""):
                d.pop(k, None)
            else:
                d[k] = body[k]
    cfg.save_dashboard(did, dump_yaml(d))
    return {"ok": True}


@app.get("/api/templates/{tid}", response_class=PlainTextResponse)
async def template(tid: str):
    text = sources.template_text(tid)
    if text is None:
        raise HTTPException(404, "no such template")
    return text


# ---------------------------------------------------------------------- data sources
def _source_view(s: dict) -> dict:
    secret_names = {x["name"] for x in s["secrets"]}
    secrets_ = []
    for x in s["secrets"]:
        is_secret = x.get("secret", True)
        val = cfg.secret(x["name"])
        env = os.environ.get(ENV_SECRETS.get(x["name"]) or f"INKDASH_{x['name'].upper()}")
        secrets_.append({"name": x["name"], "label": x.get("label", x["name"]), "help": x.get("help", ""),
                         "secret": is_secret, "set": bool(val), "value": "" if is_secret else val,
                         "from_env": bool(env)})
    if s.get("custom_secrets"):
        known = {n for src in sources.SOURCES.values() for n in (y["name"] for y in src["secrets"])}
        for n in cfg.secrets:
            if n not in known and n != "device_token" and n not in secret_names:
                secrets_.append({"name": n, "label": n, "help": f'ctx.secret("{n}")', "secret": True,
                                 "set": bool(cfg.secret(n)), "value": "", "from_env": False, "custom": True})
    widgets_ = [w for w in plugins.describe() if w["name"] in s["widgets"]]
    tpls = []
    for tid in s["templates"]:
        text = sources.template_text(tid) or ""
        try:
            meta = yaml.safe_load(text) or {}
        except yaml.YAMLError:
            meta = {}
        tpls.append({"id": tid, "name": meta.get("name", tid), "description": meta.get("description", "")})
    return {
        "id": s["id"], "name": s["name"], "icon": s["icon"], "description": s["description"], "origin": s["origin"],
        "enabled": sources.enabled(cfg.settings, s["id"]), "custom_secrets": s.get("custom_secrets", False),
        "fields": [f | {"value": sources.get_path(cfg.settings, f["key"])} for f in s["fields"]],
        "secrets": secrets_, "widgets": widgets_, "templates": tpls,
    }


@app.get("/api/sources")
async def list_sources():
    plugins.sync_plugins_cached()
    return [_source_view(s) for s in sources.ordered()]


@app.put("/api/sources/{sid}")
async def put_source(sid: str, request: Request):
    s = sources.SOURCES.get(sid)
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
    cfg.save_settings(settings)
    sec = body.get("secrets") or {}
    allowed_secrets = {x["name"] for x in s["secrets"]}
    upd = {k: (str(v) if v is not None else None) for k, v in sec.items()
           if k in allowed_secrets or (s.get("custom_secrets") and re.fullmatch(r"[a-z0-9_]+", k) and k != "device_token")}
    if upd:
        cfg.save_secrets(upd)
    render.CACHE.entries.clear()
    return {"ok": True}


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
                             "X-Boxes": ";".join(f"{w.get('type')},{x},{y},{bw},{bh}"
                                                 for w, (x, y, bw, bh) in render.layout(d))})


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
async def art_search(q: str, source: str = "aic"):
    try:
        return {"results": await artlib.search(http, source, q)}
    except Exception as e:
        return JSONResponse({"error": f"{source} search failed: {e}"}, status_code=502)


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
