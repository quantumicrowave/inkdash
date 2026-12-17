"""inkdash server: web UI + device API."""
from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import io
import logging
import os
import re
import secrets as pysecrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

import yaml
from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse

from . import plugins, render
from .config import FIRMWARE_DIR, SLOTS, Config, ConfigError, validate
from .store import Http, State

VERSION = "1.0.0"
log = logging.getLogger("inkdash")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")

cfg: Config
http: Http
state: State
WEB = Path(__file__).parent / "web"
UI_PASSWORD = os.environ.get("INKDASH_UI_PASSWORD", "")


async def _background():
    while True:
        try:
            cfg.reload()
            plugins.sync_plugins_cached(0)
            await render.warm(cfg, http, state)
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
    log.info("inkdash %s ready; %d widgets", VERSION, len(plugins.REGISTRY))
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
    elif UI_PASSWORD and path != "/healthz":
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


@app.get("/healthz")
async def healthz():
    return {"ok": True}


# ---------------------------------------------------------------------- device API
def _parse_hhmm(s: str) -> int:
    h, m = s.strip().split(":")
    return int(h) * 60 + int(m)


def _quiet_until(now: datetime, spec: str | None) -> datetime | None:
    """If now is inside quiet hours "HH:MM-HH:MM", return when they end."""
    if not spec:
        return None
    try:
        a, b = (_parse_hhmm(p) for p in spec.split("-"))
    except Exception:
        return None
    m = now.hour * 60 + now.minute
    inside = (a <= m < b) if a < b else (m >= a or m < b)
    if not inside:
        return None
    end = now.replace(hour=b // 60, minute=b % 60, second=0, microsecond=0)
    if end <= now:
        end += timedelta(days=1)
    return end


def _next_wake(now: datetime, minutes: int, quiet: str | None) -> int:
    """Seconds to sleep: next multiple of `minutes` past midnight (+20 s so the
    background refresh has run), pushed past quiet hours."""
    minutes = max(1, int(minutes))
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elapsed = (now - midnight).total_seconds()
    nxt = midnight + timedelta(seconds=(elapsed // (minutes * 60) + 1) * minutes * 60 + 20)
    q = _quiet_until(nxt, quiet)
    if q:
        nxt = q + timedelta(seconds=20)
    return max(60, int((nxt - now).total_seconds()))


def firmware_info() -> dict | None:
    bin_ = FIRMWARE_DIR / "firmware.bin"
    ver = FIRMWARE_DIR / "version.txt"
    if bin_.exists() and ver.exists():
        return {"version": ver.read_text().strip(), "size": bin_.stat().st_size,
                "uploaded": datetime.fromtimestamp(bin_.stat().st_mtime).isoformat(timespec="seconds")}
    return None


def _record_telemetry(request: Request, q: dict, slot: int, page: int, ctx_now: datetime):
    dev = state("device")
    for k in ("bat", "mv", "rssi"):
        if q.get(k, "").lstrip("-").isdigit():
            dev[{"bat": "battery"}.get(k, k)] = int(q[k])
    dev.update({"fw": q.get("fw", "?"), "wake": q.get("wake", "?"), "slot": slot, "page": page,
                "ip": request.client.host if request.client else "?", "last_seen": time.time(),
                "last_seen_local": ctx_now.strftime("%a %H:%M")})
    hist = dev.setdefault("battery_history", [])
    if "battery" in dev and (not hist or time.time() - hist[-1][0] > 600):
        hist.append([int(time.time()), dev["battery"]])
        del hist[:-1000]
    dev.save()


@app.get("/api/device/frame")
async def device_frame(request: Request, slot: int = 0, page: int = 0, wake: str = "timer", fmt: str = "bw"):
    cfg.reload()
    dashes = cfg.slot_dashboards()
    if not dashes:
        raise HTTPException(503, "no dashboards configured")
    slot = max(0, min(slot, len(dashes) - 1))
    dash = dashes[slot]
    dev_cfg = cfg.device
    ctx_now = render.make_context(cfg, http, state).now
    _record_telemetry(request, dict(request.query_params), slot, page, ctx_now)

    minutes = int(dash.get("refresh_minutes") or dev_cfg.get("refresh_minutes", 30))
    quiet = dev_cfg.get("quiet_hours")
    skip_render = False

    if wake == "timer":
        if _quiet_until(ctx_now, quiet):
            skip_render = True
        pres = dev_cfg.get("presence") or {}
        if pres.get("entity"):
            try:
                from .widgets.home_assistant import entity_state

                ctx = render.make_context(cfg, http, state)
                s = await entity_state(ctx, pres["entity"])
                if s in (pres.get("away_states") or ["off", "not_home", "away", "clear"]):
                    minutes = int(pres.get("away_refresh_minutes", 120))
                    skip_render = bool(pres.get("skip_refresh_when_away", True))
            except Exception as e:
                log.warning("presence check failed: %s", e)

    headers = {
        "X-Sleep": str(_next_wake(ctx_now, minutes, quiet)),
        "X-Slot-Count": str(min(SLOTS, len(dashes))),
        "Cache-Control": "no-store",
        "X-Orientation": cfg.orientation,
    }
    fw = firmware_info()
    if fw:
        headers["X-Firmware"] = fw["version"]
    if dash.get("refresh") in ("full", "half", "fast"):
        headers["X-Refresh"] = dash["refresh"]

    inm = request.headers.get("if-none-match")
    if skip_render and inm:
        headers["X-Page"] = str(page)
        return Response(status_code=304, headers=headers)

    # 4-gray frames only for firmware that says it can show them (fmt=gray4)
    _, panel, norm_page, _, levels = await render.render(cfg, http, state, dash, page, allow_gray=fmt == "gray4")
    data = render.pack(panel, levels)
    headers["X-Format"] = "gray4" if levels else "bw"
    etag = hashlib.sha1(data).hexdigest()[:20]
    headers |= {"ETag": etag, "X-Page": str(norm_page)}
    if inm and inm.strip('"') == etag:
        return Response(status_code=304, headers=headers)
    return Response(content=data, media_type="application/octet-stream", headers=headers)


@app.get("/api/device/firmware")
async def device_firmware():
    f = FIRMWARE_DIR / "firmware.bin"
    if not f.exists():
        raise HTTPException(404, "no firmware uploaded")
    return FileResponse(f, media_type="application/octet-stream")


@app.post("/api/ingest/reading")
async def ingest_reading(request: Request):
    """Push words read from anywhere (a Boox/KOReader script, an HA automation):
    {"words": 1200, "date": "2026-12-16", "mode": "add"|"set"}"""
    body = await request.json()
    from .widgets.readwise import add_words

    day = body.get("date") or render.make_context(cfg, http, state).now.date().isoformat()
    add_words(state, day, int(body["words"]), body.get("mode", "add"))
    return {"ok": True, "date": day, "total": state("reading")["days"][day]}


# ---------------------------------------------------------------------- web UI API
@app.get("/", response_class=HTMLResponse)
async def index():
    return (WEB / "index.html").read_text(encoding="utf-8")


@app.get("/api/status")
async def status():
    cfg.reload()
    plugins.sync_plugins_cached()
    dev = dict(state("device"))
    return {
        "version": VERSION,
        "config_error": cfg.error,
        "plugin_errors": plugins.PLUGIN_ERRORS,
        "device": dev,
        "dashboards": [{"name": d.get("name", f"#{i + 1}"), "orientation": d.get("orientation", "landscape"),
                        "slot": next((s + 1 for s, sd in enumerate(cfg.slot_dashboards()) if sd is d), None)}
                       for i, d in enumerate(cfg.dashboards)],
        "firmware": firmware_info(),
        "timezone": cfg.timezone,
        "orientation": cfg.orientation,
    }


@app.get("/api/config", response_class=PlainTextResponse)
async def get_config():
    return cfg.raw_text()


@app.put("/api/config")
async def put_config(request: Request):
    text = (await request.body()).decode("utf-8")
    try:
        cfg.save_text(text)
    except (ConfigError, yaml.YAMLError) as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return {"ok": True}


def _parse_draft(text: str) -> dict:
    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        raise ConfigError("top level must be a mapping")
    validate(data)
    return data


@app.post("/api/preview.png")
async def preview_draft(request: Request, dash: int = 0, page: int = 0, mode: str = "logical"):
    """Render a dashboard from an unsaved YAML draft (the editor's live preview)."""
    text = (await request.body()).decode("utf-8")
    try:
        data = _parse_draft(text) if text.strip() else cfg.data
    except (ConfigError, yaml.YAMLError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return await _preview(data, dash, page, mode)


@app.get("/api/preview.png")
async def preview_saved(dash: int = 0, page: int = 0, mode: str = "logical"):
    return await _preview(cfg.data, dash, page, mode)


async def _preview(data: dict, dash_i: int, page: int, mode: str):
    dashes = data.get("dashboards") or []
    if not dashes:
        raise HTTPException(404, "no dashboards")
    d = dashes[max(0, min(dash_i, len(dashes) - 1))]
    # draft settings (location, units...) apply to the preview too
    draft = copy.copy(cfg)
    draft.data = data
    logical, panel, norm, n, _ = await render.render(draft, http, state, d, page, preview=True)
    img = panel if mode == "device" else logical  # exactly the panel's tones
    buf = io.BytesIO()
    img.convert("L").save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png",
                    headers={"X-Page": str(norm), "X-Page-Count": str(n or 0), "Cache-Control": "no-store",
                             "X-Boxes": _boxes_header(d)})


def _boxes_header(d: dict) -> str:
    return ";".join(f"{w.get('type')},{x},{y},{bw},{bh}" for w, (x, y, bw, bh) in render.layout(d))


@app.post("/api/refresh-data")
async def refresh_data():
    render.CACHE.entries.clear()
    http._cache.clear()
    asyncio.create_task(render.warm(cfg, http, state))
    return {"ok": True}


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


@app.post("/api/firmware")
async def upload_firmware(file: UploadFile = File(...)):
    data = await file.read()
    if len(data) < 100_000 or data[0] != 0xE9:
        raise HTTPException(400, "that is not an ESP32 application image (firmware.bin)")
    m = re.search(rb"INKDASH_FW_VERSION=([^;\x00]{1,31});", data)
    if not m:
        raise HTTPException(400, "no inkdash version marker found; build it from the inkdash firmware folder")
    version = m.group(1).decode()
    FIRMWARE_DIR.mkdir(parents=True, exist_ok=True)
    (FIRMWARE_DIR / "firmware.bin").write_bytes(data)
    (FIRMWARE_DIR / "version.txt").write_text(version)
    return {"ok": True, "version": version, "size": len(data)}


@app.delete("/api/firmware")
async def delete_firmware():
    for f in ("firmware.bin", "version.txt"):
        (FIRMWARE_DIR / f).unlink(missing_ok=True)
    return {"ok": True}


ART_THUMB_HOSTS = ("www.artic.edu", "images.metmuseum.org")


@app.get("/api/art/thumb")
async def art_thumb(url: str):
    """Museum CDNs refuse cross-origin embedding, so the art finder's thumbnails
    are fetched here. Only museum image hosts are allowed (no open proxy)."""
    from urllib.parse import urlparse

    if urlparse(url).scheme != "https" or urlparse(url).hostname not in ART_THUMB_HOSTS:
        raise HTTPException(400, "not a museum image URL")
    data = await http.bytes(url, ttl=86400)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@app.get("/api/art/search")
async def art_search(q: str, source: str = "aic"):
    """Helper for building an art collection in the web UI."""
    from .widgets.art import AIC, AIC_HEADERS, MET

    out = []
    if source == "aic":
        r = await http.json(f"{AIC}/artworks/search", params={
            "q": q, "query[term][is_public_domain]": "true", "limit": 40,
            "fields": "id,title,artist_title,date_display,image_id"}, headers=AIC_HEADERS, ttl=3600)
        for d in r.get("data", []):
            if d.get("image_id"):
                out.append({"ref": f"aic:{d['id']}", "title": d.get("title"), "artist": d.get("artist_title"),
                            "date": d.get("date_display"),
                            "thumb": f"https://www.artic.edu/iiif/2/{d['image_id']}/full/200,/0/default.jpg"})
    else:
        r = await http.json(f"{MET}/search", params={"q": q, "hasImages": "true"}, ttl=3600)
        ids = (r.get("objectIDs") or [])[:24]

        async def one(i):
            try:
                d = await http.json(f"{MET}/objects/{i}", ttl=86400)
                if d.get("isPublicDomain") and d.get("primaryImageSmall"):
                    return {"ref": f"met:{i}", "title": d.get("title"), "artist": d.get("artistDisplayName"),
                            "date": d.get("objectDate"), "thumb": d.get("primaryImageSmall")}
            except Exception:
                return None

        out = [x for x in await asyncio.gather(*[one(i) for i in ids]) if x]
    return {"results": out}
