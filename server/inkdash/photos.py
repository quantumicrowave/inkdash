"""Immich: the connection, its albums, and photo lists (one or more albums played as one).

Photos are copied to the server (/config/data/immich, preview size) the first time they are
shown, so the X4's frames never wait on Immich; copies unused for a month are deleted.
"""
from __future__ import annotations

import asyncio
import random
import time
from datetime import date, datetime, timedelta

import httpx

from . import art as artlib
from .config import DATA_DIR, ON_THIS_DAY

STORE = DATA_DIR / "immich"
PAGE = 1000


def connection(cfg) -> tuple[str, dict]:
    url, key = (cfg.secret("immich_url") or "").strip().rstrip("/"), cfg.secret("immich_key")
    if not url or not key:
        raise ValueError("connect Immich first: its address and an API key, on the Connections tab")
    if not url.startswith(("http://", "https://")):
        url = "http://" + url
    if not url.endswith("/api"):
        url += "/api"
    return url, {"x-api-key": key, "Accept": "application/json"}


def explain(e: Exception, url: str) -> str:
    """What went wrong talking to Immich, in words."""
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        if code == 401:
            return "Immich refused the API key"
        if code == 403:
            return "the API key lacks a permission: give it album.read, asset.read and asset.view"
        if code == 404:
            return f"no Immich at {url}: check the address"
        return f"Immich answered HTTP {code}"
    if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
        return (f"can't reach {url.removesuffix('/api')}. From inside Docker use the Immich container's name on a "
                "network both containers share (immich_server in Immich's compose file), or the server's LAN "
                "address and port")
    if isinstance(e, httpx.TimeoutException):
        return "Immich took too long to answer"
    return str(e) or type(e).__name__


async def check(cfg, http) -> dict:
    """{ok, error}: whether the address answers and the key can read albums."""
    try:
        url, headers = connection(cfg)
    except ValueError as e:
        return {"ok": False, "error": str(e), "set": False}
    try:
        await http.json(f"{url}/server/ping", headers=headers)
        n = len(await http.json(f"{url}/albums", headers=headers) or [])
        return {"ok": True, "error": "", "set": True, "albums": n}
    except Exception as e:
        return {"ok": False, "error": explain(e, url), "set": True}


async def albums(cfg, http) -> list[dict]:
    url, headers = connection(cfg)
    try:
        own = await http.json(f"{url}/albums", headers=headers, ttl=120) or []
        shared = await http.json(f"{url}/albums", params={"shared": "true"}, headers=headers, ttl=120) or []
    except Exception as e:
        raise ValueError(explain(e, url))
    seen, out = set(), []
    for a in own + shared:
        if a.get("id") in seen:
            continue
        seen.add(a.get("id"))
        out.append({"id": a.get("id"), "name": a.get("albumName") or "Album", "count": a.get("assetCount", 0),
                    "cover": a.get("albumThumbnailAssetId")})
    return sorted(out, key=lambda a: a["name"].lower())


async def album_assets(cfg, http, album: str, ttl: float = 900) -> list[dict]:
    """An album's photos. Immich 3 lists them through the metadata search; older
    versions in the album itself."""
    url, headers = connection(cfg)
    out, page = [], 1
    try:
        while page:
            r = await http.json(f"{url}/search/metadata", method="POST", headers=headers, ttl=ttl,
                                body={"albumIds": [album], "type": "IMAGE", "withExif": True, "page": page, "size": PAGE})
            a = (r or {}).get("assets") or {}
            out += a.get("items") or []
            page = int(a["nextPage"]) if a.get("nextPage") and len(out) < 20000 else 0
        if out:
            return out
    except httpx.HTTPStatusError as e:
        if e.response.status_code not in (400, 404):
            raise ValueError(explain(e, url))
    except Exception as e:
        raise ValueError(explain(e, url))
    try:  # Immich before 3: the album carries its assets
        a = await http.json(f"{url}/albums/{album}", params={"withoutAssets": "false"}, headers=headers, ttl=ttl)
    except Exception as e:
        raise ValueError(explain(e, url))
    return [x for x in (a or {}).get("assets") or [] if x.get("type") == "IMAGE" and not x.get("isTrashed")]


def taken(x: dict) -> str:
    return (x.get("exifInfo") or {}).get("dateTimeOriginal") or x.get("localDateTime") or x.get("fileCreatedAt") or ""


_days: dict[str, tuple[float, list[dict]]] = {}  # on-this-day results, per day (a few hours): today's, and tomorrow's to send ahead


def forget() -> None:
    """Look today's photos up again (Refetch all data)."""
    _days.clear()


async def on_this_day(cfg, http, today: date, years: int = 30) -> list[dict]:
    """Photos from the whole library taken on this day in earlier years, newest year first.
    A day with none gets the ones from up to three days before or after it. Looked up once
    every few hours: 30 searches, a few at a time; a year that fails is skipped (and the
    result not kept, so it's asked again next time)."""
    url, headers = connection(cfg)
    hit = _days.get(today.isoformat())
    if hit and hit[0] > time.time():
        return hit[1]
    sem = asyncio.Semaphore(4)
    failed = []

    async def year(y, around):
        try:
            day = today.replace(year=y)
        except ValueError:  # 29 February
            return []
        async with sem:
            try:
                r = await http.json(f"{url}/search/metadata", method="POST", headers=headers,
                                    body={"takenAfter": f"{day - around}T00:00:00.000Z",
                                          "takenBefore": f"{day + around}T23:59:59.999Z",
                                          "type": "IMAGE", "withExif": True, "size": 200})
            except Exception as e:
                failed.append(explain(e, url))
                return []
        return ((r or {}).get("assets") or {}).get("items") or []

    out = []
    for days in (0, 3):
        found = await asyncio.gather(*(year(y, timedelta(days=days)) for y in range(today.year - 1, today.year - 1 - years, -1)))
        out = [x for f in found for x in f]
        if out or failed:
            break
    if failed and not out:
        raise ValueError(failed[0])
    if not failed:
        for d in [d for d, (until, _) in _days.items() if until < time.time()]:
            del _days[d]
        _days[today.isoformat()] = (time.time() + 6 * 3600, out)
    return out


async def list_assets(cfg, http, lst: dict, include_hidden: bool = False, today: date | None = None) -> list[dict]:
    """A photo list's photos in the order it plays them (hidden ones left out unless asked).
    On this day takes today's photos from earlier years, from the whole library."""
    seen, assets = set(), []
    if lst.get("source") == ON_THIS_DAY:
        found = await on_this_day(cfg, http, today or date.today())
        for x in found:
            if x.get("id") and x["id"] not in seen:
                seen.add(x["id"])
                assets.append(x)
        hidden = set(lst.get("hidden") or [])
        if include_hidden:
            return [x | {"_hidden": x["id"] in hidden} for x in assets]
        return [x for x in assets if x["id"] not in hidden]
    for album in lst.get("albums") or []:
        for x in await album_assets(cfg, http, album):
            if x.get("id") and x["id"] not in seen:
                seen.add(x["id"])
                assets.append(x)
    order = lst.get("order", "shuffle")
    if order == "newest":
        assets.sort(key=taken, reverse=True)
    elif order == "oldest":
        assets.sort(key=taken)
    else:
        assets.sort(key=lambda x: x["id"])
        random.Random(",".join(lst.get("albums") or [])).shuffle(assets)
    hidden = set(lst.get("hidden") or [])
    if include_hidden:
        return [x | {"_hidden": x["id"] in hidden} for x in assets]
    return [x for x in assets if x["id"] not in hidden]


DEFAULTS = {"fit": "contain", "caption": "auto", "dither": "floyd", "adjust": {"autocontrast": True}}
TUNING = ("crop", "rotate", "fit", "caption", "dither", "adjust", "title", "date")


def defaults(lst: dict) -> dict:
    """A list's settings for its photos (new ones too)."""
    return DEFAULTS | {k: v for k, v in (lst.get("defaults") or {}).items() if k in DEFAULTS}


def item_for(lst: dict, asset_id: str) -> dict:
    """How one photo is shown: the list's defaults, with what was changed for that photo."""
    own = (lst.get("photos") or {}).get(asset_id) or {}
    return defaults(lst) | {k: v for k, v in own.items() if k in TUNING}


def meta_for(lst: dict, asset: dict) -> dict:
    own = (lst.get("photos") or {}).get(asset.get("id")) or {}
    return label(asset) | {k: own[k] for k in ("title", "date") if own.get(k)}


progress = {"done": 0, "total": 0, "running": False, "failed": 0}


async def prefetch(cfg, http) -> None:
    """Every photo of every list copied to the server, so the X4's frames never wait on Immich."""
    if progress["running"]:
        return
    progress.update(done=0, total=0, running=True, failed=0)
    try:
        ids: list[str] = []
        plays_day = any(w.get("type") == "on_this_day" for d in cfg.dashboards.values() for w in d.get("widgets") or [])
        for lid, lst in (cfg.photo_lists or {}).items():
            if lid == ON_THIS_DAY and not plays_day:
                continue
            try:
                ids += [x["id"] for x in await list_assets(cfg, http, lst)]
            except ValueError:
                continue
        ids = list(dict.fromkeys(ids))
        progress["total"] = len(ids)
        for aid in ids:
            try:
                await picture(cfg, http, aid)
            except Exception:
                progress["failed"] += 1
            progress["done"] += 1
    finally:
        progress["running"] = False


def stored(asset_id: str) -> bool:
    return (STORE / f"{asset_id}.jpg").exists()


def label(asset: dict, today: date | None = None) -> dict:
    ex = asset.get("exifInfo") or {}
    where = ", ".join(x for x in (ex.get("city"), ex.get("country")) if x)
    try:
        when = datetime.fromisoformat(taken(asset).replace("Z", "+00:00")).strftime("%B %Y")
    except ValueError:
        when = ""
    return {"title": where or when or "", "artist": "", "date": when if where else "", "museum": ""}


async def picture(cfg, http, asset_id: str) -> bytes:
    """The photo at preview size, from the copy on the server (fetched once)."""
    STORE.mkdir(parents=True, exist_ok=True)
    p = STORE / f"{asset_id}.jpg"
    if p.exists():
        p.touch()
        return p.read_bytes()
    lock = _fetching.setdefault(asset_id, asyncio.Lock())
    async with lock, _downloads:  # each photo once, and a few at a time
        if p.exists():
            return p.read_bytes()
        url, headers = connection(cfg)
        try:
            raw = await http.bytes(f"{url}/assets/{asset_id}/thumbnail?size=preview",
                                   headers=headers | {"Accept": "*/*"}, ttl=0)
        except Exception as e:
            raise ValueError(explain(e, url))
        artlib.check_image(raw)
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(raw)
        tmp.replace(p)
    _fetching.pop(asset_id, None)
    prune()
    return raw


_pruned = [0.0]
_fetching: dict[str, asyncio.Lock] = {}
_downloads = asyncio.Semaphore(4)


def prune(days: int = 30) -> None:
    if time.time() - _pruned[0] < 86400:
        return
    _pruned[0] = time.time()
    cutoff = time.time() - days * 86400
    for p in STORE.glob("*.jpg"):
        if p.stat().st_mtime < cutoff:
            p.unlink(missing_ok=True)
